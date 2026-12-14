from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_taiwan_deriv_derive_support import (  # noqa: E402
    fut_row,
    lt_row,
    make_quotes,
    put,
    table_rows,
)

from quant_research.taiwan import cli  # noqa: E402
from quant_research.taiwan.derivatives import derive, read, runner, store  # noqa: E402

D3 = "2018-01-03"


def days(n):
    first = date(2018, 1, 2)
    return [(first + timedelta(days=i)).isoformat() for i in range(n)]


def names(root):
    return sorted(
        (r["symbol"], r["market"], r["name"], r["first_date"], r["last_date"])
        for r in table_rows(root, "security_names")
    )


def mapping(root):
    return {
        (r["trade_date"], r["contract"]): (
            r["quote_contract"], r["underlying_symbol"], r["match_method"], r["quote_match"]
        )
        for r in table_rows(root, "contract_map")
    }  # fmt: skip


@pytest.fixture
def root(tmp_path):
    return store.init_root(tmp_path / "deriv")


def test_name_key_strips_spaces_prefix_and_suffix():
    assert derive.name_key("小型 台泥 期貨") == "台泥"
    assert derive.name_key("台泥期貨") == "台泥"
    assert derive.name_key("小型期貨") == ""
    assert derive.name_key("期貨期貨") == "期貨"  # only one trailing suffix is removed
    assert derive.name_key("小型小型台泥期貨") == "小型台泥"


def test_security_names_runs_split_on_name_change_and_skip_missing_names(tmp_path, root):
    quotes = make_quotes(
        tmp_path / "q",
        [
            ("2330", "2018-01-02", "甲", "twse"),
            ("2330", "2018-01-03", None, "twse"),  # nameless record: skipped, run continues
            ("2330", "2018-01-04", "甲", "twse"),
            ("2330", "2018-01-05", "乙", "twse"),
            ("2330", "2018-01-08", "乙", "twse"),
            ("2330", "2018-01-09", "甲", "twse"),  # the old name returns: a new run
            ("9999", "2018-01-02", None, None),  # never named: no row
            ("6488", "2018-01-02", "丙", "tpex"),
            ("6488", "2018-01-03", "  丙  ", "tpex"),
        ],
    )
    summary = derive.derive(root, quotes)
    assert names(root) == [
        ("2330", "twse", "乙", "2018-01-05", "2018-01-08"),
        ("2330", "twse", "甲", "2018-01-02", "2018-01-04"),
        ("2330", "twse", "甲", "2018-01-09", "2018-01-09"),
        ("6488", "tpex", "丙", "2018-01-02", "2018-01-03"),
    ]
    assert summary["rows"]["security_names"] == 4  # type: ignore[index]
    assert isinstance(summary["quotes_scan_seconds"], float)
    assert isinstance(summary["elapsed_seconds"], float)


def test_security_names_market_change_starts_a_new_run(tmp_path, root):
    quotes = make_quotes(
        tmp_path / "q",
        [("1234", "2018-01-02", "同名", "tpex"), ("1234", "2018-01-03", "同名", "twse")],
    )
    derive.derive(root, quotes)
    assert names(root) == [
        ("1234", "tpex", "同名", "2018-01-02", "2018-01-02"),
        ("1234", "twse", "同名", "2018-01-03", "2018-01-03"),
    ]


def test_contract_map_methods_and_quote_match(tmp_path, root):
    quotes = make_quotes(
        tmp_path / "q",
        [
            # same_day, with the 小型 prefix, the 期貨 suffix and spaces in the contract name
            *[("1101", d, "台泥", "twse") for d in ("2018-01-02", D3, "2018-01-04")],
            # near_365: the only run is five months away
            ("2002", "2018-06-01", "中鋼", "twse"),
            # outside +-365 days: unmapped
            ("2003", "2019-06-01", "遠東", "twse"),
            # two symbols on the same day: ambiguous
            ("3001", D3, "雙胞", "twse"),
            ("3002", D3, "雙胞", "tpex"),
            # two symbols at the same distance: tie, unmapped
            ("4001", "2018-01-10", "平手", "twse"),
            ("4002", "2017-12-27", "平手", "twse"),
            # two symbols at different distances: the nearer one
            ("4003", "2018-01-05", "近者", "twse"),
            ("4004", "2018-03-01", "近者", "twse"),
        ],
    )
    put(
        root,
        "large_trader",
        [
            lt_row(D3, "CA", "台泥期貨"),
            lt_row(D3, "CA", "台泥期貨", expiry="202802", trader_type=1),  # same pair, one row
            lt_row(D3, "CB", "小型台泥期貨"),
            lt_row(D3, "CC", "小型 台 泥 期貨"),
            lt_row(D3, "CD", "中鋼期貨"),
            lt_row(D3, "CE", "遠東期貨"),
            lt_row(D3, "CF", "雙胞期貨"),
            lt_row(D3, "CG", "平手期貨"),
            lt_row(D3, "CH", "近者期貨"),
            lt_row(D3, "CI", "查無此名期貨"),
            lt_row("2018-01-04", "CA", "台泥期貨"),
        ],
    )
    put(
        root,
        "fut_daily",
        [
            fut_row(D3, "CAF"),
            fut_row(D3, "CB"),  # no F code, the bare code exists: same
            fut_row(D3, "CCF"),
            fut_row(D3, "CC"),  # both exist: the F code wins
            fut_row(D3, "CDF", session="盤後"),  # any session counts
            fut_row("2018-01-04", "CA"),  # bare code on a later date
        ],
    )
    derive.derive(root, quotes)
    got = mapping(root)
    assert got[(D3, "CA")] == ("CAF", "1101", "same_day", "suffix_F")
    assert got[(D3, "CB")] == ("CB", "1101", "same_day", "same")
    assert got[(D3, "CC")] == ("CCF", "1101", "same_day", "suffix_F")
    assert got[(D3, "CD")] == ("CDF", "2002", "near_365", "suffix_F")
    assert got[(D3, "CE")] == (None, None, "unmapped", "none")
    assert got[(D3, "CF")] == (None, None, "ambiguous", "none")
    assert got[(D3, "CG")] == (None, None, "unmapped", "none")
    assert got[(D3, "CH")] == (None, "4003", "near_365", "none")
    assert got[(D3, "CI")] == (None, None, "unmapped", "none")
    assert got[("2018-01-04", "CA")] == ("CA", "1101", "same_day", "same")
    assert len(got) == 10
    rows = {(r["trade_date"], r["contract"]): r for r in table_rows(root, "contract_map")}
    assert rows[(D3, "CC")]["contract_name"] == "小型 台 泥 期貨"


def test_contract_map_name_changes_over_time_use_the_run_of_the_date(tmp_path, root):
    quotes = make_quotes(
        tmp_path / "q",
        [
            ("5001", "2018-01-02", "舊名", "twse"),
            ("5001", "2018-01-03", "舊名", "twse"),
            ("5001", "2018-01-04", "新名", "twse"),
        ],
    )
    put(
        root, "large_trader", [lt_row(D3, "XA", "舊名期貨"), lt_row("2018-01-04", "XA", "舊名期貨")]
    )
    derive.derive(root, quotes)
    got = mapping(root)
    assert got[(D3, "XA")][1:3] == ("5001", "same_day")
    assert got[("2018-01-04", "XA")][1:3] == ("5001", "near_365")  # name ended the day before


def test_adjust_events_split_on_gaps_and_ignore_unmatched_codes_and_sessions(tmp_path, root):
    d = days(20)
    fut = [fut_row(x, "CJF") for i, x in enumerate(d) if i != 5]
    fut.append(fut_row(d[5], "CJF", session="盤後"))  # a trading date with an after-hours row only
    fut.append(fut_row(d[0], "ZZ1"))  # no ZZF anywhere: ignored
    fut += [fut_row(d[i], "CJ1") for i in (0, 1, 2, 9, 10, 12)]
    fut.append(fut_row(d[15], "CJ1", session="盤後"))  # after-hours rows do not extend a run
    fut += [fut_row(d[i], "CJ2") for i in (0, 1, 7)]
    fut += [fut_row(d[3], "CJ10"), fut_row(d[3], "C1"), fut_row(d[3], "TXF"), fut_row(d[3], "cj1")]
    put(root, "fut_daily", fut)
    derive.derive(root, make_quotes(tmp_path / "q", []))
    got = [
        (r["prefix"], r["adjusted_code"], r["effective_date"], r["last_date"])
        for r in table_rows(root, "adjust_events")
    ]
    assert got == [
        ("CJ", "CJ1", d[0], d[2]),
        ("CJ", "CJ1", d[9], d[12]),  # 6 trading dates (d[3]..d[8]) in between: new event
        ("CJ", "CJ2", d[0], d[7]),  # exactly 5 dates in between: same event
    ]


def test_adjust_events_by_year_in_summary(tmp_path, root):
    fut = [fut_row("2018-01-02", "CJF"), fut_row("2018-01-02", "CJ1")]
    fut += [fut_row(d, "CJF") for d in days(30)[1:]]  # trading dates in between
    fut += [fut_row("2019-03-04", "CJF"), fut_row("2019-03-04", "CJ1")]
    put(root, "fut_daily", fut)
    summary = derive.derive(root, make_quotes(tmp_path / "q", []))
    assert summary["adjust_events_by_year"] == {"2018": 1, "2019": 1}
    assert summary["rows"] == {"security_names": 0, "contract_map": 0, "adjust_events": 2}
    assert summary["contract_map_by_method"] == {}


def test_derive_is_idempotent_and_leaves_the_quotes_store_untouched(tmp_path, root):
    quotes = make_quotes(
        tmp_path / "q", [("1101", D3, "台泥", "twse"), ("1101", "2018-01-04", "台泥", "twse")]
    )
    put(root, "large_trader", [lt_row(D3, "CA", "台泥期貨")])
    put(root, "fut_daily", [fut_row(D3, "CAF"), fut_row(D3, "CJF"), fut_row(D3, "CJ1")])

    def snapshot(folder):
        return {
            p.name: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in sorted(folder.iterdir())
        }

    before = snapshot(quotes)
    first = derive.derive(root, quotes)
    tables = {t: table_rows(root, t) for t in ("security_names", "contract_map", "adjust_events")}
    assert [len(v) for v in tables.values()] == [1, 1, 1]
    second = derive.derive(root, quotes)
    again = {t: table_rows(root, t) for t in tables}
    assert again == tables
    assert first["rows"] == second["rows"] == {
        "security_names": 1, "contract_map": 1, "adjust_events": 1
    }  # fmt: skip
    assert snapshot(quotes) == before
    # downloaded tables are not touched
    assert len(table_rows(root, "fut_daily")) == 3


def test_derive_replaces_rows_that_no_longer_derive(tmp_path, root):
    quotes = make_quotes(tmp_path / "q", [("1101", D3, "台泥", "twse")])
    put(root, "large_trader", [lt_row(D3, "CA", "台泥期貨"), lt_row(D3, "CB", "台泥期貨")])
    derive.derive(root, quotes)
    assert len(table_rows(root, "contract_map")) == 2
    db = store.open_root_for_write(root)
    try:
        with db:
            db.execute("DELETE FROM large_trader WHERE contract='CB'")
    finally:
        db.close()
    derive.derive(root, quotes)
    assert [r["contract"] for r in table_rows(root, "contract_map")] == ["CA"]


def test_derive_recreates_a_contract_map_table_of_an_older_layout(tmp_path, root):
    db = store.open_root_for_write(root)
    try:
        with db:
            db.execute("DROP TABLE contract_map")
            db.execute(
                "CREATE TABLE contract_map (trade_date TEXT, contract TEXT, quote_contract TEXT, "
                "underlying_symbol TEXT, match_method TEXT, contract_name TEXT, "
                "source_snapshot TEXT, fetched_at TEXT)"
            )
            db.execute("DROP TABLE security_names")
    finally:
        db.close()
    derive.derive(root, make_quotes(tmp_path / "q", []))
    db = sqlite3.connect(root / "derivatives.sqlite3")
    try:
        columns = [r[1] for r in db.execute("PRAGMA table_info(contract_map)")]
        assert "quote_match" in columns
        assert db.execute("SELECT COUNT(*) FROM security_names").fetchone()[0] == 0
    finally:
        db.close()


def test_derive_refuses_bad_roots_and_a_busy_lock(tmp_path, root):
    quotes = make_quotes(tmp_path / "q", [])
    with pytest.raises(ValueError, match="not a derivatives root"):
        derive.derive(tmp_path / "plain", quotes)
    with pytest.raises(ValueError, match="state.sqlite3"):
        derive.derive(quotes, quotes)  # the quotes store is never a write target
    with pytest.raises(ValueError, match="quotes database does not exist"):
        derive.derive(root, tmp_path / "missing")
    with runner.write_lock(root):
        with pytest.raises(runner.BusyError):
            derive.derive(root, quotes)


def test_quotes_store_is_opened_read_only(tmp_path, root, monkeypatch):
    quotes = make_quotes(tmp_path / "q", [("1101", D3, "台泥", "twse")])
    opened = []
    real = store.open_quotes_readonly

    def spy(path):
        db = real(path)
        opened.append(db)
        return db

    monkeypatch.setattr(store, "open_quotes_readonly", spy)
    derive.derive(root, quotes)
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError):  # closed after use
        opened[0].execute("SELECT 1")
    ro = real(quotes)
    try:
        with pytest.raises(sqlite3.OperationalError):
            ro.execute("DELETE FROM records")
    finally:
        ro.close()


def test_read_caps_last_date_of_derived_runs_at_end(tmp_path, root):
    quotes = make_quotes(
        tmp_path / "q", [("1101", d, "台泥", "twse") for d in ("2018-01-02", D3, "2018-01-04")]
    )
    put(root, "fut_daily", [fut_row(d, c) for d in days(12) for c in ("CJF", "CJ1")])
    derive.derive(root, quotes)
    rows = read.load(root, "security_names", end=D3)
    assert [(r["first_date"], r["last_date"]) for r in rows] == [("2018-01-02", D3)]
    assert read.load(root, "security_names", end="2018-01-02", symbols=["9999"]) == []
    events = read.load(root, "adjust_events", end="2018-01-05")
    assert [(r["effective_date"], r["last_date"]) for r in events] == [("2018-01-02", "2018-01-05")]
    assert read.load(root, "adjust_events", end="2018-01-01") == []


def test_cli_deriv_derive_prints_a_summary(tmp_path, root, capsys):
    quotes = make_quotes(tmp_path / "q", [("1101", D3, "台泥", "twse")])
    put(root, "large_trader", [lt_row(D3, "CA", "台泥期貨")])
    code = cli.main(["deriv-derive", "--deriv-root", str(root), "--quotes-root", str(quotes)])
    out = capsys.readouterr()
    doc = json.loads(out.out)
    assert code == 0 and out.err == ""
    assert doc["rows"] == {"security_names": 1, "contract_map": 1, "adjust_events": 0}
    assert doc["contract_map_by_method"] == {"same_day": 1}
    assert {"quotes_scan_seconds", "elapsed_seconds", "adjust_events_by_year"} <= set(doc)
    code = cli.main(
        ["deriv-derive", "--deriv-root", str(tmp_path / "nope"), "--quotes-root", str(quotes)]
    )
    assert code == 2 and "error" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["deriv-derive", "--deriv-root", "r"])


# -- name normalization and code propagation ----------------------------------------------------


def test_security_key_strips_whitespace_and_one_trailing_star():
    assert derive.security_key("國巨*") == "國巨"
    assert derive.security_key(" 台 泥 *") == "台泥"
    assert derive.security_key("甲**") == "甲*"
    assert derive.security_key("乙*丙") == "乙*丙"
    assert derive.security_key("台泥") == "台泥"


def test_star_and_inner_spaces_in_security_names_match_contract_names(tmp_path, root):
    quotes = make_quotes(
        tmp_path / "q",
        [("2327", D3, "國巨*", "twse"), ("1101", D3, "台 泥", "twse")],
    )
    put(root, "large_trader", [lt_row(D3, "QA", "國巨期貨"), lt_row(D3, "QB", "台泥期貨")])
    derive.derive(root, quotes)
    got = mapping(root)
    assert got[(D3, "QA")][1:3] == ("2327", "same_day")
    assert got[(D3, "QB")][1:3] == ("1101", "same_day")


def test_code_propagation_fills_unmapped_rows_and_keeps_name_matches(tmp_path, root):
    d4, d5, d6 = "2018-01-04", "2018-01-05", "2018-01-06"
    quotes = make_quotes(
        tmp_path / "q",
        [
            ("1101", D3, "台泥", "twse"),
            ("1101", d4, "台泥", "twse"),
            ("2002", "2018-06-01", "中鋼", "twse"),
        ],
    )
    put(
        root,
        "large_trader",
        [
            lt_row(D3, "CM", "舊稱期貨"),  # historical name that no quote carries: unmapped
            lt_row(d4, "CM", "台泥期貨"),  # same_day
            lt_row(d5, "CM", "台泥期貨"),  # near_365 (the run ended a day earlier)
            lt_row(d6, "CM", "另一舊稱期貨"),  # unmapped
            lt_row(D3, "CN", "小型舊稱期貨"),  # a mini contract is its own code: never filled
            lt_row(D3, "CP", "中鋼期貨"),  # near_365
            lt_row(d4, "CP", "又一舊稱期貨"),  # unmapped, filled from the same code
            lt_row(D3, "CQ", "查無期貨"),  # a code without any match
        ],
    )
    summary = derive.derive(root, quotes)
    got = mapping(root)
    assert got[(D3, "CM")][1:3] == ("1101", "code_propagated")
    assert got[(d4, "CM")][1:3] == ("1101", "same_day")
    assert got[(d5, "CM")][1:3] == ("1101", "near_365")
    assert got[(d6, "CM")][1:3] == ("1101", "code_propagated")
    assert got[(D3, "CN")][1:3] == (None, "unmapped")
    assert got[(D3, "CP")][1:3] == ("2002", "near_365")
    assert got[(d4, "CP")][1:3] == ("2002", "code_propagated")
    assert got[(D3, "CQ")][1:3] == (None, "unmapped")
    assert summary["contract_map_by_method"] == {
        "code_propagated": 3,
        "near_365": 2,
        "same_day": 1,
        "unmapped": 2,
    }
    assert summary["contract_map_conflicts"] == []


def test_code_with_two_symbols_is_a_conflict_and_stays_unmapped(tmp_path, root):
    d4, d5 = "2018-01-04", "2018-01-05"
    quotes = make_quotes(
        tmp_path / "q",
        [
            ("6001", D3, "甲公司", "twse"),
            ("6002", d4, "乙公司", "twse"),
        ],
    )
    put(
        root,
        "large_trader",
        [
            lt_row(D3, "ZZ", "甲公司期貨"),
            lt_row(d4, "ZZ", "乙公司期貨"),
            lt_row(d5, "ZZ", "未知期貨"),
        ],
    )
    summary = derive.derive(root, quotes)
    got = mapping(root)
    assert got[(D3, "ZZ")][1:3] == ("6001", "same_day")
    assert got[(d4, "ZZ")][1:3] == ("6002", "same_day")
    assert got[(d5, "ZZ")][1:3] == (None, "unmapped")
    assert summary["contract_map_conflicts"] == [
        {
            "code": "ZZ",
            "symbols": ["6001", "6002"],
            "names": ["乙公司期貨", "未知期貨", "甲公司期貨"],
            "first_date": D3,
            "last_date": d5,
        }
    ]
    assert summary["contract_map_by_method"] == {"same_day": 2, "unmapped": 1}
