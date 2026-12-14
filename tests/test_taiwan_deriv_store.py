from __future__ import annotations

import gzip
import hashlib
import sqlite3
from datetime import UTC, datetime

import pytest

from quant_research.taiwan.derivatives import store
from quant_research.taiwan.derivatives.schema import TABLES

SHA = "a" * 64
STAMP = "2025-12-01T00:00:00+00:00"
EXPECTED_TABLES = {
    "fut_daily",
    "large_trader",
    "contract_map",
    "contract_adjust",
    "warrant_daily",
    "warrant_terms",
    "oddlot_daily",
    "security_names",
    "adjust_events",
}


def _names(path, kind="table"):
    db = sqlite3.connect(path)
    try:
        rows = db.execute("SELECT name FROM sqlite_master WHERE type=?", (kind,)).fetchall()
    finally:
        db.close()
    return {r[0] for r in rows}


def test_init_root_creates_marker_databases_and_tables(tmp_path):
    root = store.init_root(tmp_path / "root")
    assert (root / ".deriv-root").is_file()
    assert (root / "raw").is_dir() and (root / "logs").is_dir()
    assert EXPECTED_TABLES <= _names(root / "derivatives.sqlite3")
    assert {"runs", "requests", "source_blocks"} <= _names(root / "audit.sqlite3")
    db = sqlite3.connect(root / "derivatives.sqlite3")
    try:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        columns = [r[1] for r in db.execute("PRAGMA table_info(oddlot_daily)")]
    finally:
        db.close()
    assert columns == [
        "trade_date", "market", "symbol", "name", "volume", "trades", "amount", "first", "last",
        "high", "low", "best_bid", "best_bid_vol", "best_ask", "best_ask_vol", "source_snapshot",
        "fetched_at",
    ]  # fmt: skip
    audit = sqlite3.connect(root / "audit.sqlite3")
    try:
        request_columns = [r[1] for r in audit.execute("PRAGMA table_info(requests)")]
    finally:
        audit.close()
    assert request_columns == [
        "request_id", "run_id", "source", "dataset", "params", "started_at", "finished_at",
        "first_success_at", "status", "http_status", "raw_sha256", "raw_path", "error",
    ]  # fmt: skip


def test_init_root_is_idempotent_and_keeps_rows(tmp_path):
    root = store.init_root(tmp_path)
    db = store.open_root_for_write(root)
    store.upsert(
        db, "contract_adjust", [_adjust("2025-12-08")], source_snapshot=SHA, fetched_at=STAMP
    )
    db.close()
    store.init_root(root)
    db = store.open_root_for_write(root)
    try:
        assert db.execute("SELECT COUNT(*) FROM contract_adjust").fetchone()[0] == 1
    finally:
        db.close()


def test_init_root_refuses_quotes_directory_and_unmarked_non_empty_directory(tmp_path):
    quotes = tmp_path / "quotes"
    quotes.mkdir()
    (quotes / "state.sqlite3").write_bytes(b"")
    with pytest.raises(ValueError, match="state.sqlite3"):
        store.init_root(quotes)
    assert not (quotes / ".deriv-root").exists()
    other = tmp_path / "other"
    other.mkdir()
    (other / "notes.txt").write_text("x")
    with pytest.raises(ValueError, match=".deriv-root"):
        store.init_root(other)
    assert not (other / ".deriv-root").exists()
    afile = tmp_path / "afile"
    afile.write_text("x")
    with pytest.raises(ValueError):
        store.init_root(afile)
    marked_and_quotes = store.init_root(tmp_path / "mixed")
    (marked_and_quotes / "state.sqlite3").write_bytes(b"")
    with pytest.raises(ValueError, match="state.sqlite3"):
        store.init_root(marked_and_quotes)


def test_open_root_for_write_refuses_quotes_directory(tmp_path):
    root = store.init_root(tmp_path / "root")
    (root / "state.sqlite3").write_bytes(b"")  # marker present but quotes database too
    with pytest.raises(ValueError, match="state.sqlite3"):
        store.open_root_for_write(root)
    with pytest.raises(ValueError, match="state.sqlite3"):
        store.open_audit(root)
    with pytest.raises(ValueError, match="state.sqlite3"):
        store.store_raw(root, "taifex", b"x")


def test_open_root_for_write_refuses_directory_without_marker(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(ValueError, match=".deriv-root"):
        store.open_root_for_write(plain)
    with pytest.raises(ValueError, match=".deriv-root"):
        store.open_root_for_write(tmp_path / "missing")
    with pytest.raises(ValueError, match=".deriv-root"):
        store.store_raw(plain, "taifex", b"x")
    assert list(plain.iterdir()) == []


def test_open_root_for_write_returns_usable_connection(tmp_path):
    root = store.init_root(tmp_path)
    db = store.open_root_for_write(root)
    try:
        db.execute("SELECT * FROM fut_daily").fetchall()
    finally:
        db.close()
    audit = store.open_audit(root)
    try:
        audit.execute("SELECT * FROM runs").fetchall()
    finally:
        audit.close()


def test_open_quotes_readonly_rejects_writes(tmp_path):
    quotes = tmp_path / "quotes"
    quotes.mkdir()
    seed = sqlite3.connect(quotes / "state.sqlite3")
    seed.execute("CREATE TABLE snapshots (id TEXT)")
    seed.execute("INSERT INTO snapshots VALUES ('a')")
    seed.commit()
    seed.close()
    db = store.open_quotes_readonly(quotes)
    try:
        assert db.execute("SELECT id FROM snapshots").fetchall()[0][0] == "a"
        with pytest.raises(sqlite3.OperationalError):
            db.execute("INSERT INTO snapshots VALUES ('b')")
        with pytest.raises(sqlite3.OperationalError):
            db.execute("CREATE TABLE extra (x)")
        with pytest.raises(sqlite3.OperationalError):
            db.execute("PRAGMA query_only=OFF")
            db.execute("DELETE FROM snapshots")
    finally:
        db.close()
    check = sqlite3.connect(quotes / "state.sqlite3")
    try:
        assert check.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 1
    finally:
        check.close()


def test_open_quotes_readonly_does_not_create_a_database(tmp_path):
    with pytest.raises(ValueError):
        store.open_quotes_readonly(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_store_raw_is_gzip_content_addressed_and_idempotent(tmp_path):
    root = store.init_root(tmp_path)
    body = "回應內容".encode() * 50
    when = datetime(2025, 12, 1, 23, 30, tzinfo=UTC)
    ref = store.store_raw(root, "taifex", body, now=when)
    digest = hashlib.sha256(body).hexdigest()
    assert ref.sha256 == digest
    assert ref.path == f"raw/taifex/20251201/{digest}.bin.gz"
    target = root / ref.path
    assert gzip.decompress(target.read_bytes()) == body
    assert store.read_raw(root, ref.path) == body
    before = target.stat().st_mtime_ns
    again = store.store_raw(root, "taifex", body, now=when)
    assert again == ref and target.stat().st_mtime_ns == before
    assert [p.name for p in target.parent.iterdir()] == [target.name]  # no temp files left
    other_day = store.store_raw(root, "taifex", body, now=datetime(2025, 12, 2, tzinfo=UTC))
    assert other_day.path.startswith("raw/taifex/20251202/")


def test_store_raw_rejects_bad_source_and_path_escape(tmp_path):
    root = store.init_root(tmp_path)
    for source in ("../x", "a/b", "", "UP"):
        with pytest.raises(ValueError):
            store.store_raw(root, source, b"x")
    with pytest.raises(ValueError):
        store.read_raw(root, "../outside.bin.gz")


def _adjust(day, title="公告某期貨（代號ABC）契約調整事宜。"):
    return {"announce_date": day, "title": title, "contract_codes": "ABC", "action": "調整"}


def _warrant(day, code="030001", close=1.5):
    return {
        "trade_date": day, "market": "twse", "code": code, "name": "測試", "volume": 1, "trades": 1,
        "amount": 1, "open": 1.0, "high": 2.0, "low": 1.0, "close": close, "best_bid": None,
        "best_bid_vol": None, "best_ask": None, "best_ask_vol": None,
    }  # fmt: skip


def test_upsert_replaces_on_key_and_records_meta(tmp_path):
    root = store.init_root(tmp_path)
    db = store.open_root_for_write(root)
    try:
        n = store.upsert(
            db, "warrant_daily", [_warrant("2025-12-01"), _warrant("2025-12-01", "030002")],
            source_snapshot=SHA, fetched_at=STAMP,
        )  # fmt: skip
        assert n == 2
        store.upsert(
            db, "warrant_daily", [_warrant("2025-12-01", close=1.7)],
            source_snapshot="b" * 64, fetched_at="2025-12-02T00:00:00+00:00",
        )  # fmt: skip
        rows = db.execute("SELECT * FROM warrant_daily ORDER BY code").fetchall()
    finally:
        db.close()
    assert len(rows) == 2
    assert rows[0]["close"] == 1.7 and rows[0]["source_snapshot"] == "b" * 64
    assert rows[0]["fetched_at"] == "2025-12-02T00:00:00+00:00"
    assert rows[1]["close"] == 1.5 and rows[1]["source_snapshot"] == SHA


def test_upsert_rejects_wrong_columns_table_and_snapshot(tmp_path):
    root = store.init_root(tmp_path)
    db = store.open_root_for_write(root)
    try:
        bad = _warrant("2025-12-01")
        del bad["close"]
        with pytest.raises(ValueError, match="columns"):
            store.upsert(db, "warrant_daily", [bad], source_snapshot=SHA, fetched_at=STAMP)
        with pytest.raises(ValueError, match="columns"):
            store.upsert(
                db, "warrant_daily", [{**_warrant("2025-12-01"), "x": 1}],
                source_snapshot=SHA, fetched_at=STAMP,
            )  # fmt: skip
        with pytest.raises(ValueError, match="unknown table"):
            store.upsert(db, "nope", [], source_snapshot=SHA, fetched_at=STAMP)
        with pytest.raises(ValueError, match="sha256"):
            store.upsert(db, "warrant_daily", [], source_snapshot="x", fetched_at=STAMP)
        assert db.execute("SELECT COUNT(*) FROM warrant_daily").fetchone()[0] == 0
    finally:
        db.close()


def test_schema_keys_match_design_tables():
    assert set(TABLES) == EXPECTED_TABLES
    assert TABLES["fut_daily"].key == ("trade_date", "contract", "expiry", "session")
    assert TABLES["large_trader"].key == ("trade_date", "contract", "expiry", "trader_type")
    assert TABLES["warrant_terms"].key == ("market", "code", "list_date")
    assert TABLES["warrant_daily"].key == ("trade_date", "market", "code")
    assert TABLES["oddlot_daily"].key == ("trade_date", "market", "symbol")
