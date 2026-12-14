"""Read-only coverage report of a derivatives root: daily row counts, missing days, null rates and
mapping coverage. Aggregation is done in SQL over the stored tables.

With ``counts_only_from`` the report holds only row counts and missing days for days on or after
that date; null rates and coverage figures are computed from earlier days only.
"""

from __future__ import annotations

import json
import re
import sqlite3
import statistics
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ._common import check_iso
from .schema import TABLES
from .store import AUDIT_NAME, DB_NAME, MARKER

Calendar = Callable[[str, str, str], Sequence[str]]  # (market, start, end) -> trading days
ODDLOT_START = "2020-10-26"
FAR = "9999-12-31"
MAX_LISTED_UNMAPPED = 200
_LOWER_TAIL = re.compile(r"[a-z]+$")


@dataclass(frozen=True)
class Spec:
    name: str
    table: str
    market: str | None  # value of the market column, None for tables without one
    dataset: str
    calendar: str  # market whose trading days are expected
    first_day: str | None = None


SPECS = (
    Spec("fut_daily", "fut_daily", None, "D1", "twse"),
    Spec("large_trader", "large_trader", None, "D2", "twse"),
    Spec("warrant_daily.twse", "warrant_daily", "twse", "D4", "twse"),
    Spec("warrant_daily.tpex", "warrant_daily", "tpex", "D5", "tpex"),
    Spec("oddlot_daily.twse", "oddlot_daily", "twse", "D7", "twse", ODDLOT_START),
    Spec("oddlot_daily.tpex", "oddlot_daily", "tpex", "D8", "tpex", ODDLOT_START),
)


def _uri(path: Path) -> str:
    return path.resolve().as_uri() + "?mode=ro"


def open_report_db(root: str | Path) -> sqlite3.Connection:
    """An in-memory connection with the (read-only) store attached as ``d``."""
    base = Path(root).expanduser()
    if not (base / MARKER).is_file():
        raise ValueError(f"not a derivatives root: {MARKER} is missing")
    if not (base / DB_NAME).is_file():
        raise ValueError(f"{DB_NAME} does not exist")
    db = sqlite3.connect(":memory:", uri=True)
    db.execute("ATTACH DATABASE ? AS d", (_uri(base / DB_NAME),))
    return db


def _audit_units(root: Path) -> dict[str, list[tuple[str, str, str]]]:
    """``{dataset: [(first_day, last_day, status)]}`` of the units covering stored days."""
    path = root / AUDIT_NAME
    out: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    if not path.is_file():
        return out
    db = sqlite3.connect(_uri(path), uri=True, timeout=10)
    try:
        rows = db.execute("SELECT dataset, status, params FROM requests").fetchall()
    finally:
        db.close()
    for dataset, status, params in rows:
        meta = json.loads(params).get("meta", {})
        if "date" in meta:
            span = (str(meta["date"]), str(meta["date"]))
        elif "start" in meta and "end" in meta:
            span = (str(meta["start"]), str(meta["end"]))
        elif "year" in meta:
            span = (f"{int(meta['year']):04d}-01-01", f"{int(meta['year']):04d}-12-31")
        else:
            continue
        out[str(dataset)].append((span[0], span[1], str(status)))
    return out


def classify_missing(day: str, units: Sequence[tuple[str, str, str]]) -> str:
    """Why ``day`` has no rows: ``audit_empty`` (a covering unit finished empty),
    ``finished_without_rows`` (a covering unit finished with data, none for this day) or
    ``not_downloaded`` (no covering unit, or none finished)."""
    states = {s for a, b, s in units if a <= day <= b}
    if "empty" in states:
        return "audit_empty"
    if "done" in states:
        return "finished_without_rows"
    return "not_downloaded"


def _daily_counts(db: sqlite3.Connection, spec: Spec) -> dict[str, int]:
    table = f"d.{spec.table}"
    if spec.market is None:
        cursor = db.execute(f"SELECT trade_date, COUNT(*) FROM {table} GROUP BY trade_date")
        return {str(day): int(n) for day, n in cursor}
    cursor = db.execute(
        f"SELECT trade_date, COUNT(*) FROM {table} WHERE market=? GROUP BY trade_date",
        (spec.market,),
    )
    return {str(day): int(n) for day, n in cursor}


def _dataset_counts(
    spec: Spec,
    counts: Mapping[str, int],
    calendar: Calendar,
    units: Sequence[tuple[str, str, str]],
) -> dict[str, object]:
    days = sorted(d for d in counts if spec.first_day is None or d >= spec.first_day)
    if not days:
        return {"rows": 0, "note": "no rows stored"}
    expected = list(calendar(spec.calendar, days[0], days[-1]))
    expected_set = set(expected)
    per_year: dict[str, list[int]] = defaultdict(list)
    missing: dict[str, list[str]] = {
        "audit_empty": [],
        "finished_without_rows": [],
        "not_downloaded": [],
    }
    years: dict[str, dict[str, object]] = {}
    missing_by_year: dict[str, int] = defaultdict(int)
    days_by_year: dict[str, int] = defaultdict(int)
    for day in expected:
        year = day[:4]
        days_by_year[year] += 1
        n = counts.get(day, 0)
        if n > 0:
            per_year[year].append(n)
        else:
            missing_by_year[year] += 1
            missing[classify_missing(day, units)].append(day)
    extra: dict[str, int] = defaultdict(int)
    for day in days:
        if day not in expected_set:
            extra[day[:4]] += 1
    for year in sorted(set(days_by_year) | set(extra)):
        rows = per_year.get(year, [])
        years[year] = {
            "days": days_by_year.get(year, 0),
            "rows_min": min(rows) if rows else None,
            "rows_median": statistics.median(rows) if rows else None,
            "rows_max": max(rows) if rows else None,
            "rows_total": sum(rows),
            "missing": missing_by_year.get(year, 0),
            "extra_days": extra.get(year, 0),
        }
    return {
        "first_day": days[0],
        "last_day": days[-1],
        "rows": sum(counts[d] for d in days),
        "years": years,
        "missing_days": missing,
    }


def _null_rates(db: sqlite3.Connection, spec: Spec, cutoff: str) -> dict[str, dict[str, object]]:
    table = TABLES[spec.table]
    columns = [c for c in table.data_columns if c not in table.key]
    parts = ", ".join(f"SUM({c} IS NULL)" for c in columns)
    where = "trade_date < ?"
    args: list[object] = [cutoff]
    if spec.market is not None:
        where += " AND market=?"
        args.append(spec.market)
    sql = (
        f"SELECT substr(trade_date, 1, 4), COUNT(*), {parts} FROM d.{spec.table} "
        f"WHERE {where} GROUP BY 1 ORDER BY 1"
    )
    out: dict[str, dict[str, object]] = {}
    for year, n, *nulls in db.execute(sql, args):
        out[str(year)] = {
            "rows": int(n),
            "null_rate": {
                c: round(int(k or 0) / int(n), 6) for c, k in zip(columns, nulls, strict=True)
            },
        }
    return out


@dataclass
class _Year:
    pairs: int = 0
    mapped: int = 0
    volume: int = 0
    mapped_volume: int = 0

    def __post_init__(self) -> None:
        self.by_method: dict[str, int] = {}
        self.unmapped: dict[str, dict[str, object]] = {}


def _contract_map_coverage(db: sqlite3.Connection, cutoff: str) -> dict[str, object]:
    sql = (
        "SELECT cm.trade_date, cm.contract, cm.contract_name, cm.underlying_symbol, "
        "cm.match_method, COALESCE((SELECT SUM(f.volume) FROM d.fut_daily f "
        "WHERE f.trade_date=cm.trade_date AND f.contract=cm.quote_contract "
        "AND f.session='一般' AND f.expiry NOT LIKE '%/%'), 0) "
        "FROM d.contract_map cm WHERE cm.trade_date < ?"
    )
    years: dict[str, _Year] = defaultdict(_Year)
    for day, contract, name, symbol, method, volume in db.execute(sql, (cutoff,)):
        y = years[str(day)[:4]]
        vol = int(volume)
        y.pairs += 1
        y.volume += vol
        y.by_method[str(method)] = y.by_method.get(str(method), 0) + 1
        if symbol is not None:
            y.mapped += 1
            y.mapped_volume += vol
            continue
        item = y.unmapped.setdefault(
            str(contract),
            {"contract": str(contract), "contract_name": str(name), "days": 0, "volume": 0},
        )
        item["days"] = int(item["days"]) + 1  # type: ignore[call-overload]
        item["volume"] = int(item["volume"]) + vol  # type: ignore[call-overload]
    out: dict[str, object] = {}
    for year in sorted(years):
        y = years[year]
        listed = sorted(
            y.unmapped.values(),
            key=lambda i: (-int(i["volume"]), str(i["contract"])),  # type: ignore[call-overload]
        )
        out[year] = {
            "pairs": y.pairs,
            "mapped": y.mapped,
            "mapped_share": round(y.mapped / y.pairs, 6),
            "volume": y.volume,
            "mapped_volume": y.mapped_volume,
            "mapped_volume_share": round(y.mapped_volume / y.volume, 6) if y.volume else None,
            "by_method": dict(sorted(y.by_method.items())),
            "unmapped_contracts": len(listed),
            "unmapped": listed[:MAX_LISTED_UNMAPPED],
        }
    return out


def _warrant_terms_coverage(db: sqlite3.Connection, cutoff: str) -> dict[str, dict[str, object]]:
    """Match each daily warrant row to the terms row that is the earliest to end on or after it.

    Candidates share the market and the code without its lowercase tail and end (last trade
    date, else expiry) on or after the day; the earliest end wins, ties go to the larger code.
    The list date is required to be on or before the day only when it is valid (not after the
    end): the official data carries a placeholder list date on many rows.
    """
    db.execute("CREATE TEMP TABLE t (market TEXT, bc TEXT, code TEXT, list_date TEXT, lt TEXT)")
    terms = db.execute(
        "SELECT market, code, list_date, COALESCE(last_trade_date, expiry) FROM d.warrant_terms"
    ).fetchall()
    db.executemany(
        "INSERT INTO t VALUES (?,?,?,?,?)",
        ((m, _LOWER_TAIL.sub("", c), c, listed, last) for m, c, listed, last in terms),
    )
    db.execute("CREATE INDEX t_idx ON t(market, bc, lt, code)")
    invalid: dict[tuple[str, str], int] = {}
    for market, listed, last in db.execute(
        "SELECT market, list_date, lt FROM t WHERE lt < ?", (cutoff,)
    ):
        if listed is None or listed > last:
            key = (str(last)[:4], str(market))
            invalid[key] = invalid.get(key, 0) + 1
    sql = (
        "SELECT y, market, COUNT(*), SUM(m), SUM(a), SUM(CASE WHEN m=1 THEN a ELSE 0 END), "
        "COUNT(DISTINCT CASE WHEN m=0 THEN code END) FROM ("
        "SELECT substr(w.trade_date, 1, 4) AS y, w.market AS market, w.code AS code, "
        "COALESCE(w.amount, 0) AS a, COALESCE((SELECT CASE WHEN t.list_date IS NULL "
        "OR t.list_date>t.lt OR t.list_date<=w.trade_date THEN 1 ELSE 0 END FROM t "
        "WHERE t.market=w.market AND t.bc=w.code AND t.lt>=w.trade_date "
        "ORDER BY t.lt, t.code DESC LIMIT 1), 0) AS m "
        "FROM d.warrant_daily w WHERE w.trade_date < ?) GROUP BY y, market ORDER BY y, market"
    )
    out: dict[str, dict[str, object]] = {}
    for year, market, n, matched, amount, matched_amount, unmatched_codes in db.execute(
        sql, (cutoff,)
    ):
        out.setdefault(str(year), {})[str(market)] = {
            "rows": int(n),
            "matched_rows": int(matched or 0),
            "amount": int(amount or 0),
            "matched_amount": int(matched_amount or 0),
            "matched_amount_share": round(int(matched_amount or 0) / int(amount), 6)
            if amount
            else None,
            "unmatched_codes": int(unmatched_codes),
            "invalid_list_date_rows": invalid.get((str(year), str(market)), 0),
        }
    return out


def build_report(
    root: str | Path, calendar: Calendar, *, counts_only_from: str | None = None
) -> dict[str, object]:
    """Report of the root; ``calendar(market, start, end)`` returns the trading days."""
    cutoff = check_iso(counts_only_from, "counts-only-from") if counts_only_from else None
    limit = cutoff or FAR
    base = Path(root).expanduser()
    db = open_report_db(base)
    try:
        units = _audit_units(base)
        datasets: dict[str, object] = {}
        for spec in SPECS:
            entry = _dataset_counts(spec, _daily_counts(db, spec), calendar, units[spec.dataset])
            if entry.get("rows"):
                rates = _null_rates(db, spec, limit)
                if rates:
                    entry["null_rates"] = rates
            datasets[spec.name] = entry
        report: dict[str, object] = {"datasets": datasets}
        if cutoff is not None:
            report["counts_only_from"] = cutoff
        coverage = _contract_map_coverage(db, limit)
        if coverage:
            report["contract_map_coverage"] = coverage
        terms = _warrant_terms_coverage(db, limit)
        if terms:
            report["warrant_terms_coverage"] = terms
        report["small_tables"] = {
            name: int(db.execute(f"SELECT COUNT(*) FROM d.{name}").fetchone()[0])
            for name in ("warrant_terms", "contract_map", "security_names", "adjust_events")
            if db.execute(
                "SELECT 1 FROM d.sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone()
        }
    finally:
        db.close()
    return report
