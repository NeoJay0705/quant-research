"""Read raw TPEx daily-quote files from a local official quotes store (read-only).

Only ``store.open_quotes_readonly`` is used to open the database and files are only read.
"""

from __future__ import annotations

import gzip
import sqlite3
from pathlib import Path

_GZIP_MAGIC = b"\x1f\x8b"
_MAX_BYTES = 256 * 1024 * 1024


def find_snapshot(db: sqlite3.Connection, quotes_root: Path, day: str) -> tuple[bytes, str] | None:
    """Latest valid TPEx ``dailyQuotes`` file of ``day`` as ``(bytes, fetched_at)``, else None."""
    try:
        row = db.execute(
            "SELECT raw_path, fetched_at FROM snapshots WHERE source='tpex' "
            "AND dataset='dailyQuotes' AND validation_state='valid' "
            "AND json_extract(params, '$.request.date')=? "
            "ORDER BY fetched_at DESC LIMIT 1",
            (day,),
        ).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    body = _read(quotes_root, str(row["raw_path"]))
    return None if body is None else (body, str(row["fetched_at"]))


def _read(quotes_root: Path, rel: str) -> bytes | None:
    base = quotes_root.expanduser().resolve()
    target = (base / rel).resolve()
    if base not in target.parents or not target.is_file():
        return None
    try:
        with open(target, "rb") as fh:
            head = fh.read(2)
            fh.seek(0)
            if head == _GZIP_MAGIC:
                with gzip.GzipFile(fileobj=fh) as gz:
                    body = gz.read(_MAX_BYTES + 1)
            else:
                body = fh.read(_MAX_BYTES + 1)
    except (OSError, EOFError):
        return None
    return body if 0 < len(body) <= _MAX_BYTES else None
