from __future__ import annotations

import functools
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_taiwan_deriv_net_support import FakeNet  # noqa: E402
from test_taiwan_flows_support import make_cache  # noqa: E402

from quant_research.taiwan import cli  # noqa: E402
from quant_research.taiwan.derivatives import runner, store  # noqa: E402
from quant_research.taiwan.derivatives.endpoints import Response  # noqa: E402


def run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def patch_runner(monkeypatch, net):
    monkeypatch.setattr(
        cli,
        "DerivRunner",
        functools.partial(
            runner.Runner, transport=net, clock=net.clock, sleep=net.sleep, now=net.now
        ),
    )


def test_deriv_arguments_are_parsed():
    p = cli.parser()
    a = p.parse_args(
        [
            "deriv-backfill",
            "--deriv-root",
            "r",
            "--calendar-cache",
            "c.sqlite3",
            "--start",
            "2025-12-01",
            "--end",
            "2025-12-02",
            "--datasets",
            "D1,D5",
            "--quotes-root",
            "q",
            "--init",
            "--max-requests",
            "7",
        ]
    )
    assert (a.deriv_root, a.calendar_cache, a.datasets, a.quotes_root) == (
        "r",
        "c.sqlite3",
        "D1,D5",
        "q",
    )
    assert a.init is True and a.max_requests == 7
    a = p.parse_args(["deriv-backfill", "--deriv-root", "r", "--calendar-cache", "c",
                      "--start", "2025-12-01", "--end", "2025-12-02"])  # fmt: skip
    assert a.datasets is None and a.quotes_root is None and a.init is False
    a = p.parse_args(
        ["deriv-resume", "--deriv-root", "r", "--quotes-root", "q", "--max-requests", "3"]
    )
    assert (a.deriv_root, a.quotes_root, a.max_requests) == ("r", "q", 3)
    assert p.parse_args(["deriv-status", "--deriv-root", "r"]).command == "deriv-status"
    for bad in (["deriv-backfill", "--deriv-root", "r"], ["deriv-status"], ["deriv-resume"]):
        with pytest.raises(SystemExit):
            p.parse_args(bad)


def test_deriv_status_on_an_initialized_empty_root(tmp_path, capsys):
    root = store.init_root(tmp_path / "deriv")
    code, out, err = run(capsys, "deriv-status", "--deriv-root", str(root))
    assert code == 0 and err == ""
    doc = json.loads(out)
    assert doc["datasets"] == {} and doc["failed"] == [] and doc["active_blocks"] == []
    assert doc["failed_total"] == 0 and doc["last_run"] is None
    # status is read-only: no lock file, no raw files
    assert not (root / "deriv.lock").exists()
    code, _, err = run(capsys, "deriv-status", "--deriv-root", str(tmp_path / "missing"))
    assert code == 2 and "error" in err


def test_deriv_cli_backfill_status_and_resume(tmp_path, monkeypatch, capsys):
    net = FakeNet()
    patch_runner(monkeypatch, net)
    cache = make_cache(tmp_path / "calendar.sqlite3")
    root = tmp_path / "deriv"
    base = ["--deriv-root", str(root)]
    args = [
        "deriv-backfill",
        *base,
        "--calendar-cache",
        str(cache),
        "--start",
        "2018-01-02",
        "--end",
        "2018-01-05",
        "--datasets",
        "D4,D5",
    ]
    # the root must exist unless --init is given
    code, _, err = run(capsys, *args)
    assert code == 2 and not root.exists() and net.calls == []
    code, out, _ = run(capsys, *args, "--init", "--max-requests", "4")
    doc = json.loads(out)
    assert code == 1 and doc["state"] == "partial" and doc["requests"] == 4
    code, out, _ = run(capsys, "deriv-resume", *base)
    doc = json.loads(out)
    assert code == 0 and doc["state"] == "completed" and doc["requests"] == 3
    assert doc["datasets"] == {"D4": {"done": 3}, "D5": {"done": 4}}
    code, out, _ = run(capsys, "deriv-status", *base)
    status = json.loads(out)
    assert code == 0
    assert status["datasets"]["D4"] == {"latest_done": "2018-01-04", "states": {"done": 3}}
    assert status["datasets"]["D5"]["latest_done"] == "2018-01-05"
    assert status["last_run"]["command"] == "deriv-resume"
    # a repeat run requests nothing
    code, out, _ = run(capsys, *args)
    assert code == 0 and json.loads(out)["requests"] == 0


def test_deriv_cli_rejects_bad_windows_and_calendar_gaps_before_creating_a_root(
    tmp_path, monkeypatch, capsys
):
    net = FakeNet()
    patch_runner(monkeypatch, net)
    cache = make_cache(tmp_path / "calendar.sqlite3")
    root = tmp_path / "deriv"
    common = ["deriv-backfill", "--deriv-root", str(root), "--calendar-cache", str(cache), "--init"]
    for start, end in (
        ("2018-01-02", "2026-01-05"),
        ("2017-12-01", "2018-01-04"),
        ("2018-01-05", "2018-01-02"),
    ):
        code, _, err = run(capsys, *common, "--start", start, "--end", end)
        assert code == 2 and "error" in err
    code, _, err = run(
        capsys, *common, "--start", "2018-01-02", "--end", "2018-02-01"
    )  # beyond cache
    assert code != 0 and "error" in err
    code, _, err = run(
        capsys, *common, "--start", "2018-01-02", "--end", "2018-01-04", "--datasets", "D9"
    )
    assert code == 2
    assert not root.exists() and net.calls == []


def test_deriv_cli_blocked_host_exits_nonzero_with_message(tmp_path, monkeypatch, capsys):
    net = FakeNet()
    net.script["www.twse.com.tw"].extend([Response(429, b""), Response(429, b"")])
    patch_runner(monkeypatch, net)
    cache = make_cache(tmp_path / "calendar.sqlite3")
    code, out, err = run(
        capsys,
        "deriv-backfill",
        "--deriv-root",
        str(tmp_path / "deriv"),
        "--calendar-cache",
        str(cache),
        "--start",
        "2018-01-02",
        "--end",
        "2018-01-04",
        "--datasets",
        "D4",
        "--init",
    )
    assert code == 1
    assert json.loads(out)["state"] == "blocked"
    assert "blocked twice in a row on www.twse.com.tw" in err


def test_deriv_cli_busy_lock_exits_75(tmp_path, monkeypatch, capsys):
    net = FakeNet()
    patch_runner(monkeypatch, net)
    root = store.init_root(tmp_path / "deriv")
    with runner.write_lock(root):
        code, _, err = run(capsys, "deriv-resume", "--deriv-root", str(root))
    assert code == 75 and "already running" in err
    assert net.calls == []
