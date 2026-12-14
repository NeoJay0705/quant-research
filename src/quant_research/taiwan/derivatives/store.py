"""Local store for derivatives data: root directory guard, SQLite tables, raw file store.

A root holds ``.deriv-root`` (role marker), ``derivatives.sqlite3`` (WAL), ``audit.sqlite3``,
``raw/`` and ``logs/``. It is kept apart from the official quotes store (``state.sqlite3``).
"""

from __future__ import annotations

import gzip
import hashlib
import os
import re
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .schema import INDEXES, TABLES

MARKER = ".deriv-root"
DB_NAME = "derivatives.sqlite3"
AUDIT_NAME = "audit.sqlite3"
QUOTES_DB_NAME = "state.sqlite3"
_SOURCE = re.compile(r"[a-z0-9][a-z0-9_-]*")

AUDIT_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS runs ("
    "run_id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL, finished_at TEXT, "
    "command TEXT, status TEXT NOT NULL DEFAULT 'running', error TEXT)",
    "CREATE TABLE IF NOT EXISTS requests ("
    "request_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER REFERENCES runs(run_id), "
    "source TEXT NOT NULL, dataset TEXT NOT NULL, params TEXT NOT NULL, started_at TEXT NOT NULL, "
    "finished_at TEXT, first_success_at TEXT, status TEXT NOT NULL, http_status INTEGER, "
    "raw_sha256 TEXT, raw_path TEXT, error TEXT)",
    "CREATE INDEX IF NOT EXISTS requests_by_dataset ON requests(source, dataset, status)",
    "CREATE TABLE IF NOT EXISTS source_blocks ("
    "source TEXT NOT NULL, blocked_at TEXT NOT NULL, blocked_until TEXT, reason TEXT, "
    "consecutive INTEGER NOT NULL DEFAULT 1, PRIMARY KEY (source, blocked_at))",
)


def _root_path(path: str | Path) -> Path:
    return Path(path).expanduser()


def init_root(path: str | Path) -> Path:
    """Create (or re-open) a derivatives root; refuse any directory of another role."""
    root = _root_path(path)
    if (root / QUOTES_DB_NAME).exists():
        raise ValueError("refusing a directory that contains state.sqlite3")
    if root.exists():
        if not root.is_dir():
            raise ValueError("root path is not a directory")
        if not (root / MARKER).exists() and any(root.iterdir()):
            raise ValueError(f"refusing a non-empty directory without {MARKER}")
    root.mkdir(parents=True, exist_ok=True)
    (root / MARKER).touch()
    (root / "raw").mkdir(exist_ok=True)
    (root / "logs").mkdir(exist_ok=True)
    db = _connect(root / DB_NAME)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        with db:
            for table in TABLES.values():
                db.execute(table.create_sql())
            for statement in INDEXES:
                db.execute(statement)
    finally:
        db.close()
    audit = _connect(root / AUDIT_NAME)
    try:
        audit.execute("PRAGMA journal_mode=WAL")
        with audit:
            for statement in AUDIT_SCHEMA:
                audit.execute(statement)
    finally:
        audit.close()
    return root


def _connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    return db


def check_write_root(path: str | Path) -> Path:
    """Return the root path if it may be written to, otherwise raise ``ValueError``."""
    root = _root_path(path)
    if (root / QUOTES_DB_NAME).exists():
        raise ValueError("refusing a directory that contains state.sqlite3")
    if not (root / MARKER).is_file():
        raise ValueError(f"not a derivatives root: {MARKER} is missing")
    return root


def open_root_for_write(path: str | Path) -> sqlite3.Connection:
    """Open ``derivatives.sqlite3`` for writing after the role checks."""
    root = check_write_root(path)
    if not (root / DB_NAME).is_file():
        raise ValueError(f"{DB_NAME} is missing; initialise the root first")
    return _connect(root / DB_NAME)


def open_audit(path: str | Path) -> sqlite3.Connection:
    """Open ``audit.sqlite3`` for writing after the role checks."""
    root = check_write_root(path)
    if not (root / AUDIT_NAME).is_file():
        raise ValueError(f"{AUDIT_NAME} is missing; initialise the root first")
    return _connect(root / AUDIT_NAME)


@dataclass(frozen=True)
class RawRef:
    sha256: str
    path: str  # relative to the root


def store_raw(path: str | Path, source: str, body: bytes, *, now: datetime | None = None) -> RawRef:
    """Write ``body`` gzip-compressed to ``raw/<source>/<UTC YYYYMMDD>/<sha256>.bin.gz``.

    The digest is taken over the uncompressed bytes. Repeating a call is a no-op.
    """
    root = check_write_root(path)
    if not _SOURCE.fullmatch(source):
        raise ValueError("invalid source name")
    stamp = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y%m%d")
    digest = hashlib.sha256(body).hexdigest()
    rel = f"raw/{source}/{stamp}/{digest}.bin.gz"
    target = root / rel
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{digest}.{os.getpid()}.tmp")
        try:
            with open(tmp, "wb") as raw_file:
                with gzip.GzipFile(fileobj=raw_file, mode="wb", mtime=0) as gz:
                    gz.write(body)
                raw_file.flush()
                os.fsync(raw_file.fileno())
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
    return RawRef(digest, rel)


def read_raw(path: str | Path, rel: str) -> bytes:
    """Return the uncompressed bytes of a stored raw file (path relative to the root)."""
    root = _root_path(path).resolve()
    target = (root / rel).resolve()
    if root not in target.parents:
        raise ValueError("raw path escapes the root")
    with gzip.open(target, "rb") as fh:
        return fh.read()


def upsert(
    db: sqlite3.Connection,
    table: str,
    rows: Iterable[Mapping[str, object]],
    *,
    source_snapshot: str,
    fetched_at: str,
) -> int:
    """INSERT OR REPLACE ``rows`` on the table key and commit; returns the row count."""
    spec = TABLES.get(table)
    if spec is None:
        raise ValueError(f"unknown table {table!r}")
    if not re.fullmatch(r"[0-9a-f]{64}", source_snapshot):
        raise ValueError("source_snapshot must be a sha256 hex digest")
    expected = set(spec.data_columns)
    batch: list[dict[str, object]] = []
    for row in rows:
        if set(row) != expected:
            raise ValueError(f"{table} row has wrong columns")
        batch.append({**row, "source_snapshot": source_snapshot, "fetched_at": fetched_at})
    cols = spec.all_columns
    sql = (
        f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) "
        f"VALUES ({', '.join(':' + c for c in cols)})"
    )
    with db:
        db.executemany(sql, batch)
    return len(batch)


def open_quotes_readonly(quotes_root: str | Path) -> sqlite3.Connection:
    """Open the official quotes database read-only (``mode=ro`` and ``query_only``)."""
    path = (_root_path(quotes_root) / QUOTES_DB_NAME).resolve()
    if not path.is_file():
        raise ValueError("quotes database does not exist")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db
