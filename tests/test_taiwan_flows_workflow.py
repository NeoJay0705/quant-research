from __future__ import annotations

import json
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_taiwan_flows_support import SESSIONS, Net, no_network  # noqa: E402

from quant_research.taiwan.flows_read import read_flows  # noqa: E402
from quant_research.taiwan.official_workflow import OfficialWorkflow  # noqa: E402
from quant_research.taiwan.storage import SQLiteStore, WriterBusyError  # noqa: E402

END = "2018-01-05"
TASKS = 2 * (3 + 4)  # (sessions) x 2 datasets per market


def rows(root, sql, args=()):
    db = sqlite3.connect(root / "state.sqlite3")
    db.row_factory = sqlite3.Row
    try:
        return db.execute(sql, args).fetchall()
    finally:
        db.close()


def test_imd02_plan_skips_non_sessions_and_reports_calendar_gaps(tmp_path):
    net = Net()
    result = net.workflow(tmp_path).flows_backfill(END, SESSIONS)
    assert result["state"] == "completed"
    assert result["calendar_gaps"] == {"twse": ["2018-01-05"], "tpex": []}
    assert result["counts"]["completed"] == TASKS
    assert ("twse", "2018-01-05") not in {(c[1], c[3]) for c in net.calls}
    # start is fixed; settings are per market and monotonic
    settings = dict(rows(tmp_path, "SELECT key,value FROM settings"))
    assert settings["store_role"] == "flows"
    assert settings["flows_planned_through:twse"] == END
    # newest date first, then source, dataset
    order = [(c[3], c[1], c[2]) for c in net.calls]
    assert order[:2] == [
        ("2018-01-05", "tpex", "instiDailyTrade"),
        ("2018-01-05", "tpex", "marginBalance"),
    ]
    assert [o[0] for o in order] == sorted((o[0] for o in order), reverse=True)
    # a smaller end never lowers planned_through and recreates nothing
    again = net.workflow(tmp_path).flows_backfill("2018-01-03", SESSIONS)
    assert again["counts"]["claimed"] == 0 and len(net.calls) == TASKS
    settings = dict(rows(tmp_path, "SELECT key,value FROM settings"))
    assert settings["flows_planned_through:twse"] == END


def test_imd02_end_rules(tmp_path):
    net = Net()  # clock: 2024-01-05 00:00 UTC == 08:00 in Asia/Taipei
    wf = net.workflow(tmp_path)
    for end in ("2024-01-05", "2024-01-06", "2017-12-29", "2018-13-01"):
        with pytest.raises(ValueError):
            wf.flows_backfill(end, SESSIONS)
    assert not (tmp_path / "state.sqlite3").exists()
    # Taipei day boundary: 17:00 UTC on Jan 4 is already Jan 5 in Taipei
    net.clock = datetime(2024, 1, 4, 17, tzinfo=UTC)
    with pytest.raises(ValueError):
        wf.flows_backfill("2024-01-05", {"twse": []})
    assert wf.flows_backfill("2024-01-04", {"twse": []})["counts"]["claimed"] == 0
    assert net.calls == []


def test_imd04_flows_interval_4s_and_quotes_still_2s(tmp_path):
    net = Net()
    net.workflow(tmp_path / "flows").flows_backfill("2018-01-04", {"twse": SESSIONS["twse"]})
    twse = [c[0] for c in net.calls]
    assert len(twse) == 6
    gaps = [(b - a).total_seconds() for a, b in zip(twse, twse[1:], strict=False)]
    assert all(4 <= g < 5 for g in gaps), gaps

    quotes = Net()
    body = json.dumps(
        {
            "stat": "OK",
            "date": "20240102",
            "fields": [
                "證券代號",
                "證券名稱",
                "開盤價",
                "最高價",
                "最低價",
                "收盤價",
                "成交股數",
                "成交金額",
            ],
            "data": [["管理股", "測試", "10", "11", "9", "10", "100", "1000"]],
        },
        ensure_ascii=False,
    ).encode()
    stamps = []

    def transport(url, headers, timeout, max_bytes):
        stamps.append(quotes.clock)
        day = url.split("date=")[1][:8]
        return 200, body.replace(b"20240102", day.encode())

    wf = OfficialWorkflow(
        tmp_path / "quotes", transport=transport, now=quotes.now, sleep=quotes.sleep
    )
    wf.backfill("2024-01-02", "2024-01-04", markets=["twse"])
    assert len(stamps) == 3
    gaps = [(b - a).total_seconds() for a, b in zip(stamps, stamps[1:], strict=False)]
    assert all(2 <= g < 3 for g in gaps), gaps


def test_imd04_403_blocks_persistently_until_unblock(tmp_path):
    net = Net()
    net.status["twse"] = 403
    result = net.workflow(tmp_path).flows_backfill(END, SESSIONS)
    assert result["state"] == "blocked"
    block = rows(tmp_path, "SELECT * FROM source_blocks")[0]
    assert (block["source"], block["state"]) == ("twse", "blocked")

    net.status.clear()  # the site recovers, but the block is persistent
    before = len(net.calls)
    resumed = net.workflow(tmp_path).flows_resume()
    assert resumed["state"] == "blocked"
    assert not [c for c in net.calls[before:] if c[1] == "twse"]

    outcome = net.workflow(tmp_path).flows_unblock("twse")
    assert outcome["state"] == "cleared"
    note = json.loads(
        rows(tmp_path, "SELECT value FROM settings WHERE key='flows_unblocked:twse'")[0][0]
    )
    assert note["at"] and note["reason"]
    assert rows(tmp_path, "SELECT state FROM source_blocks")[0][0] == "cleared"
    assert net.workflow(tmp_path).flows_resume()["state"] == "completed"
    with pytest.raises(ValueError):  # no longer in state 'blocked'
        net.workflow(tmp_path).flows_unblock("twse")


def test_imd04_unblock_refuses_unexpired_cooldown(tmp_path):
    net = Net()
    net.status["tpex"] = 429
    assert net.workflow(tmp_path).flows_backfill(END, SESSIONS)["state"] == "partial"
    block = rows(tmp_path, "SELECT * FROM source_blocks")[0]
    assert block["state"] == "cooldown"
    assert block["retry_at"] > net.now().isoformat()
    with pytest.raises(ValueError, match="cooldown"):
        net.workflow(tmp_path).flows_unblock("tpex")
    assert rows(tmp_path, "SELECT state FROM source_blocks")[0][0] == "cooldown"
    with pytest.raises(ValueError):
        net.workflow(tmp_path).flows_unblock("twse")  # nothing recorded for twse


def test_imd04_runner_lock_is_exclusive(tmp_path):
    net = Net()
    holder = net.workflow(tmp_path)
    holder.flows_backfill(END, {"twse": []})  # creates the (empty) flows store
    with holder._runner_lock("flows"):
        with pytest.raises(WriterBusyError):
            net.workflow(tmp_path).flows_resume()
        with pytest.raises(WriterBusyError):
            net.workflow(tmp_path).flows_backfill(END, SESSIONS)
    assert net.calls == []


def test_imd05_interrupt_then_resume_equals_one_shot(tmp_path):
    def snapshot(root):
        tasks = [
            tuple(r)
            for r in rows(
                root,
                "SELECT source,dataset,expected_date,edition,state FROM tasks "
                "ORDER BY source,dataset,expected_date",
            )
        ]
        data = [
            read_flows(root, kind, market, "2018-01-02", "2018-01-04", upper_bound="2018-01-31")
            for kind in ("institutional", "margin")
            for market in ("twse", "tpex")
        ]
        return tasks, data

    one = Net()
    sessions = {m: d[:3] for m, d in SESSIONS.items()}
    one.workflow(tmp_path / "one").flows_backfill("2018-01-04", sessions)

    net = Net()
    wf = net.workflow(tmp_path / "two")
    net.after_calls = (5, wf._stop.set)  # simulated SIGINT during the fifth request
    first = wf.flows_backfill("2018-01-04", sessions)
    assert first["state"] == "interrupted"
    assert first["counts"]["completed"] == 5
    net.after_calls = None
    second = net.workflow(tmp_path / "two").flows_resume()
    assert second["state"] == "completed"
    assert len(net.calls) == len(one.calls) == TASKS - 2  # nothing fetched twice
    assert snapshot(tmp_path / "two") == snapshot(tmp_path / "one")


def test_imd05_empty_unverified_not_refetched_by_resume_only_by_recheck(tmp_path):
    net = Net()
    net.empty.add(("T86", "2018-01-03"))
    sessions = {"twse": SESSIONS["twse"]}
    first = net.workflow(tmp_path).flows_backfill("2018-01-04", sessions)
    assert first["state"] == "partial" and first["counts"]["empty_unverified"] == 1
    calls = len(net.calls)

    assert net.workflow(tmp_path).flows_resume()["counts"]["claimed"] == 0
    assert len(net.calls) == calls
    # backfill neither re-plans nor refetches a 待查 key
    assert net.workflow(tmp_path).flows_backfill("2018-01-04", sessions)["counts"]["claimed"] == 0

    net.empty.clear()
    assert net.workflow(tmp_path).flows_recheck_empty("2018-01-02")["counts"]["claimed"] == 0
    assert len(net.calls) == calls  # the 待查 key lies after the recheck end
    again = net.workflow(tmp_path).flows_recheck_empty("2018-01-04")
    assert again["state"] == "completed" and again["counts"]["claimed"] == 1
    assert len(net.calls) == calls + 1
    editions = rows(
        tmp_path,
        "SELECT edition,state FROM tasks WHERE dataset='T86' AND expected_date='2018-01-03' "
        "ORDER BY edition",
    )
    assert [tuple(e) for e in editions] == [(1, "completed"), (2, "completed")]
    # the 待查 key is now 完成 and readable
    assert read_flows(
        tmp_path, "institutional", "twse", "2018-01-03", "2018-01-03", upper_bound="2018-01-31"
    )


def test_imd11_status_is_offline(tmp_path):
    net = Net()
    net.workflow(tmp_path).flows_backfill(END, SESSIONS)
    status = OfficialWorkflow(
        tmp_path, transport=no_network, now=net.now, sleep=net.sleep
    ).flows_status()
    by_key = {(d["market"], d["dataset"]): d for d in status["datasets"]}
    assert set(by_key) == {
        ("twse", "T86"),
        ("twse", "MI_MARGN"),
        ("tpex", "instiDailyTrade"),
        ("tpex", "marginBalance"),
    }
    twse = by_key[("twse", "T86")]
    assert twse["counts"]["completed"] == 3 and twse["latest_completed_date"] == "2018-01-04"
    assert by_key[("tpex", "marginBalance")]["latest_completed_date"] == END
    assert twse["flows_planned_through"] == END
    assert status["source_blocks"] == [] and status["last_run"]["state"] == "completed"
    with pytest.raises(ValueError):
        OfficialWorkflow(tmp_path / "missing", transport=no_network).flows_status()


def test_isolation_both_directions(tmp_path):
    net = Net()
    legacy = tmp_path / "legacy"
    SQLiteStore(legacy).initialize()  # an existing store without store_role
    wf = net.workflow(legacy)
    for call in (
        lambda: wf.flows_backfill(END, SESSIONS),
        wf.flows_resume,
        lambda: wf.flows_recheck_empty(END),
        lambda: wf.flows_unblock("twse"),
        wf.flows_status,
    ):
        with pytest.raises(ValueError, match="store_role"):
            call()
    assert net.calls == []

    flows = tmp_path / "flows"
    net.workflow(flows).flows_backfill("2018-01-03", {"twse": SESSIONS["twse"][:2]})
    other = net.workflow(flows)
    for call in (
        lambda: other.backfill("2024-01-02", "2024-01-02"),
        lambda: other.sync("2024-01-02"),
        other.resume,
        lambda: other.resume(lane="events"),
        lambda: other.sync_events("2024-01-01", "2024-01-31"),
        lambda: other.maintain_events("2024-01-05"),
    ):
        with pytest.raises(ValueError, match="flows store"):
            call()
    assert rows(flows, "SELECT COUNT(*) FROM tasks WHERE kind!='official_flow'")[0][0] == 0


def tree(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def test_wrong_store_refusal_creates_no_files_in_both_directions(tmp_path):
    net = Net()
    legacy = tmp_path / "legacy"
    SQLiteStore(legacy).initialize()
    before = tree(tmp_path)
    wf = net.workflow(legacy)
    for call in (
        lambda: wf.flows_backfill(END, SESSIONS),
        wf.flows_resume,
        lambda: wf.flows_recheck_empty(END),
        lambda: wf.flows_unblock("twse"),
    ):
        with pytest.raises(ValueError, match="store_role"):
            call()
    assert tree(tmp_path) == before
    assert not list(tmp_path.rglob("*.runner.lock"))

    flows = tmp_path / "flows"
    net.workflow(flows).flows_backfill("2018-01-03", {"twse": SESSIONS["twse"][:2]})
    before = tree(tmp_path)
    other = net.workflow(flows)
    for call in (
        lambda: other.backfill("2024-01-02", "2024-01-02"),
        lambda: other.sync("2024-01-02"),
        other.resume,
        lambda: other.resume(lane="events"),
        lambda: other.sync_events("2024-01-01", "2024-01-31"),
        lambda: other.maintain_events("2024-01-05"),
    ):
        with pytest.raises(ValueError, match="flows store"):
            call()
    assert tree(tmp_path) == before
    assert not list(tmp_path.rglob("quotes.runner.lock"))
    assert not list(tmp_path.rglob("events.runner.lock"))
    assert net.calls and all(c[1] == "twse" for c in net.calls)  # only the flows backfill fetched


def test_flows_resume_recheck_unblock_on_missing_root_create_nothing(tmp_path):
    net = Net()
    missing = tmp_path / "missing"
    wf = net.workflow(missing)
    for call in (
        wf.flows_resume,
        lambda: wf.flows_recheck_empty(END),
        lambda: wf.flows_unblock("twse"),
    ):
        with pytest.raises(ValueError, match="flows store does not exist"):
            call()
    assert not missing.exists() and list(tmp_path.iterdir()) == []
    assert net.calls == []


def test_failed_task_not_retried_by_backfill_but_retried_by_resume(tmp_path):
    net = Net()
    sessions = {"twse": SESSIONS["twse"][:2]}
    net.status["twse"] = 500
    first = net.workflow(tmp_path).flows_backfill("2018-01-03", sessions)
    assert first["state"] == "failed"
    failed = rows(tmp_path, "SELECT dataset,expected_date FROM tasks WHERE state='failed'")
    assert [tuple(r) for r in failed] == [("MI_MARGN", "2018-01-03")]

    net.status.clear()
    before = len(net.calls)
    again = net.workflow(tmp_path).flows_backfill("2018-01-03", sessions)
    assert again["counts"]["claimed"] == 3  # the three never-attempted pending tasks
    assert ("twse", "MI_MARGN", "2018-01-03") not in {c[1:] for c in net.calls[before:]}
    assert rows(tmp_path, "SELECT COUNT(*) FROM tasks WHERE state='failed'")[0][0] == 1

    before = len(net.calls)
    resumed = net.workflow(tmp_path).flows_resume()
    assert resumed["state"] == "completed" and resumed["counts"]["claimed"] == 1
    assert [c[1:] for c in net.calls[before:]] == [("twse", "MI_MARGN", "2018-01-03")]
    assert rows(tmp_path, "SELECT COUNT(*) FROM tasks WHERE state!='completed'")[0][0] == 0


def test_forward_incremental_backfill_fetches_only_new_days(tmp_path):
    net = Net()
    net.workflow(tmp_path).flows_backfill("2018-01-03", SESSIONS)
    first = len(net.calls)
    assert first == 2 * 2 + 2 * 2  # twse 01-02..03, tpex 01-02..03
    again = net.workflow(tmp_path).flows_backfill(END, SESSIONS)
    assert again["state"] == "completed" and again["planned_new"] == 6
    new = {(c[1], c[3]) for c in net.calls[first:]}
    assert new == {("twse", "2018-01-04"), ("tpex", "2018-01-04"), ("tpex", "2018-01-05")}
    assert len(net.calls) - first == 6
    assert rows(tmp_path, "SELECT COUNT(*) FROM tasks")[0][0] == TASKS
    assert rows(tmp_path, "SELECT MAX(edition) FROM tasks")[0][0] == 1


def test_unblock_compares_retry_at_as_datetimes(tmp_path):
    net = Net()  # clock: 2024-01-05T00:00Z
    net.workflow(tmp_path).flows_backfill("2018-01-02", {"twse": ["2018-01-02"]})

    def set_block(retry_at):
        db = sqlite3.connect(tmp_path / "state.sqlite3")
        db.execute("DELETE FROM source_blocks")
        db.execute(
            "INSERT INTO source_blocks VALUES('twse','r','cooldown','2024-01-04T00:00:00+00:00',?)",
            (retry_at,),
        )
        db.commit()
        db.close()

    # 07:00+08:00 is 23:00Z on Jan 4 (expired) although it sorts after "2024-01-05T00:00..." as text
    set_block("2024-01-05T07:00:00+08:00")
    with pytest.raises(ValueError, match="not in state 'blocked'"):
        net.workflow(tmp_path).flows_unblock("twse")
    # 2024-01-05T07:00 naive means UTC (future)
    set_block("2024-01-05T07:00:00")
    with pytest.raises(ValueError, match="cooldown has not expired"):
        net.workflow(tmp_path).flows_unblock("twse")
    # 2024-01-04T20:00-05:00 is 01:00Z on Jan 5 (future) although it sorts before as text
    set_block("2024-01-04T20:00:00-05:00")
    with pytest.raises(ValueError, match="cooldown has not expired"):
        net.workflow(tmp_path).flows_unblock("twse")
