"""Audit database helpers: request units, source blocks and the read-only status report."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .plan import DATASETS, Unit, params_json
from .store import AUDIT_NAME, check_write_root

STATES = ("pending", "done", "empty", "failed", "blocked")
FINISHED = ("done", "empty")
MAX_LISTED_FAILURES = 500


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


@dataclass(frozen=True)
class UnitRow:
    request_id: int
    dataset: str
    status: str
    params: dict[str, object]

    @property
    def unit(self) -> Unit:
        return Unit.from_params(self.dataset, self.params)

    @property
    def unit_id(self) -> str:
        return str(self.params["unit"])


def _row(r: sqlite3.Row) -> UnitRow:
    return UnitRow(
        int(r["request_id"]), str(r["dataset"]), str(r["status"]), json.loads(r["params"])
    )


def load_units(db: sqlite3.Connection) -> dict[str, UnitRow]:
    """All units by unit id."""
    rows = (_row(r) for r in db.execute("SELECT * FROM requests ORDER BY request_id"))
    return {row.unit_id: row for row in rows}


def raw_path(db: sqlite3.Connection, request_id: int) -> str | None:
    """Root-relative path of the raw file stored for a unit (None when there is none)."""
    row = db.execute("SELECT raw_path FROM requests WHERE request_id=?", (request_id,)).fetchone()
    return None if row is None or row["raw_path"] is None else str(row["raw_path"])


def add_units(
    db: sqlite3.Connection, run_id: int, units: Iterable[Unit], moment: datetime
) -> list[UnitRow]:
    """Insert missing units as pending; return the rows of all given units (new or existing)."""
    with db:
        return _add_units(db, run_id, units, moment)


def _add_units(
    db: sqlite3.Connection, run_id: int, units: Iterable[Unit], moment: datetime
) -> list[UnitRow]:
    out: list[UnitRow] = []
    existing = {r.unit_id: r for r in map(_row, db.execute("SELECT * FROM requests"))}
    for unit in units:
        found = existing.get(unit.unit_id)
        if found is not None:
            out.append(found)
            continue
        params = unit.params()
        cur = db.execute(
            "INSERT INTO requests (run_id, source, dataset, params, started_at, status) "
            "VALUES (?,?,?,?,?, 'pending')",
            (run_id, unit.host, unit.dataset, params_json(params), iso(moment)),
        )
        row = UnitRow(int(cur.lastrowid or 0), unit.dataset, "pending", params)
        existing[unit.unit_id] = row
        out.append(row)
    return out


def requeue(db: sqlite3.Connection, request_ids: Iterable[int]) -> None:
    """Return finished units to ``pending`` (their rows and raw bodies are kept)."""
    with db:
        db.executemany(
            "UPDATE requests SET status='pending', finished_at=NULL, error=NULL "
            "WHERE request_id=? AND status IN ('done','empty')",
            [(rid,) for rid in request_ids],
        )


def start_run(db: sqlite3.Connection, command: str, moment: datetime) -> int:
    with db:
        cur = db.execute(
            "INSERT INTO runs (started_at, command, status) VALUES (?,?, 'running')",
            (iso(moment), command),
        )
    return int(cur.lastrowid or 0)


def finish_run(
    db: sqlite3.Connection, run_id: int, status: str, moment: datetime, error: str | None
) -> None:
    with db:
        db.execute(
            "UPDATE runs SET finished_at=?, status=?, error=? WHERE run_id=?",
            (iso(moment), status, error, run_id),
        )


def mark_attempt(db: sqlite3.Connection, rid: int, run_id: int, moment: datetime) -> None:
    with db:
        db.execute(
            "UPDATE requests SET run_id=?, started_at=?, finished_at=NULL WHERE request_id=?",
            (run_id, iso(moment), rid),
        )


def record_response(
    db: sqlite3.Connection,
    rid: int,
    *,
    http_status: int | None,
    sha256: str | None,
    path: str | None,
    first_success_at: str | None,
    error: str | None,
) -> None:
    with db:
        db.execute(
            "UPDATE requests SET http_status=?, raw_sha256=?, raw_path=?, error=?, "
            "first_success_at=COALESCE(first_success_at, ?) WHERE request_id=?",
            (http_status, sha256, path, error, first_success_at, rid),
        )


def set_error(db: sqlite3.Connection, rid: int, error: str) -> None:
    with db:
        db.execute("UPDATE requests SET error=? WHERE request_id=?", (error, rid))


def set_status(
    db: sqlite3.Connection,
    rid: int,
    status: str,
    moment: datetime | None,
    error: str | None,
    params: Mapping[str, object] | None = None,
) -> None:
    """Set the unit state (a finished state also sets ``finished_at``)."""
    with db:
        _set_status(db, rid, status, moment, error, params)


def _set_status(
    db: sqlite3.Connection,
    rid: int,
    status: str,
    moment: datetime | None,
    error: str | None,
    params: Mapping[str, object] | None,
) -> None:
    db.execute(
        "UPDATE requests SET status=?, finished_at=?, error=? WHERE request_id=?",
        (status, iso(moment) if moment else None, error, rid),
    )
    if params is not None:
        db.execute("UPDATE requests SET params=? WHERE request_id=?", (params_json(params), rid))


def complete_unit(
    db: sqlite3.Connection,
    rid: int,
    run_id: int,
    status: str,
    moment: datetime,
    new_units: Iterable[Unit] = (),
    params: Mapping[str, object] | None = None,
) -> list[UnitRow]:
    """Mark a unit done/empty and register follow-up units in the same transaction.

    A follow-up unit that exists already and is not finished in this run is queued again with the
    parameters of the new listing (so a listing that grew gets its pager total updated).
    """
    units = list(new_units)
    with db:
        _set_status(db, rid, status, moment, None, params)
        rows = _add_units(db, run_id, units, moment)
        fresh = {u.unit_id: u.params() for u in units}
        out: list[UnitRow] = []
        for r in rows:
            seen = db.execute(
                "SELECT run_id FROM requests WHERE request_id=?", (r.request_id,)
            ).fetchone()[0]
            if seen == run_id and r.status in FINISHED:
                out.append(r)  # finished in this run already
                continue
            new_params = fresh[r.unit_id]
            if r.status in FINISHED:
                db.execute(
                    "UPDATE requests SET status='pending', finished_at=NULL, error=NULL "
                    "WHERE request_id=?",
                    (r.request_id,),
                )
            if r.status in FINISHED or r.params != new_params:
                db.execute(
                    "UPDATE requests SET params=? WHERE request_id=?",
                    (params_json(new_params), r.request_id),
                )
            status_now = "pending" if r.status in FINISHED else r.status
            out.append(UnitRow(r.request_id, r.dataset, status_now, new_params))
        return out


def record_block(
    db: sqlite3.Connection, host: str, moment: datetime, until: datetime, reason: str, count: int
) -> None:
    with db:
        db.execute(
            "INSERT OR REPLACE INTO source_blocks (source, blocked_at, blocked_until, reason, "
            "consecutive) VALUES (?,?,?,?,?)",
            (host, iso(moment), iso(until), reason, count),
        )


def latest_block(db: sqlite3.Connection, host: str) -> tuple[datetime, int] | None:
    """``(blocked_until, consecutive)`` of the newest block of a host."""
    row = db.execute(
        "SELECT blocked_until, consecutive FROM source_blocks WHERE source=? "
        "ORDER BY blocked_at DESC LIMIT 1",
        (host,),
    ).fetchone()
    if row is None or not row["blocked_until"]:
        return None
    return datetime.fromisoformat(row["blocked_until"]), int(row["consecutive"])


def counts(rows: Iterable[tuple[str, str]]) -> dict[str, dict[str, int]]:
    """``{dataset: {state: n}}`` from ``(dataset, state)`` pairs; zero counts are left out."""
    out: dict[str, dict[str, int]] = {}
    for dataset, state in rows:
        bucket = out.setdefault(dataset, {})
        bucket[state] = bucket.get(state, 0) + 1
    return {d: dict(sorted(out[d].items())) for d in DATASETS if d in out}


def status_report(root: str | Path, now: datetime) -> dict[str, object]:
    """Read-only report: per dataset counts and latest done date, failures, active blocks."""
    base = check_write_root(root)
    path = base / AUDIT_NAME
    if not path.is_file():
        raise ValueError(f"{AUDIT_NAME} is missing; initialise the root first")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA query_only=ON")
        rows = [(_row(r), r["error"]) for r in db.execute("SELECT * FROM requests")]
        blocks = db.execute(
            "SELECT source, blocked_at, blocked_until, reason, consecutive FROM source_blocks "
            "ORDER BY blocked_at"
        ).fetchall()
        runs = db.execute("SELECT * FROM runs ORDER BY run_id DESC LIMIT 1").fetchone()
    finally:
        db.close()
    groups: dict[tuple[str, str], list[UnitRow]] = defaultdict(list)
    for row, _ in rows:
        groups[(row.dataset, str(_meta(row).get("parent", row.unit_id)))].append(row)
    latest: dict[str, str] = {}
    for (dataset, _), members in groups.items():
        if all(m.status in FINISHED for m in members) and any(m.status == "done" for m in members):
            through = _meta(members[0]).get("through")
            if isinstance(through, str) and through > latest.get(dataset, ""):
                latest[dataset] = through
    states = counts((row.dataset, row.status) for row, _ in rows)
    failed = [
        {"dataset": row.dataset, "unit": row.unit_id, "error": error}
        for row, error in rows
        if row.status == "failed"
    ]
    newest: dict[str, sqlite3.Row] = {}
    for b in blocks:  # ordered by blocked_at: the last row of a host is its newest block
        newest[str(b["source"])] = b
    active = [
        {
            "host": b["source"],
            "blocked_at": b["blocked_at"],
            "blocked_until": b["blocked_until"],
            "reason": b["reason"],
            "consecutive": b["consecutive"],
        }
        for b in newest.values()
        if b["blocked_until"] and datetime.fromisoformat(b["blocked_until"]) > now
    ]
    return {
        "datasets": {
            d: {"latest_done": latest.get(d), "states": states[d]} for d in DATASETS if d in states
        },
        "failed_total": len(failed),
        "failed": failed[:MAX_LISTED_FAILURES],
        "active_blocks": active,
        "last_run": None
        if runs is None
        else {k: runs[k] for k in ("run_id", "started_at", "finished_at", "command", "status")},
    }


def _meta(row: UnitRow) -> dict[str, object]:
    meta = row.params.get("meta")
    return meta if isinstance(meta, dict) else {}
