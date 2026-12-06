"""Read-only research access to the institutional-flow / margin store (design §6)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from datetime import date
from pathlib import Path

FLOWS_START = "2018-01-02"
_DATASETS = {
    "institutional": {"twse": "T86", "tpex": "instiDailyTrade"},
    "margin": {"twse": "MI_MARGN", "tpex": "marginBalance"},
}
_KINDS = {"institutional": "flow_institutional", "margin": "flow_margin"}


class IncompleteFlowRangeError(RuntimeError):
    """The requested range is not fully covered by 完成 tasks; ``dates`` lists the offenders."""

    def __init__(self, message: str, dates: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.dates = list(dates)


def _iso(value: str, name: str) -> str:
    try:
        if isinstance(value, str) and date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise ValueError(f"{name} must be valid YYYY-MM-DD")


def _connect(root: str | Path) -> sqlite3.Connection:
    path = Path(root).expanduser() / "state.sqlite3"
    if not path.exists():
        raise ValueError("flows store does not exist")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    try:
        role = db.execute("SELECT value FROM settings WHERE key='store_role'").fetchone()
    except sqlite3.Error as exc:
        db.close()
        raise ValueError(f"not a flows store: {exc}") from exc
    if role is None or role[0] != "flows":
        db.close()
        raise ValueError("store has no store_role='flows'")
    return db


def _check_args(start: str, end: str, upper_bound: str) -> tuple[str, str]:
    first, last, bound = _iso(start, "start"), _iso(end, "end"), _iso(upper_bound, "upper_bound")
    if last > bound:
        raise ValueError("end exceeds upper_bound")
    if first > last:
        raise ValueError("start must not be after end")
    return first, last


def _snapshots(
    db: sqlite3.Connection, market: str, dataset: str, start: str, end: str
) -> list[str]:
    """Snapshot ids of the latest editions in range; raise if any is not 完成."""
    if start < FLOWS_START:
        raise IncompleteFlowRangeError(f"start precedes {FLOWS_START}", [start])
    row = db.execute(
        "SELECT value FROM settings WHERE key=?", (f"flows_planned_through:{market}",)
    ).fetchone()
    if row is None or end > row[0]:
        raise IncompleteFlowRangeError(
            f"end is beyond planned range of {market} (planned through {row[0] if row else None})",
            [end],
        )
    rows = db.execute(
        "SELECT t.expected_date,t.state,t.snapshot_id,s.validation_state "
        "FROM tasks t LEFT JOIN snapshots s ON s.id=t.snapshot_id "
        "WHERE t.kind='official_flow' AND t.source=? AND t.dataset=? "
        "AND t.expected_date BETWEEN ? AND ? "
        "AND t.edition=(SELECT MAX(u.edition) FROM tasks u WHERE u.logical_key=t.logical_key) "
        "ORDER BY t.expected_date",
        (market, dataset, start, end),
    ).fetchall()
    bad = [
        str(r["expected_date"])
        for r in rows
        if not (r["state"] == "completed" and r["validation_state"] == "valid")
    ]
    if bad:
        raise IncompleteFlowRangeError(
            f"{market}/{dataset}: {len(bad)} task(s) in range are not complete", bad
        )
    return [str(r["snapshot_id"]) for r in rows]


def _records(
    db: sqlite3.Connection,
    snapshot_ids: list[str],
    kind: str,
    start: str,
    end: str,
    symbols: Sequence[str] | None,
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for i in range(0, len(snapshot_ids), 200):
        chunk = snapshot_ids[i : i + 200]
        sql = (
            "SELECT payload FROM records WHERE kind=? AND record_date BETWEEN ? AND ? "
            f"AND snapshot_id IN ({','.join('?' for _ in chunk)})"
        )
        args: list[object] = [kind, start, end, *chunk]
        if symbols is not None:
            sql += f" AND symbol IN ({','.join('?' for _ in symbols)})"
            args += list(symbols)
        out.extend(json.loads(r["payload"]) for r in db.execute(sql, args))
    out.sort(key=lambda r: (str(r["date"]), str(r["symbol"])))
    return out


def read_flows(
    root: str | Path,
    dataset: str,
    market: str,
    start: str,
    end: str,
    *,
    upper_bound: str,
    symbols: Sequence[str] | None = None,
) -> list[dict[str, object]]:
    """Per-stock rows (no summary rows, no invented rows) of the latest completed editions."""
    if dataset not in _DATASETS:
        raise ValueError("dataset must be 'institutional' or 'margin'")
    if market not in _DATASETS[dataset]:
        raise ValueError("market must be 'twse' or 'tpex'")
    first, last = _check_args(start, end, upper_bound)
    if symbols is not None:
        if isinstance(symbols, str):
            raise ValueError("symbols must be a sequence of strings")
        symbols = list(symbols)
    db = _connect(root)
    try:
        ids = _snapshots(db, market, _DATASETS[dataset][market], first, last)
        if symbols is not None and not symbols:
            return []
        return _records(db, ids, _KINDS[dataset], first, last, symbols)
    finally:
        db.close()


def read_flow_warnings(
    root: str | Path, start: str, end: str, *, upper_bound: str
) -> list[dict[str, object]]:
    """Margin summary-vs-stock-sum warnings (both markets); data is never altered."""
    first, last = _check_args(start, end, upper_bound)
    db = _connect(root)
    try:
        out: list[dict[str, object]] = []
        for market, dataset in _DATASETS["margin"].items():
            ids = _snapshots(db, market, dataset, first, last)
            out.extend(_records(db, ids, "flow_quality_warning", first, last, None))
        out.sort(key=lambda r: (str(r["date"]), str(r["market"]), str(r["record_key"])))
        return out
    finally:
        db.close()
