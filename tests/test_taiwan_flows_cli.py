from __future__ import annotations

import functools
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_taiwan_flows_support import Net, make_cache  # noqa: E402

from quant_research.research.cache import CacheCoverageError, market_sessions  # noqa: E402
from quant_research.taiwan import cli  # noqa: E402
from quant_research.taiwan.flows_read import read_flows  # noqa: E402
from quant_research.taiwan.storage import SQLiteStore  # noqa: E402


def files(root):
    """Files under root, ignoring the SQLite WAL sidecars any read-only reader may create."""
    return sorted(
        str(p.relative_to(root)) for p in root.rglob("*") if not p.name.endswith(("-wal", "-shm"))
    )


def run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_imd02_market_sessions_coverage(tmp_path):
    cache = make_cache(tmp_path / "research.sqlite3")
    assert market_sessions(cache, "twse", "2018-01-02", "2018-01-04") == [
        "2018-01-02",
        "2018-01-03",
        "2018-01-04",
    ]
    with pytest.raises(CacheCoverageError):
        market_sessions(cache, "twse", "2018-01-02", "2018-02-01")  # beyond built_through
    with pytest.raises(CacheCoverageError):
        market_sessions(cache, "twse", "2017-12-29", "2018-01-04")  # before coverage_start


def test_flows_cli_end_to_end_backfill_then_status(tmp_path, monkeypatch, capsys):
    net = Net()
    monkeypatch.setattr(
        cli,
        "OfficialWorkflow",
        functools.partial(cli.OfficialWorkflow, transport=net, now=net.now, sleep=net.sleep),
    )
    cache = make_cache(tmp_path / "research.sqlite3")
    root = tmp_path / "flows"

    # coverage failure is rejected before any store or request exists
    code, _, err = run(
        capsys,
        "flows-backfill",
        "--flows-root",
        str(root),
        "--calendar-cache",
        str(cache),
        "--end",
        "2018-02-01",
    )
    assert code == 1 and "coverage" in err and not root.exists() and net.calls == []

    code, out, _ = run(
        capsys,
        "flows-backfill",
        "--flows-root",
        str(root),
        "--calendar-cache",
        str(cache),
        "--end",
        "2018-01-02",
    )
    result = json.loads(out)
    assert code == 0 and result["state"] == "completed" and result["counts"]["completed"] == 4
    assert result["calendar_gaps"] == {"twse": [], "tpex": []}
    assert {c[2] for c in net.calls} == {"T86", "MI_MARGN", "instiDailyTrade", "marginBalance"}

    calls = len(net.calls)
    code, out, _ = run(capsys, "flows-status", "--flows-root", str(root))
    status = json.loads(out)
    assert code == 0 and len(net.calls) == calls
    assert {d["dataset"]: d["counts"]["completed"] for d in status["datasets"]} == {
        "T86": 1,
        "MI_MARGN": 1,
        "instiDailyTrade": 1,
        "marginBalance": 1,
    }
    assert all(d["latest_completed_date"] == "2018-01-02" for d in status["datasets"])
    assert all(d["flows_planned_through"] == "2018-01-02" for d in status["datasets"])
    assert status["source_blocks"] == [] and status["last_run"]["state"] == "completed"
    rows = read_flows(
        root, "institutional", "tpex", "2018-01-02", "2018-01-02", upper_bound="2018-01-02"
    )
    assert len(rows) == 3

    # the flows commands take --flows-root, never the global --root
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["--root", str(root), "flows-status"])
    code, out, _ = run(capsys, "flows-resume", "--flows-root", str(root))
    assert code == 0 and json.loads(out)["counts"]["claimed"] == 0
    code, out, _ = run(
        capsys, "flows-recheck-empty", "--flows-root", str(root), "--end", "2018-01-02"
    )
    assert code == 0 and json.loads(out)["counts"]["claimed"] == 0
    code, _, err = run(capsys, "flows-unblock", "--flows-root", str(root), "--source", "twse")
    assert code == 2 and "no recorded block" in err


def test_read_commands_refuse_a_flows_store_but_serve_a_normal_one(tmp_path, monkeypatch, capsys):
    net = Net()
    monkeypatch.setattr(
        cli,
        "OfficialWorkflow",
        functools.partial(cli.OfficialWorkflow, transport=net, now=net.now, sleep=net.sleep),
    )
    cache = make_cache(tmp_path / "research.sqlite3")
    flows = tmp_path / "flows"
    code, _, _ = run(
        capsys, "flows-backfill", "--flows-root", str(flows),
        "--calendar-cache", str(cache), "--end", "2018-01-02",
    )  # fmt: skip
    assert code == 0
    before = files(flows)
    commands = [
        ["status"],
        ["symbols"],
        ["quotes", "--symbol", "2330", "--source", "twse"],
        ["events"],
        ["corporate-actions"],
        ["event-links"],
        ["event-coverage"],
        ["observation-universe", "--date", "2018-01-02"],
        ["availability", "--start", "2018-01-02", "--end", "2018-01-02"],
    ]
    for command in commands:
        code, out, err = run(capsys, "--root", str(flows), *command)
        assert code == 2 and out == "" and "flows store" in err, command
    assert files(flows) == before

    normal = tmp_path / "normal"
    SQLiteStore(normal).initialize()
    code, out, _ = run(capsys, "--root", str(normal), "status")
    assert code == 0 and json.loads(out)
    code, out, _ = run(capsys, "--root", str(tmp_path / "absent"), "symbols")
    assert code == 0
