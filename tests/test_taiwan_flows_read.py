from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_taiwan_flows_support import SESSIONS, Net  # noqa: E402

from quant_research.taiwan import official  # noqa: E402
from quant_research.taiwan.flows_read import (  # noqa: E402
    IncompleteFlowRangeError,
    read_flow_warnings,
    read_flows,
)
from quant_research.taiwan.official_workflow import OfficialWorkflow  # noqa: E402
from quant_research.taiwan.sources import RawBatch  # noqa: E402
from quant_research.taiwan.storage import SQLiteStore  # noqa: E402

BOUND = "2018-01-31"


@pytest.fixture
def store(tmp_path):
    net = Net()
    net.workflow(tmp_path).flows_backfill("2018-01-05", SESSIONS)
    return tmp_path, net


def test_imd10_upper_bound_and_argument_errors(store):
    root, _ = store
    with pytest.raises(ValueError, match="upper_bound"):
        read_flows(root, "margin", "twse", "2018-01-02", "2018-01-04", upper_bound="2018-01-03")
    with pytest.raises(ValueError):
        read_flows(root, "margin", "twse", "2018-01-04", "2018-01-03", upper_bound=BOUND)
    with pytest.raises(ValueError):
        read_flows(root, "other", "twse", "2018-01-02", "2018-01-04", upper_bound=BOUND)
    with pytest.raises(ValueError, match="upper_bound"):
        read_flow_warnings(root, "2018-01-02", "2018-01-04", upper_bound="2018-01-03")


def test_imd10_incomplete_range_lists_offending_dates(tmp_path):
    net = Net()
    net.empty.add(("MI_MARGN", "2018-01-03"))  # 待查
    net.workflow(tmp_path).flows_backfill("2018-01-04", {"twse": SESSIONS["twse"]}, max_tasks=4)
    # four newest tasks done (01-04 x2, 01-03 x2); 01-02 still pending
    with pytest.raises(IncompleteFlowRangeError) as pending:
        read_flows(tmp_path, "institutional", "twse", "2018-01-02", "2018-01-04", upper_bound=BOUND)
    assert pending.value.dates == ["2018-01-02"]
    with pytest.raises(IncompleteFlowRangeError) as empty:
        read_flows(tmp_path, "margin", "twse", "2018-01-03", "2018-01-04", upper_bound=BOUND)
    assert empty.value.dates == ["2018-01-03"]  # 待查 is not 完成
    # a complete sub-range of another dataset is still readable
    rows = read_flows(
        tmp_path, "institutional", "twse", "2018-01-03", "2018-01-04", upper_bound=BOUND
    )
    assert len(rows) == 6
    with pytest.raises(IncompleteFlowRangeError):
        read_flow_warnings(tmp_path, "2018-01-03", "2018-01-04", upper_bound=BOUND)


def test_imd10_beyond_planned_range_and_before_start(store):
    root, _ = store
    with pytest.raises(IncompleteFlowRangeError):
        read_flows(root, "margin", "twse", "2018-01-02", "2018-01-08", upper_bound=BOUND)
    with pytest.raises(IncompleteFlowRangeError):
        read_flows(root, "margin", "twse", "2017-12-29", "2018-01-04", upper_bound=BOUND)
    with pytest.raises(ValueError):  # not a flows store
        SQLiteStore(root / "plain").initialize()
        read_flows(root / "plain", "margin", "twse", "2018-01-02", "2018-01-04", upper_bound=BOUND)


def test_imd10_reads_stock_rows_only_without_inventing_rows(store):
    root, _ = store
    rows = read_flows(root, "margin", "tpex", "2018-01-02", "2018-01-05", upper_bound=BOUND)
    assert len(rows) == 4 * 3
    assert {r["kind"] for r in rows} == {"flow_margin"}  # summary rows are not returned
    assert {r["symbol"] for r in rows} == {"00679B", "3293", "9962"}
    assert [r["date"] for r in rows] == sorted(r["date"] for r in rows)
    first = rows[0]
    assert first["date"] == "2018-01-02" and first["unit"] == "張"
    assert first["quality_flags"] == [] and first["margin_balance"] == 3
    only = read_flows(
        root, "margin", "tpex", "2018-01-02", "2018-01-05", upper_bound=BOUND, symbols=["3293"]
    )
    assert [r["date"] for r in only] == ["2018-01-02", "2018-01-03", "2018-01-04", "2018-01-05"]
    # absent symbols produce no rows (no zero fill), and nothing outside [start, end]
    assert (
        read_flows(
            root, "margin", "tpex", "2018-01-02", "2018-01-05", upper_bound=BOUND, symbols=["9999"]
        )
        == []
    )
    inst = read_flows(root, "institutional", "twse", "2018-01-03", "2018-01-03", upper_bound=BOUND)
    assert {r["symbol"] for r in inst} == {"1101", "2330", "00632R"}
    assert {r["date"] for r in inst} == {"2018-01-03"} and inst[0]["unit"] == "股"
    assert all(r["kind"] == "flow_institutional" for r in inst)
    warnings = read_flow_warnings(root, "2018-01-02", "2018-01-04", upper_bound=BOUND)
    assert all(w["kind"] == "flow_quality_warning" for w in warnings)


def test_read_flow_warnings_returns_stored_summary_mismatch(tmp_path):
    net = Net()

    def transport(url, headers, timeout, max_bytes):
        status, body = net(url, headers, timeout, max_bytes)
        if "MI_MARGN" in url:
            doc = json.loads(body)
            doc["tables"][0]["data"][0][5] = "1,000"  # summary margin_balance != stock sum
            body = json.dumps(doc, ensure_ascii=False).encode()
        return status, body

    wf = OfficialWorkflow(tmp_path, transport=transport, now=net.now, sleep=net.sleep)
    assert wf.flows_backfill("2018-01-02", SESSIONS)["state"] == "completed"
    warnings = read_flow_warnings(tmp_path, "2018-01-02", "2018-01-02", upper_bound=BOUND)
    assert len(warnings) == 1
    w = warnings[0]
    assert (w["kind"], w["market"], w["date"], w["field"]) == (
        "flow_quality_warning",
        "twse",
        "2018-01-02",
        "margin_balance",
    )
    assert w["summary_value"] == 1000 and w["diff"] == w["stock_sum"] - 1000
    # data is untouched by the warning
    assert read_flows(tmp_path, "margin", "twse", "2018-01-02", "2018-01-02", upper_bound=BOUND)


def test_reparse_from_persisted_raw_bytes_equals_stored_records(store):
    root, _ = store
    db = sqlite3.connect(root / "state.sqlite3")
    db.row_factory = sqlite3.Row
    try:
        snaps = db.execute("SELECT * FROM snapshots WHERE validation_state='valid'").fetchall()
        assert len(snaps) == 14
        for snap in snaps:
            raw_file = root / snap["raw_path"]
            assert raw_file.is_file()
            body = raw_file.read_bytes()
            assert hashlib.sha256(body).hexdigest() == snap["sha256"]
            raw = RawBatch(
                snap["source"],
                snap["dataset"],
                snap["safe_url"],
                snap["fetched_at"],
                snap["http_status"],
                body,
                snap["sha256"],
                0,
            )
            request = json.loads(snap["params"])["request"]
            batch = official.parse(raw, request)
            stored = [
                json.loads(r["payload"])
                for r in db.execute(
                    "SELECT payload FROM records WHERE snapshot_id=? ORDER BY id", (snap["id"],)
                )
            ]
            assert stored and stored == json.loads(json.dumps(list(batch.records)))
    finally:
        db.close()


def test_read_flows_empty_symbols_still_checks_completeness(tmp_path):
    net = Net()
    net.workflow(tmp_path).flows_backfill("2018-01-04", {"twse": SESSIONS["twse"]}, max_tasks=4)
    with pytest.raises(IncompleteFlowRangeError) as err:  # 01-02 is still pending
        read_flows(
            tmp_path,
            "institutional",
            "twse",
            "2018-01-02",
            "2018-01-04",
            upper_bound=BOUND,
            symbols=[],
        )
    assert err.value.dates == ["2018-01-02"]
    with pytest.raises(IncompleteFlowRangeError):  # beyond the planned range
        read_flows(
            tmp_path,
            "institutional",
            "twse",
            "2018-01-03",
            "2018-01-08",
            upper_bound=BOUND,
            symbols=[],
        )
    # a complete range with no requested symbols is an empty result, not an error
    assert (
        read_flows(
            tmp_path,
            "institutional",
            "twse",
            "2018-01-03",
            "2018-01-04",
            upper_bound=BOUND,
            symbols=[],
        )
        == []
    )
    with pytest.raises(ValueError, match="flows store"):
        read_flows(
            tmp_path / "none",
            "institutional",
            "twse",
            "2018-01-03",
            "2018-01-04",
            upper_bound=BOUND,
            symbols=[],
        )
