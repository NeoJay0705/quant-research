from __future__ import annotations

import sqlite3

import pytest

from quant_research.taiwan.derivatives import read, store

SHA = "c" * 64
STAMP = "2026-01-05T00:00:00+00:00"
DAYS = ("2020-12-30", "2020-12-31", "2021-01-04")


def _warrant(day, code="030001"):
    return {
        "trade_date": day, "market": "twse", "code": code, "name": "測試", "volume": 1, "trades": 1,
        "amount": 1, "open": 1.0, "high": 2.0, "low": 1.0, "close": 1.5, "best_bid": None,
        "best_bid_vol": None, "best_ask": None, "best_ask_vol": None,
    }  # fmt: skip


def _fut(day, contract="TXF"):
    return {
        "trade_date": day, "contract": contract, "expiry": "202101", "session": "一般",
        "open": 1.0, "high": 2.0, "low": 1.0, "close": 1.5, "change": 0.5, "volume": 10,
        "settle": 1.5, "open_interest": 5, "best_bid": None, "best_ask": None,
        "hist_high": None, "hist_low": None, "halted": 0, "spread_volume": None,
    }  # fmt: skip


def _terms(list_date, code="03004P"):
    row: dict[str, object] = {
        c: None for c in (
            "name", "issuer", "wtype", "quote_method", "exercise_start", "last_trade_date",
            "expiry", "settle_method", "issue_units", "underlying_symbol", "underlying_name",
            "ratio_latest", "strike_orig", "upper_orig", "lower_orig", "strike_latest",
            "upper_latest", "lower_latest",
        )
    }  # fmt: skip
    return {**row, "market": "twse", "code": code, "list_date": list_date}


def _adjust(day, codes="ABC"):
    return {
        "announce_date": day, "title": f"notice {day} {codes}", "contract_codes": codes,
        "action": "調整",
    }  # fmt: skip


@pytest.fixture
def root(tmp_path):
    path = store.init_root(tmp_path / "root")
    db = store.open_root_for_write(path)
    try:
        put = lambda t, rows: store.upsert(db, t, rows, source_snapshot=SHA, fetched_at=STAMP)  # noqa: E731
        put("warrant_daily", [_warrant(d) for d in DAYS] + [_warrant(DAYS[0], "030002")])
        put("fut_daily", [_fut(d) for d in DAYS] + [_fut(DAYS[1], "MTX")])
        put("warrant_terms", [_terms(d) for d in DAYS])
        put("contract_adjust", [_adjust(DAYS[0]), _adjust(DAYS[1], "QFF,CDF"), _adjust(DAYS[2])])
    finally:
        db.close()
    return path


def test_end_is_required_keyword(root):
    with pytest.raises(TypeError):
        read.load(root, "warrant_daily")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        read.load(root, "warrant_daily", "2020-12-31")  # type: ignore[misc]


def test_end_excludes_later_rows_for_every_date_column(root):
    for table, column in (
        ("warrant_daily", "trade_date"),
        ("fut_daily", "trade_date"),
        ("warrant_terms", "list_date"),
        ("contract_adjust", "announce_date"),
    ):
        rows = read.load(root, table, end="2020-12-31")
        assert rows, table
        assert max(str(r[column]) for r in rows) == "2020-12-31", table
        assert not [r for r in rows if str(r[column]).startswith("2021")], table
        assert {str(r[column]) for r in read.load(root, table, end="2021-01-04")} >= set(DAYS)


def test_start_symbols_and_row_shape(root):
    rows = read.load(root, "warrant_daily", end="2021-01-04", start="2020-12-31")
    assert [r["trade_date"] for r in rows] == ["2020-12-31", "2021-01-04"]
    assert rows[0]["source_snapshot"] == SHA and rows[0]["fetched_at"] == STAMP
    assert isinstance(rows[0], dict)
    only = read.load(root, "warrant_daily", end="2021-01-04", symbols=["030002"])
    assert [(r["code"], r["trade_date"]) for r in only] == [("030002", "2020-12-30")]
    assert read.load(root, "fut_daily", end="2021-01-04", symbols=["MTX"])[0]["contract"] == "MTX"
    assert read.load(root, "warrant_daily", end="2021-01-04", symbols=[]) == []
    assert read.load(root, "warrant_terms", end="2021-01-04", symbols=["03004P"])
    assert read.load(root, "warrant_terms", end="2021-01-04", symbols=["nothing"]) == []


def test_contract_adjust_symbols_match_any_named_code(root):
    rows = read.load(root, "contract_adjust", end="2021-01-04", symbols=["CDF"])
    assert [r["announce_date"] for r in rows] == ["2020-12-31"]
    rows = read.load(root, "contract_adjust", end="2020-12-30", symbols=["CDF"])
    assert rows == []


def test_argument_validation(root):
    for bad in ("2020-13-01", "20201231", "2020-1-1", "", "tomorrow"):
        with pytest.raises(ValueError, match="end"):
            read.load(root, "warrant_daily", end=bad)
    with pytest.raises(ValueError, match="start"):
        read.load(root, "warrant_daily", end="2020-12-31", start="2020/12/01")
    with pytest.raises(ValueError, match="start"):
        read.load(root, "warrant_daily", end="2020-12-30", start="2020-12-31")
    with pytest.raises(ValueError, match="symbols"):
        read.load(root, "warrant_daily", end="2020-12-31", symbols="030001")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown table"):
        read.load(root, "warrant_daily; DROP TABLE x", end="2020-12-31")


def test_missing_marker_and_missing_table_are_clear_errors(tmp_path, root):
    with pytest.raises(ValueError, match=".deriv-root"):
        read.load(tmp_path / "nothing", "warrant_daily", end="2020-12-31")
    unmarked = tmp_path / "unmarked"
    unmarked.mkdir()
    sqlite3.connect(unmarked / "derivatives.sqlite3").close()
    with pytest.raises(ValueError, match=".deriv-root"):
        read.load(unmarked, "warrant_daily", end="2020-12-31")
    (unmarked / ".deriv-root").touch()
    with pytest.raises(ValueError, match="does not exist"):
        read.load(unmarked, "warrant_daily", end="2020-12-31")
    (root / "derivatives.sqlite3").unlink()
    with pytest.raises(ValueError, match="derivatives.sqlite3"):
        read.load(root, "warrant_daily", end="2020-12-31")


def test_read_connection_is_read_only(root, monkeypatch):
    seen = []
    real = sqlite3.connect

    def spy(*args, **kwargs):
        conn = real(*args, **kwargs)
        seen.append((args, kwargs))
        return conn

    monkeypatch.setattr(sqlite3, "connect", spy)
    read.load(root, "warrant_daily", end="2020-12-31")
    assert seen and "mode=ro" in str(seen[0][0][0]) and seen[0][1].get("uri") is True
