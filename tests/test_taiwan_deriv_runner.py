from __future__ import annotations

import gzip
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_taiwan_deriv_net_support import (  # noqa: E402
    DAYS,
    SESSIONS,
    FakeNet,
    audit_rows,
    init_root,
    no_network,
    table_rows,
)
from test_taiwan_deriv_support import (  # noqa: E402
    mi_row,
    tpex_doc,
    tpex_warrant_row,
    twse_warrant_doc,
)

from quant_research.taiwan.derivatives import audit, exchange, runner  # noqa: E402
from quant_research.taiwan.derivatives.endpoints import Response, TransportError  # noqa: E402

TWSE = "www.twse.com.tw"
TPEX = "www.tpex.org.tw"
MOPS = "mopsov.twse.com.tw"
TAIFEX = "www.taifex.com.tw"


def states(root, dataset=None):
    rows = audit_rows(root)
    return sorted(r["status"] for r in rows if dataset is None or r["dataset"] == dataset)


def backfill(net, root, datasets, start="2025-12-01", end="2025-12-05", sessions=None, **kw):
    run = net.runner(root, quotes_root=kw.pop("quotes_root", None))
    return run.backfill(start, end, datasets, sessions or SESSIONS, **kw)


# -- planning/execution basics ----------------------------------------------------------------


def test_backfill_all_dataset_kinds_store_rows_and_audit(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    result = backfill(net, root, "D1,D2,D3,D4,D7,D8", start="2025-12-01", end="2025-12-02")
    assert result["state"] == "completed", result
    assert result["datasets"] == {
        "D1": {"done": 1},
        "D2": {"done": 1},
        "D3": {"done": 2},
        "D4": {"done": 2},
        "D7": {"done": 2},
        "D8": {"done": 2},
    }
    assert result["requests"] == 10 and result["local_imports"] == 0
    assert len(table_rows(root, "fut_daily")) == 1
    assert len(table_rows(root, "large_trader")) == 1
    assert len(table_rows(root, "contract_adjust")) == 2
    assert len(table_rows(root, "warrant_daily")) == 2
    assert len(table_rows(root, "oddlot_daily")) == 4
    row = audit_rows(root, "SELECT * FROM requests WHERE dataset='D4' ORDER BY request_id")[0]
    assert row["status"] == "done" and row["http_status"] == 200
    assert row["started_at"] and row["first_success_at"] and row["finished_at"]
    assert (root / row["raw_path"]).is_file() and len(row["raw_sha256"]) == 64
    assert json.loads(row["params"])["meta"]["date"] == "2025-12-01"
    assert audit_rows(root, "SELECT status FROM runs")[0][0] == "completed"
    # raw bodies are stored through the gzip raw store
    assert gzip.open(root / row["raw_path"]).read().startswith(b"{")


def test_yearly_futures_request_is_a_zip(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    result = backfill(
        net, root, "D1", start="2024-01-01", end="2024-12-31", sessions={"twse": ["2024-03-05"]}
    )
    assert result["datasets"] == {"D1": {"done": 1}}
    assert net.calls[0]["params"] == {"down_type": "2", "his_year": "2024"}
    assert table_rows(root, "fut_daily")[0]["trade_date"] == "2024-03-05"


def test_empty_response_marks_unit_empty_and_keeps_raw(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.empty_days.add("2025-12-02")
    result = backfill(net, root, "D4", end="2025-12-02")
    assert result["datasets"] == {"D4": {"done": 1, "empty": 1}}
    assert result["state"] == "completed"
    row = audit_rows(root, "SELECT * FROM requests WHERE status='empty'")[0]
    assert row["raw_path"] and (root / row["raw_path"]).is_file()


def test_done_and_empty_units_are_not_requested_again(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.empty_days.add("2025-12-02")
    backfill(net, root, "D4")
    n = len(net.calls)
    assert backfill(net, root, "D4")["requests"] == 0
    assert net.runner(root).resume()["requests"] == 0
    assert len(net.calls) == n


def test_max_requests_limits_requests_and_resume_finishes(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    sessions = {"twse": DAYS, "tpex": []}
    result = backfill(net, root, "D4", sessions=sessions, max_requests=2)
    assert result["state"] == "partial" and result["requests"] == 2
    assert result["datasets"] == {"D4": {"done": 2, "pending": 3}}
    done = net.runner(root).resume()
    assert done["state"] == "completed" and done["requests"] == 3
    assert [c["params"]["date"] for c in net.calls] == [d.replace("-", "") for d in DAYS]
    with pytest.raises(ValueError):
        net.runner(root).resume(0)


# -- pacing ----------------------------------------------------------------------------------


def test_pacing_per_host_and_hosts_run_concurrently(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    sessions = {"twse": DAYS, "tpex": DAYS}
    result = backfill(
        net, root, "D4,D8,D6", end="2025-12-05", sessions=sessions, start="2025-12-01"
    )
    assert result["state"] == "completed", result
    for host, gap in ((TWSE, 4.0), (TPEX, 4.0), (MOPS, 6.0)):
        times = net.times(host)
        assert len(times) >= 4
        assert all(b - a >= gap for a, b in zip(times, times[1:], strict=False)), (host, times)
        assert times[0] == 0.0  # no waiting before the first request of a host
    # hosts are worked by different threads whose request times overlap
    threads = {h: {c["thread"] for c in net.calls if c["host"] == h} for h in (TWSE, TPEX, MOPS)}
    assert len({next(iter(t)) for t in threads.values()}) == 3
    assert max(net.times(TWSE)) > min(net.times(MOPS)) and max(net.times(MOPS)) > min(
        net.times(TPEX)
    )


# -- retry -----------------------------------------------------------------------------------


def test_retry_after_520_then_success(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.script[TWSE].append(Response(520, b"<html>origin error</html>"))
    result = backfill(net, root, "D4", end="2025-12-01")
    assert result["state"] == "completed" and result["requests"] == 2
    t = net.times(TWSE)
    assert t[1] - t[0] >= 10.0
    row = audit_rows(root)[0]
    assert row["status"] == "done" and row["http_status"] == 200 and row["error"] is None


def test_three_failures_mark_unit_failed_and_resume_retries_it(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.script[TWSE].extend(
        [Response(520, b"bad"), TransportError("TimeoutError"), Response(503, b"down")]
    )
    result = backfill(net, root, "D4", end="2025-12-01")
    assert result["state"] == "failed" and result["datasets"] == {"D4": {"failed": 1}}
    t = net.times(TWSE)
    assert len(t) == 3 and t[1] - t[0] >= 10.0 and t[2] - t[1] >= 30.0
    row = audit_rows(root)[0]
    assert row["status"] == "failed" and row["error"] == "HTTP 503"
    assert row["http_status"] == 503 and (root / row["raw_path"]).is_file()  # raw kept
    report = audit.status_report(root, net.now())
    assert report["failed"] == [{"dataset": "D4", "unit": row_unit(row), "error": "HTTP 503"}]
    # a failed unit gets a fresh set of attempts
    again = net.runner(root).resume()
    assert again["state"] == "completed" and again["requests"] == 1
    assert states(root) == ["done"]
    # a plain client error is final (no retries)
    net2 = FakeNet()
    root2 = init_root(tmp_path / "second")
    net2.script[TWSE].append(Response(404, b"missing"))
    result = backfill(net2, root2, "D4", end="2025-12-01")
    assert len(net2.calls) == 1 and result["state"] == "failed"
    assert audit_rows(root2)[0]["error"] == "HTTP 404"
    net3 = FakeNet()
    root3 = init_root(tmp_path / "third")
    net3.script[TWSE].append(Response(302, b""))
    backfill(net3, root3, "D4", end="2025-12-01")
    assert len(net3.calls) == 1 and audit_rows(root3)[0]["error"] == "HTTP 302"


def row_unit(row):
    return json.loads(row["params"])["unit"]


def test_parse_failure_keeps_raw_and_records_class_only(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.script[TWSE].append(Response(200, b"<html>maintenance page</html>"))
    result = backfill(net, root, "D4", end="2025-12-01")
    assert result["state"] == "failed"
    row = audit_rows(root)[0]
    assert row["status"] == "failed" and row["error"].startswith("ContractError: ")
    assert row["raw_path"] and "maintenance" not in row["error"]
    assert table_rows(root, "warrant_daily") == []
    net.runner(root).resume()
    assert states(root) == ["done"]


# -- blocking --------------------------------------------------------------------------------


def test_block_is_recorded_and_host_waits_then_continues(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.script[TWSE].append(Response(429, b"slow down"))
    result = backfill(net, root, "D4,D8", sessions={"twse": DAYS[:2], "tpex": DAYS[:2]})
    assert result["state"] == "completed", result
    assert result["blocks_recorded"] == [TWSE] and result["blocked_hosts"] == []
    t = net.times(TWSE)
    assert t[1] - t[0] >= 1800.0  # waited for the 30 minute block
    block = audit_rows(root, "SELECT * FROM source_blocks")[0]
    assert block["source"] == TWSE and block["reason"] == "HTTP 429"
    start = datetime.fromisoformat(block["blocked_at"])
    assert (datetime.fromisoformat(block["blocked_until"]) - start).total_seconds() == 1800
    assert states(root) == ["done"] * 4
    # the other host was not held back
    assert max(net.times(TPEX)) < 1800


def test_block_page_body_counts_as_block(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.script[TPEX].append(Response(200, "查詢過於頻繁，請稍後再試".encode()))
    result = backfill(net, root, "D8", end="2025-12-01")
    assert result["blocks_recorded"] == [TPEX] and result["state"] == "completed"
    reason = audit_rows(root, "SELECT reason FROM source_blocks")[0][0]
    assert reason == "block page"
    assert runner.block_reason(403, b"") == "HTTP 403"
    assert runner.block_reason(200, b"<html>CAPTCHA</html>") == "block page"
    assert runner.block_reason(200, "請稍後".encode("big5")) == "block page"
    assert runner.block_reason(200, b'{"stat":"OK"}') is None
    assert runner.block_reason(520, "請稍後".encode()) is None


def test_second_consecutive_block_stops_host_and_leaves_units_pending(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.script[TWSE].extend([Response(429, b""), Response(403, b"")])
    sessions = {"twse": DAYS, "tpex": DAYS[:2]}
    result = backfill(net, root, "D4,D8", sessions=sessions)
    assert result["state"] == "blocked"
    assert result["blocked_hosts"] == [TWSE]
    assert "blocked twice" in result["message"]
    assert len(net.times(TWSE)) == 2  # no third request
    assert result["datasets"]["D4"] == {"pending": 5}
    assert result["datasets"]["D8"] == {"done": 2}
    assert len(audit_rows(root, "SELECT * FROM source_blocks")) == 2
    assert audit_rows(root, "SELECT consecutive FROM source_blocks ORDER BY blocked_at")[1][0] == 2
    assert table_rows(root, "warrant_daily") == []
    report = audit.status_report(root, net.now())
    assert report["datasets"]["D4"]["states"] == {"pending": 5}
    assert [b["host"] for b in report["active_blocks"]] == [TWSE]
    # a later resume waits out the block, then finishes the pending units
    later = net.runner(root).resume()
    assert later["state"] == "completed" and later["datasets"]["D4"] == {"done": 5}


def test_success_between_blocks_resets_the_consecutive_count(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.script[TWSE].extend(
        [
            Response(429, b""),
            Response(200, twse_warrant_doc([mi_row("030001")], date="20251201")),
            Response(429, b""),
        ]
    )
    result = backfill(net, root, "D4", sessions={"twse": DAYS[:3], "tpex": []})
    assert result["state"] == "completed" and result["blocked_hosts"] == []
    assert len(audit_rows(root, "SELECT * FROM source_blocks")) == 2


# -- MOPS paging -----------------------------------------------------------------------------


def test_mops_pagination_requests_remaining_pages(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.pages[("1", "11412")] = 3
    result = backfill(net, root, "D6", start="2025-12-01", end="2025-12-04", sessions={})
    assert result["state"] == "completed", result
    # 2 months-units (r=1, r=2) + 2 listed + 2 extra pages
    assert result["datasets"] == {"D6": {"done": 6}}
    assert len(net.of("mops_expired")) == 2 and len(net.of("mops_listed")) == 2
    pages = net.of("mops_page")
    assert [(c["params"]["r"], c["params"]["pageno"]) for c in pages] == [("1", "2"), ("1", "3")]
    assert all(
        c["params"]["start_date"] == "11412" and c["params"]["pagesize"] == "" for c in pages
    )
    # follow-up pages are requested right after the first page of the same host
    order = [c["endpoint"] for c in net.calls if c["host"] == MOPS]
    assert order[:3] == ["mops_expired", "mops_page", "mops_page"]
    assert {r["market"] for r in table_rows(root, "warrant_terms")} == {"twse", "tpex"}


def test_mops_pager_one_of_zero_is_a_single_page_without_follow_ups(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.pages[("1", "11412")] = 0  # pager "1/0" together with the result table
    result = backfill(net, root, "D6", start="2025-12-01", end="2025-12-04", sessions={})
    assert result["state"] == "completed", result
    assert net.of("mops_page") == []
    assert {r["market"] for r in table_rows(root, "warrant_terms")} == {"twse", "tpex"}


def test_mops_month_counts_as_done_only_when_all_pages_are_done(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.pages[("1", "11412")] = 3
    net.pages[("2", "11412")] = 3
    net.fail_mops_pages.add("3")
    result = backfill(net, root, "D6", start="2025-11-01", end="2025-12-04", sessions={})
    assert result["state"] == "failed"
    assert result["datasets"]["D6"] == {"done": 8, "failed": 2}
    report = audit.status_report(root, net.now())
    # November (single page) is complete; December is not, because page 3 failed
    assert report["datasets"]["D6"]["latest_done"] == "2025-11"
    assert {f["dataset"] for f in report["failed"]} == {"D6"}
    net.fail_mops_pages.clear()
    assert net.runner(root).resume()["state"] == "completed"
    assert audit.status_report(root, net.now())["datasets"]["D6"]["latest_done"] == "2025-12"


def test_mops_pager_mismatch_fails_the_page(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.pages[("1", "11412")] = 2
    original = net.mops_body

    def odd(p):
        if p.get("pageno") == "2":
            return original({**p, "pageno": "1"})  # answers page 1 again
        return original(p)

    net.mops_body = odd  # type: ignore[method-assign]
    result = backfill(net, root, "D6", start="2025-12-01", end="2025-12-04", sessions={})
    assert result["datasets"]["D6"]["failed"] == 1
    err = audit_rows(root, "SELECT error FROM requests WHERE status='failed'")[0][0]
    assert err == "ContractError: unexpected pager"


def chain_net(rows: int, pager: int, month: str = "11412") -> FakeNet:
    net = FakeNet()
    net.mops_rows[("1", month)] = rows
    net.pages[("1", month)] = pager
    return net


def chain_pages(net, r="1", month="11412"):
    return [
        c["params"]["pageno"]
        for c in net.of("mops_page")
        if c["params"]["r"] == r and c["params"].get("start_date") == month
    ]


def run_d6(net, root, start="2025-12-01", **kw):
    return backfill(net, root, "D6", start=start, end="2025-12-04", sessions={}, **kw)


def old_root(root, month="11412", start="2025-12-01"):
    """A root as the former downloader left it: 2 done pages of 1000 rows, no page 3."""
    run_d6(chain_net(2000, 2, month), root, start=start)
    db = sqlite3.connect(root / "audit.sqlite3")
    with db:
        db.execute("DELETE FROM requests WHERE params LIKE '%\"page\": 3%'")
    db.close()
    assert chain_pages_of(root) == ["2"]


def chain_pages_of(root):
    rows = audit_rows(root, "SELECT params FROM requests WHERE dataset='D6'")
    pages = [json.loads(r[0]) for r in rows]
    return sorted(str(p["meta"]["page"]) for p in pages if p["endpoint"] == "mops_page")


def test_mops_last_partial_page_beyond_the_pager_total_is_requested(tmp_path):
    root = init_root(tmp_path)
    net = chain_net(2023, 2)  # pager 1/2, 2/2, 3/2
    result = run_d6(net, root)
    assert result["state"] == "completed", result
    assert chain_pages(net) == ["2", "3"]
    assert (
        len(table_rows(root, "warrant_terms")) == 2023 + 3
    )  # + one row of each of the 3 other queries


def test_mops_full_last_page_then_no_data_page_is_an_empty_terminal(tmp_path):
    root = init_root(tmp_path)
    net = chain_net(2000, 2)
    result = run_d6(net, root)
    assert result["state"] == "completed", result
    assert chain_pages(net) == ["2", "3"]  # page 3 answers with the no-data text: stop
    rows = audit_rows(root, "SELECT status, params FROM requests WHERE params LIKE '%\"page\": 3%'")
    assert [r[0] for r in rows] == ["empty"]


def test_mops_pager_one_of_zero_with_few_rows_has_no_follow_up(tmp_path):
    root = init_root(tmp_path)
    net = chain_net(433, 0)
    assert run_d6(net, root)["state"] == "completed"
    assert chain_pages(net) == []


def test_mops_exactly_one_thousand_rows_asks_for_page_two_which_is_empty(tmp_path):
    root = init_root(tmp_path)
    net = chain_net(1000, 1)
    result = run_d6(net, root)
    assert result["state"] == "completed", result
    assert chain_pages(net) == ["2"]
    assert len(table_rows(root, "warrant_terms")) == 1000 + 3


def test_mops_pager_beyond_the_expected_page_still_fails(tmp_path):
    root = init_root(tmp_path)
    net = chain_net(2023, 2)
    original = net.mops_body

    def odd(p):
        body = original(p)
        if p.get("pageno") == "3":
            return body.replace(b"3/2", b"5/2")
        return body

    net.mops_body = odd  # type: ignore[method-assign]
    result = run_d6(net, root)
    assert result["datasets"]["D6"]["failed"] == 1
    err = audit_rows(root, "SELECT error FROM requests WHERE status='failed'")[0][0]
    assert err == "ContractError: unexpected pager"


def test_mops_no_data_page_inside_the_announced_pages_fails(tmp_path):
    root = init_root(tmp_path)
    net = chain_net(1000, 3)  # the pager promises pages 2 and 3, the server has none
    result = run_d6(net, root)
    assert result["datasets"]["D6"]["failed"] == 2


def test_resume_extends_a_done_chain_whose_last_page_is_full(tmp_path):
    root = init_root(tmp_path)
    old_root(root)
    net = chain_net(2023, 2)
    result = net.runner(root).resume()
    assert result["state"] == "completed", result
    assert chain_pages(net) == ["3"]
    assert len(table_rows(root, "warrant_terms")) == 2023 + 3
    # a second resume finds nothing to do
    net.calls.clear()
    assert net.runner(root).resume()["requests"] == 0


def test_backfill_extends_a_done_chain_in_its_scope(tmp_path):
    root = init_root(tmp_path)
    old_root(root, month="11410", start="2025-10-01")  # October is no refreshed month
    net = chain_net(2023, 2, month="11410")
    result = run_d6(net, root, start="2025-10-01")
    assert result["state"] == "completed", result
    assert chain_pages(net, month="11410") == ["3"]
    assert len(table_rows(root, "warrant_terms")) >= 2023


# -- D5 local import -------------------------------------------------------------------------


def make_quotes_root(tmp_path):
    qroot = tmp_path / "quotes"
    (qroot / "raw" / "tpex").mkdir(parents=True)
    db = sqlite3.connect(qroot / "state.sqlite3")
    db.execute(
        "CREATE TABLE snapshots (id TEXT PRIMARY KEY, source TEXT, dataset TEXT, params TEXT, "
        "raw_path TEXT, validation_state TEXT, fetched_at TEXT)"
    )
    fields = exchange.TPEX_WARRANT_HEADERS_VOLUMES[0]

    def add(day, name, body, *, gz=False, state="valid", fetched="2026-01-01T00:00:00+00:00"):
        rel = f"raw/tpex/{name}"
        data = gzip.compress(body) if gz else body
        (qroot / rel).write_bytes(data)
        params = {"context": {}, "lane": "quotes", "request": {"date": day}}
        db.execute(
            "INSERT INTO snapshots VALUES (?,?,?,?,?,?,?)",
            (name, "tpex", "dailyQuotes", json.dumps(params), rel, state, fetched),
        )

    def doc(day, code):
        compact = day.replace("-", "")
        roc = f"{int(day[:4]) - 1911}/{day[5:7]}/{day[8:]}"
        return tpex_doc(fields, [tpex_warrant_row(code)], date=compact, roc=roc)

    add("2025-12-01", "old.bin", doc("2025-12-01", "700002"), fetched="2026-01-01T00:00:00+00:00")
    add(
        "2025-12-01",
        "new.bin",
        doc("2025-12-01", "700001"),
        gz=True,
        fetched="2026-01-02T00:00:00+00:00",
    )
    add("2025-12-03", "bad.bin", b"<html>not json</html>")  # parse failure -> network
    add("2025-12-04", "unv.bin", doc("2025-12-04", "700001"), state="empty_unverified")
    add("2025-12-05", "plain.bin", doc("2025-12-05", "700003"))
    db.commit()
    db.close()
    return qroot


def listing(path):
    return {
        str(p.relative_to(path)): (p.stat().st_mtime_ns, p.stat().st_size)
        for p in sorted(path.rglob("*"))
    }


def test_d5_local_import_with_network_fallback_and_read_only_quotes_root(tmp_path):
    qroot = make_quotes_root(tmp_path)
    before = listing(qroot)
    root = init_root(tmp_path)
    net = FakeNet()
    sessions = {
        "twse": [],
        "tpex": DAYS,
    }  # 5 days: 01 local(gz, latest), 02 missing, 03 bad, 04 unverified, 05 plain
    result = backfill(net, root, "D5", sessions=sessions, quotes_root=qroot)
    assert result["state"] == "completed", result
    assert result["local_imports"] == 2 and result["requests"] == 3
    assert result["datasets"] == {"D5": {"done": 5}}
    assert sorted(c["params"]["date"] for c in net.calls) == [
        "2025/12/02",
        "2025/12/03",
        "2025/12/04",
    ]
    codes = {(r["trade_date"], r["code"]) for r in table_rows(root, "warrant_daily")}
    assert ("2025-12-01", "700001") in codes and (
        "2025-12-01",
        "700002",
    ) not in codes  # latest wins
    assert ("2025-12-05", "700003") in codes
    rows = audit_rows(root, "SELECT * FROM requests ORDER BY request_id")
    local = [r for r in rows if json.loads(r["params"]).get("local_import")]
    assert [json.loads(r["params"])["meta"]["date"] for r in local] == ["2025-12-01", "2025-12-05"]
    for r in local:
        assert r["status"] == "done" and r["http_status"] is None
        assert (root / r["raw_path"]).is_file() and r["raw_path"].startswith("raw/tpex/")
    # nothing was written below the quotes root
    assert listing(qroot) == before
    # a rerun neither imports nor requests anything
    again = backfill(net, root, "D5", sessions=sessions, quotes_root=qroot)
    assert again["requests"] == 0 and again["local_imports"] == 0
    assert listing(qroot) == before


def test_d5_without_quotes_root_uses_network_and_bad_quotes_root_is_refused(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    result = backfill(net, root, "D5", end="2025-12-02")
    assert result["requests"] == 2 and result["local_imports"] == 0
    empty = tmp_path / "nothing"
    empty.mkdir()
    with pytest.raises(ValueError):
        backfill(FakeNet(), init_root(tmp_path / "x"), "D5", quotes_root=empty)


# -- root guard and lock ---------------------------------------------------------------------


def test_backfill_refuses_quotes_store_before_any_network_call(tmp_path):
    quotes = tmp_path / "quotes"
    quotes.mkdir()
    (quotes / "state.sqlite3").write_bytes(b"")
    (quotes / ".deriv-root").touch()
    for init in (False, True):
        run = runner.Runner(quotes, transport=no_network)
        with pytest.raises(ValueError, match="state.sqlite3"):
            run.backfill("2025-12-01", "2025-12-02", "D4", SESSIONS, init=init)
    with pytest.raises(ValueError, match="state.sqlite3"):
        runner.Runner(quotes, transport=no_network).resume()
    assert not (quotes / "deriv.lock").exists()
    # an uninitialised directory is refused too unless --init is given
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(ValueError, match=".deriv-root"):
        runner.Runner(plain, transport=no_network).backfill(
            "2025-12-01", "2025-12-02", "D4", SESSIONS
        )
    # end must be earlier than today (Asia/Taipei): FakeNet clock is 2026-01-05 08:00 Taipei
    net = FakeNet()
    with pytest.raises(ValueError, match="earlier than today"):
        net.runner(init_root(tmp_path / "ok")).backfill("2025-12-01", "2026-01-05", "D4", SESSIONS)


def test_second_write_command_fails_while_the_lock_is_held(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    with runner.write_lock(root):
        with pytest.raises(runner.BusyError, match="already running"):
            backfill(net, root, "D4")
        with pytest.raises(runner.BusyError):
            net.runner(root).resume()
        with pytest.raises(runner.BusyError):
            with runner.write_lock(root):
                pass
        assert net.calls == []
        assert net.runner(root).status()["datasets"] == {}  # status needs no lock
    assert backfill(net, root, "D4", end="2025-12-01")["state"] == "completed"
    with runner.write_lock(root):  # released again
        pass


# -- summaries -------------------------------------------------------------------------------


def test_summaries_and_status_contain_no_parsed_values(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    result = backfill(net, root, "D1,D4,D7", end="2025-12-02")
    text = json.dumps([result, net.runner(root).status()], ensure_ascii=False)
    for value in ("030001", "1.45", "1,000", "0050", "23.73", "ZFF", "2230.4", "測試"):
        assert value not in text
    status = net.runner(root).status()
    assert status["datasets"]["D4"] == {"latest_done": "2025-12-02", "states": {"done": 2}}
    assert status["datasets"]["D1"]["latest_done"] == "2025-12-02"
    assert status["failed"] == [] and status["active_blocks"] == []
    assert status["last_run"]["command"] == "deriv-backfill"


# -- refresh of growing pages ----------------------------------------------------------------


def refresh_requests(net, endpoint):
    return len(net.of(endpoint))


def test_second_backfill_requests_only_the_growing_units_again(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    start, end = "2025-09-01", "2025-12-04"
    sessions = {"twse": DAYS[:2], "tpex": DAYS[:2]}
    first = backfill(net, root, "D2,D3,D4,D6", start=start, end=end, sessions=sessions)
    assert first["state"] == "completed", first
    assert refresh_requests(net, "mops_expired") == 8  # 4 months x 2 markets
    net.calls.clear()
    second = backfill(net, root, "D2,D3,D4,D6", start=start, end=end, sessions=sessions)
    assert second["state"] == "completed", second
    asked = sorted(
        (c["endpoint"], c["params"].get("rc"), c["params"].get("start_date"), c["params"].get("r"))
        for c in net.calls
    )
    assert [a for a in asked if a[0] == "taifex_adjust"] == [
        ("taifex_adjust", None, None, None)
    ] * 2
    assert sorted(c["params"]["query_year"] for c in net.of("taifex_adjust")) == ["2024", "2025"]
    assert [a[1:] for a in asked if a[0] == "mops_listed"] == [("1", None, "1"), ("1", None, "2")]
    assert sorted((a[2], a[3]) for a in asked if a[0] == "mops_expired") == [
        ("11411", "1"),
        ("11411", "2"),
        ("11412", "1"),
        ("11412", "2"),
    ]
    assert len(net.calls) == 2 + 2 + 4
    assert second["requests"] == 8
    # nothing else: no futures-style units, no daily quote units, no older months
    assert not net.of("twse_quotes") and not net.of("taifex_large_trader")
    # the audit rows are reused, not duplicated
    assert len(audit_rows(root, "SELECT * FROM requests WHERE dataset='D6'")) == 8 + 2
    assert second["datasets"]["D6"] == {"done": 10}


def test_refresh_ignores_other_expiry_months_and_resume_does_not_force_it(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    backfill(net, root, "D3,D6", start="2025-01-01", end="2025-01-20", sessions={})
    net.calls.clear()
    # January: the end month and December of the year before are refreshed
    backfill(net, root, "D6", start="2025-01-01", end="2025-01-20", sessions={})
    months = sorted({c["params"]["start_date"] for c in net.of("mops_expired")})
    assert months == ["11401"]  # the planned window starts in January: December is not planned
    net.calls.clear()
    assert net.runner(root).resume()["requests"] == 0
    assert not net.calls


def test_refreshed_listing_requests_its_follow_up_pages_again(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.pages[("1", "listed")] = 2
    backfill(net, root, "D6", start="2025-12-01", end="2025-12-04", sessions={})
    assert len(net.of("mops_page")) == 1
    net.calls.clear()
    net.pages[("1", "listed")] = 3  # the listing grew by one page
    result = backfill(net, root, "D6", start="2025-12-01", end="2025-12-04", sessions={})
    assert result["state"] == "completed", result
    listed = [c for c in net.calls if c["endpoint"] in ("mops_listed", "mops_page")]
    assert sorted((c["endpoint"], c["params"]["r"], c["params"].get("pageno")) for c in listed) == [
        ("mops_listed", "1", None),
        ("mops_listed", "2", None),
        ("mops_page", "1", "2"),
        ("mops_page", "1", "3"),
    ]
    assert not [c for c in net.of("mops_page") if c["params"]["rc"] != "1"]
    # a third run with an unchanged window asks for every page exactly once again
    net.calls.clear()
    backfill(net, root, "D6", start="2025-12-01", end="2025-12-04", sessions={})
    assert len(net.of("mops_page")) == 2


def test_an_interrupted_refresh_is_not_requested_twice(tmp_path):
    root = init_root(tmp_path)
    net = FakeNet()
    net.pages[("1", "listed")] = 3
    backfill(net, root, "D6", start="2025-12-01", end="2025-12-04", sessions={})
    net.calls.clear()
    # a budget of 2 lets the first refreshed listing finish while its pages stay pending
    partial = backfill(
        net, root, "D6", start="2025-12-01", end="2025-12-04", sessions={}, max_requests=2
    )
    assert partial["state"] == "partial", partial
    assert [c["endpoint"] for c in net.calls] == ["mops_expired", "mops_listed"]
    assert states(root, "D6").count("pending") >= 2
    net.calls.clear()
    backfill(net, root, "D6", start="2025-12-01", end="2025-12-04", sessions={})
    pages = [c["params"]["pageno"] for c in net.of("mops_page")]
    assert sorted(pages) == ["2", "3"]
