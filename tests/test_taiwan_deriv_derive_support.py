"""Synthetic fixtures shared by the derive and report tests."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from quant_research.taiwan.derivatives import store

SHA = "d" * 64
STAMP = "2018-02-01T00:00:00+00:00"


def fut_row(day, contract, *, expiry="202801", session="一般", volume=10, **extra):
    row = {
        "trade_date": day, "contract": contract, "expiry": expiry, "session": session,
        "open": 1.0, "high": 2.0, "low": 1.0, "close": 1.5, "change": 0.5, "volume": volume,
        "settle": 1.5, "open_interest": 5, "best_bid": 1.0, "best_ask": 2.0,
        "hist_high": 3.0, "hist_low": 0.5, "halted": 0, "spread_volume": 0,
    }  # fmt: skip
    return {**row, **extra}


def lt_row(day, contract, name, *, expiry="202801", trader_type=0):
    return {
        "trade_date": day, "contract": contract, "contract_name": name, "expiry": expiry,
        "trader_type": trader_type, "top5_buy": 1, "top5_sell": 1, "top10_buy": 2,
        "top10_sell": 2, "market_oi": 10,
    }  # fmt: skip


def warrant_row(day, code, amount, market="twse"):
    return {
        "trade_date": day, "market": market, "code": code, "name": "x", "volume": 1, "trades": 1,
        "amount": amount, "open": 1.0, "high": 2.0, "low": 1.0, "close": 1.5, "best_bid": None,
        "best_bid_vol": None, "best_ask": None, "best_ask_vol": None,
    }  # fmt: skip


def oddlot_row(day, symbol, market="twse"):
    return {
        "trade_date": day, "market": market, "symbol": symbol, "name": "x", "volume": 1,
        "trades": 1, "amount": 1, "first": 1.0, "last": 1.0, "high": 1.0, "low": 1.0,
        "best_bid": None, "best_bid_vol": None, "best_ask": None, "best_ask_vol": None,
    }  # fmt: skip


def terms_row(market, code, list_date, *, last_trade_date=None, expiry=None):
    row: dict[str, object] = {
        c: None for c in (
            "name", "issuer", "wtype", "quote_method", "exercise_start", "settle_method",
            "issue_units", "underlying_symbol", "underlying_name", "ratio_latest",
            "strike_orig", "upper_orig", "lower_orig", "strike_latest", "upper_latest",
            "lower_latest",
        )
    }  # fmt: skip
    return {
        **row, "market": market, "code": code, "list_date": list_date,
        "last_trade_date": last_trade_date, "expiry": expiry,
    }  # fmt: skip


def map_row(day, contract, quote, symbol, method, name, flag="suffix_F"):
    return {
        "trade_date": day, "contract": contract, "quote_contract": quote,
        "underlying_symbol": symbol, "match_method": method, "contract_name": name,
        "quote_match": flag,
    }  # fmt: skip


def put(root, table, rows):
    db = store.open_root_for_write(root)
    try:
        store.upsert(db, table, rows, source_snapshot=SHA, fetched_at=STAMP)
    finally:
        db.close()


def make_quotes(path: Path, rows) -> Path:
    """Synthetic official quotes store; rows are ``(symbol, date, name, market)``."""
    path.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path / "state.sqlite3")
    try:
        db.execute(
            "CREATE TABLE records (id INTEGER PRIMARY KEY, snapshot_id TEXT NOT NULL, "
            "kind TEXT NOT NULL, symbol TEXT, record_date TEXT, record_key TEXT, "
            "payload TEXT NOT NULL, quality_flags TEXT NOT NULL DEFAULT '[]')"
        )
        db.execute("CREATE INDEX records_lookup ON records(kind, symbol, record_date)")
        for symbol, day, name, market in rows:
            payload = {"kind": "quote", "close": "1.0", "market": market}
            if name is not None:
                payload["name"] = name
            db.execute(
                "INSERT INTO records (snapshot_id, kind, symbol, record_date, record_key, payload)"
                " VALUES ('s', 'quote', ?, ?, 'k', ?)",
                (symbol, day, json.dumps(payload, ensure_ascii=False)),
            )
        db.execute(
            "INSERT INTO records (snapshot_id, kind, symbol, record_date, record_key, payload) "
            "VALUES ('s', 'event', '1101', '2018-01-03', 'k', '{\"name\": \"事件\"}')"
        )
        db.commit()
    finally:
        db.close()
    return path


def table_rows(root, table):
    """Data rows of a table without the fetch time, as a sorted list of dicts."""
    db = sqlite3.connect(Path(root) / "derivatives.sqlite3")
    db.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in db.execute(f"SELECT * FROM {table}")]
    finally:
        db.close()
    for r in rows:
        r.pop("fetched_at")
    return sorted(rows, key=lambda r: json.dumps(r, sort_keys=True, ensure_ascii=False))
