"""Read-only access to the derivatives store."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from pathlib import Path

from ._common import check_iso
from .schema import TABLES
from .store import DB_NAME, MARKER

_CAPPED = frozenset({"security_names", "adjust_events"})


def _connect(root: str | Path) -> sqlite3.Connection:
    base = Path(root).expanduser()
    if not (base / MARKER).is_file():
        raise ValueError(f"not a derivatives root: {MARKER} is missing")
    path = base / DB_NAME
    if not path.is_file():
        raise ValueError(f"{DB_NAME} does not exist")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def load(
    root: str | Path,
    table: str,
    *,
    end: str,
    start: str | None = None,
    symbols: Sequence[str] | None = None,
) -> list[dict[str, object]]:
    """Rows of ``table`` dated on or before ``end`` (and on or after ``start``).

    The date column is ``trade_date``; ``list_date`` for ``warrant_terms`` and
    ``announce_date`` for ``contract_adjust``. ``symbols`` filters the contract / code / symbol
    column (for ``contract_adjust`` it matches any contract code named in the title).
    For ``security_names`` and ``adjust_events`` the date column is the first date of the row and
    ``last_date`` is capped at ``end``.
    """
    spec = TABLES.get(table)
    if spec is None:
        raise ValueError(f"unknown table {table!r}; expected one of {sorted(TABLES)}")
    last = check_iso(end, "end")
    first = check_iso(start, "start") if start is not None else None
    if first is not None and first > last:
        raise ValueError("start must not be after end")
    if isinstance(symbols, str):
        raise ValueError("symbols must be a sequence of strings")
    wanted = list(symbols) if symbols is not None else None
    db = _connect(root)
    try:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if exists is None:
            raise ValueError(f"table {table!r} does not exist in the store")
        sql = f"SELECT * FROM {table} WHERE {spec.date_column} <= ?"
        args: list[object] = [last]
        if first is not None:
            sql += f" AND {spec.date_column} >= ?"
            args.append(first)
        if wanted is not None and spec.code_column is not None:
            if not wanted:
                return []
            sql += f" AND {spec.code_column} IN ({','.join('?' for _ in wanted)})"
            args += wanted
        sql += " ORDER BY " + ", ".join(spec.key)
        rows = [dict(r) for r in db.execute(sql, args)]
    finally:
        db.close()
    if wanted is not None and spec.code_column is None:
        want = set(wanted)
        rows = [r for r in rows if want & set(str(r["contract_codes"]).split(","))]
    if table in _CAPPED:
        for r in rows:
            r["last_date"] = min(str(r["last_date"]), last)
    return rows
