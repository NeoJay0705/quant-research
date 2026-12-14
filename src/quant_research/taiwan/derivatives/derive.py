"""Derived tables: security name runs, futures contract mapping and adjusted-contract periods.

``derive`` reads the official quotes store only through ``store.open_quotes_readonly`` and writes
only inside the derivatives root. Every derived table is rebuilt in a single transaction
(delete, then insert), so repeating the command gives the same rows.
"""

from __future__ import annotations

import hashlib
import itertools
import re
import sqlite3
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path

from . import store
from .runner import write_lock
from .schema import DERIVED_TABLES, INDEXES, TABLES

NEAR_DAYS = 365
ADJUST_GAP_DAYS = 5  # more than this many fut_daily trading dates in between starts a new event
ADJUSTED_CODE = re.compile(r"[A-Z]{2}[0-9]")
REGULAR_SESSION = "一般"

Run = tuple[str, str, str, str, str]  # symbol, market, name, first_date, last_date


def compact(text: str) -> str:
    """Text with every whitespace character removed (used to compare names)."""
    return "".join(text.split())


def security_key(security_name: str) -> str:
    """Comparable form of a security name: no whitespace and at most one trailing ``*``."""
    return compact(security_name).removesuffix("*")


def name_key(contract_name: str) -> str:
    """Security name implied by a futures contract name."""
    key = compact(contract_name)
    key = key.removeprefix("小型")
    return key.removesuffix("期貨")


# -- security_names ------------------------------------------------------------------------------
def _quote_rows(quotes: sqlite3.Connection) -> Iterator[tuple[str, str, str, str]]:
    """``(symbol, record_date, market, name)`` of named quote records in symbol/date order."""
    cursor = quotes.execute(
        "SELECT symbol, record_date, json_extract(payload, '$.market'), "
        "json_extract(payload, '$.name') FROM records WHERE kind='quote' "
        "ORDER BY symbol, record_date"
    )
    for symbol, day, market, name in cursor:
        if not isinstance(symbol, str) or not isinstance(day, str):
            continue
        if not isinstance(name, str) or not name.strip():
            continue
        yield symbol, day, market if isinstance(market, str) else "", name.strip()


def name_runs(rows: Iterable[tuple[str, str, str, str]]) -> list[Run]:
    """Contiguous runs of one ``(market, name)`` per symbol.

    ``rows`` must be ordered by symbol and date. A run continues while the pair is present on
    each successive date that the symbol has a named record.
    """
    out: list[Run] = []
    for symbol, group in itertools.groupby(rows, key=lambda r: r[0]):
        per_day: dict[str, set[tuple[str, str]]] = defaultdict(set)
        for _, day, market, name in group:
            per_day[day].add((market, name))
        open_runs: dict[tuple[str, str], list[str]] = {}
        symbol_runs: list[Run] = []
        for day in sorted(per_day):
            keys = per_day[day]
            for key in [k for k in open_runs if k not in keys]:
                first, last = open_runs.pop(key)
                symbol_runs.append((symbol, key[0], key[1], first, last))
            for key in keys:
                if key in open_runs:
                    open_runs[key][1] = day
                else:
                    open_runs[key] = [day, day]
        for key, (first, last) in open_runs.items():
            symbol_runs.append((symbol, key[0], key[1], first, last))
        out += sorted(symbol_runs, key=lambda r: (r[3], r[1], r[2]))
    return out


# -- contract_map --------------------------------------------------------------------------------
class NameIndex:
    """Name runs by compacted name, with date-distance lookup."""

    def __init__(self, runs: Iterable[Run]) -> None:
        self.by_name: dict[str, list[tuple[str, int, int]]] = defaultdict(list)
        for symbol, _, name, first, last in runs:
            self.by_name[security_key(name)].append(
                (
                    symbol,
                    date.fromisoformat(first).toordinal(),
                    date.fromisoformat(last).toordinal(),
                )
            )

    def distances(self, key: str, day: date) -> dict[str, int]:
        """Smallest distance in days from ``day`` to a run of each symbol named ``key``."""
        ordinal = day.toordinal()
        out: dict[str, int] = {}
        for symbol, first, last in self.by_name.get(key, ()):
            gap = 0 if first <= ordinal <= last else min(abs(first - ordinal), abs(ordinal - last))
            if symbol not in out or gap < out[symbol]:
                out[symbol] = gap
        return out


def map_underlying(index: NameIndex, key: str, day: date) -> tuple[str | None, str]:
    """``(symbol or None, match_method)`` of a contract name key on ``day``."""
    if not key:
        return None, "unmapped"
    distances = index.distances(key, day)
    same = sorted(s for s, gap in distances.items() if gap == 0)
    if len(same) == 1:
        return same[0], "same_day"
    if len(same) > 1:
        return None, "ambiguous"
    near = sorted((gap, s) for s, gap in distances.items() if gap <= NEAR_DAYS)
    if not near:
        return None, "unmapped"
    if len(near) > 1 and near[0][0] == near[1][0]:
        return None, "unmapped"
    return near[0][1], "near_365"


def build_contract_map(
    contracts: Iterable[tuple[str, str, str]],
    index: NameIndex,
    fut_codes: Mapping[str, set[str]],
) -> list[dict[str, object]]:
    """Rows for ``(trade_date, contract, contract_name)`` triples."""
    rows: list[dict[str, object]] = []
    cache: dict[tuple[str, str], tuple[str | None, str]] = {}
    for trade_date, contract, contract_name in contracts:
        key = name_key(contract_name)
        found = cache.get((key, trade_date))
        if found is None:
            found = cache[(key, trade_date)] = map_underlying(
                index, key, date.fromisoformat(trade_date)
            )
        today = fut_codes.get(trade_date, set())
        quote: str | None
        if contract + "F" in today:
            quote, flag = contract + "F", "suffix_F"
        elif contract in today:
            quote, flag = contract, "same"
        else:
            quote, flag = None, "none"
        rows.append(
            {
                "trade_date": trade_date,
                "contract": contract,
                "quote_contract": quote,
                "underlying_symbol": found[0],
                "match_method": found[1],
                "contract_name": contract_name,
                "quote_match": flag,
            }
        )
    return rows


PROPAGATED = ("unmapped", "ambiguous")


def propagate_codes(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Fill unmapped rows from the other rows of the same contract code (in place).

    A code is assigned per underlying, so when every row of a code that matched by name
    (``same_day`` or ``near_365``) names one symbol, the unmapped rows of that code get it with
    method ``code_propagated``. A code with two or more symbols stays as it is and is returned
    as a conflict ``{code, symbols, names, first_date, last_date}``.
    """
    by_code: dict[str, list[dict[str, object]]] = defaultdict(list)
    for row in rows:
        by_code[str(row["contract"])].append(row)
    conflicts: list[dict[str, object]] = []
    for code in sorted(by_code):
        group = by_code[code]
        symbols = sorted(
            {
                str(r["underlying_symbol"])
                for r in group
                if r["match_method"] in ("same_day", "near_365")
            }
        )
        if len(symbols) == 1:
            for r in group:
                if r["match_method"] in PROPAGATED:
                    r["underlying_symbol"], r["match_method"] = symbols[0], "code_propagated"
        elif len(symbols) > 1:
            days = [str(r["trade_date"]) for r in group]
            conflicts.append(
                {
                    "code": code,
                    "symbols": symbols,
                    "names": sorted({str(r["contract_name"]) for r in group}),
                    "first_date": min(days),
                    "last_date": max(days),
                }
            )
    return conflicts


# -- adjust_events -------------------------------------------------------------------------------
def split_runs(positions: Sequence[int], max_gap: int = ADJUST_GAP_DAYS) -> list[tuple[int, int]]:
    """Runs ``(first, last)`` of ascending trading-date positions; more than ``max_gap`` dates
    in between starts a new run."""
    runs: list[tuple[int, int]] = []
    for pos in positions:
        if runs and pos - runs[-1][1] - 1 <= max_gap:
            runs[-1] = (runs[-1][0], pos)
        else:
            runs.append((pos, pos))
    return runs


def build_adjust_events(db: sqlite3.Connection) -> list[dict[str, object]]:
    all_days = [r[0] for r in db.execute("SELECT DISTINCT trade_date FROM fut_daily ORDER BY 1")]
    position = {d: i for i, d in enumerate(all_days)}
    candidates = [
        r[0]
        for r in db.execute(
            "SELECT DISTINCT contract FROM fut_daily WHERE contract GLOB '[A-Z][A-Z][0-9]' "
            "ORDER BY 1"
        )
        if ADJUSTED_CODE.fullmatch(r[0])
    ]
    events: list[dict[str, object]] = []
    for code in candidates:
        prefix = code[:2]
        if (
            db.execute(
                "SELECT 1 FROM fut_daily WHERE contract=? LIMIT 1", (prefix + "F",)
            ).fetchone()
            is None
        ):
            continue
        days = [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT trade_date FROM fut_daily WHERE contract=? AND session=? "
                "ORDER BY 1",
                (code, REGULAR_SESSION),
            )
        ]
        for first, last in split_runs([position[d] for d in days]):
            events.append(
                {
                    "prefix": prefix,
                    "adjusted_code": code,
                    "effective_date": all_days[first],
                    "last_date": all_days[last],
                }
            )
    return events


# -- storage -------------------------------------------------------------------------------------
def _snapshot(table: str) -> str:
    return hashlib.sha256(f"derived:{table}:v1".encode()).hexdigest()


def _ensure_tables(db: sqlite3.Connection) -> None:
    """Create the derived tables (recreating one whose columns differ from the schema)."""
    with db:
        for name in DERIVED_TABLES:
            spec = TABLES[name]
            columns = [r[1] for r in db.execute(f"PRAGMA table_info({name})")]
            if columns and columns != list(spec.all_columns):
                db.execute(f"DROP TABLE {name}")
            db.execute(spec.create_sql())
        for statement in INDEXES:
            db.execute(statement)


def replace_rows(
    db: sqlite3.Connection, table: str, rows: Sequence[Mapping[str, object]], fetched_at: str
) -> int:
    """Delete all rows of ``table`` and insert ``rows`` in one transaction."""
    spec = TABLES[table]
    cols = spec.all_columns
    meta = {"source_snapshot": _snapshot(table), "fetched_at": fetched_at}
    sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})"
    with db:
        db.execute(f"DELETE FROM {table}")
        db.executemany(sql, ({**r, **meta} for r in rows))
    return len(rows)


def derive(deriv_root: str | Path, quotes_root: str | Path) -> dict[str, object]:
    """Rebuild ``security_names``, ``contract_map`` and ``adjust_events``; return a summary."""
    started = time.monotonic()
    base = store.check_write_root(deriv_root)
    quotes = store.open_quotes_readonly(quotes_root)
    try:
        with write_lock(base):
            db = store.open_root_for_write(base)
            try:
                db.execute("PRAGMA busy_timeout=30000")
                return _derive(db, quotes, started)
            finally:
                db.close()
    finally:
        quotes.close()


def _derive(
    db: sqlite3.Connection, quotes: sqlite3.Connection, started: float
) -> dict[str, object]:
    stamp = datetime.now(UTC).isoformat()
    _ensure_tables(db)
    scan = time.monotonic()
    runs = name_runs(_quote_rows(quotes))
    scan_seconds = round(time.monotonic() - scan, 3)
    counts: dict[str, int] = {}
    counts["security_names"] = replace_rows(
        db,
        "security_names",
        [
            {"symbol": s, "market": m, "name": n, "first_date": a, "last_date": b}
            for s, m, n, a, b in runs
        ],
        stamp,
    )
    fut_codes: dict[str, set[str]] = defaultdict(set)
    for day, contract in db.execute("SELECT DISTINCT trade_date, contract FROM fut_daily"):
        fut_codes[day].add(contract)
    contracts = [
        (r[0], r[1], r[2])
        for r in db.execute(
            "SELECT trade_date, contract, MIN(contract_name) FROM large_trader "
            "GROUP BY trade_date, contract ORDER BY trade_date, contract"
        )
    ]
    mapped = build_contract_map(contracts, NameIndex(runs), fut_codes)
    conflicts = propagate_codes(mapped)
    counts["contract_map"] = replace_rows(db, "contract_map", mapped, stamp)
    events = build_adjust_events(db)
    counts["adjust_events"] = replace_rows(db, "adjust_events", events, stamp)
    methods = Counter(str(r["match_method"]) for r in mapped)
    quote_flags = Counter(str(r["quote_match"]) for r in mapped)
    per_year = Counter(str(e["effective_date"])[:4] for e in events)
    return {
        "rows": counts,
        "contract_map_by_method": dict(sorted(methods.items())),
        "contract_map_conflicts": conflicts,
        "contract_map_by_quote_match": dict(sorted(quote_flags.items())),
        "adjust_events_by_year": dict(sorted(per_year.items())),
        "quotes_scan_seconds": scan_seconds,
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }
