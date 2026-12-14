"""Request planning for the derivatives downloader (pure functions, no I/O)."""

from __future__ import annotations

import calendar
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlencode

from ._common import check_iso
from .endpoints import ENDPOINTS, HttpRequest, build_request

DATASETS = ("D1", "D2", "D3", "D4", "D5", "D6", "D7", "D8")
DATA_START = "2018-01-01"
ODDLOT_START = "2020-10-26"
TAIPEI = timedelta(hours=8)  # Asia/Taipei has no daylight saving time

# dataset -> target table
TABLE_OF = {
    "D1": "fut_daily",
    "D2": "large_trader",
    "D3": "contract_adjust",
    "D4": "warrant_daily",
    "D5": "warrant_daily",
    "D6": "warrant_terms",
    "D7": "oddlot_daily",
    "D8": "oddlot_daily",
}
ALL_QUOTES = {"type": "ALL", "response": "json"}
WARRANT_QUOTES = {"id": "EW", "response": "json"}
JSON = {"response": "json"}
MARKET_OF_R = {"1": "twse", "2": "tpex"}


@dataclass(frozen=True, eq=False)
class Unit:
    """One request: allowlisted endpoint, its parameters and parse information."""

    dataset: str
    endpoint: str
    query: Mapping[str, str]
    meta: Mapping[str, str | int | bool]

    @property
    def unit_id(self) -> str:
        return f"{self.endpoint}?{urlencode(sorted(self.query.items()), safe='/')}"

    @property
    def host(self) -> str:
        return ENDPOINTS[self.endpoint].host

    @property
    def source(self) -> str:
        return ENDPOINTS[self.endpoint].source

    def request(self) -> HttpRequest:
        return build_request(self.endpoint, self.query)

    def params(self, **extra: object) -> dict[str, object]:
        """The JSON document stored with the unit in the audit database."""
        return {
            "unit": self.unit_id,
            "endpoint": self.endpoint,
            "query": dict(self.query),
            "meta": dict(self.meta),
            **extra,
        }

    @classmethod
    def from_params(cls, dataset: str, params: Mapping[str, object]) -> Unit:
        endpoint, query, meta = params["endpoint"], params["query"], params["meta"]
        if not (isinstance(endpoint, str) and isinstance(query, dict) and isinstance(meta, dict)):
            raise ValueError("malformed unit parameters")
        return cls(dataset, endpoint, dict(query), dict(meta))


def params_json(params: Mapping[str, object]) -> str:
    return json.dumps(params, sort_keys=True, ensure_ascii=False)


def taipei_today(now: datetime) -> date:
    """Calendar date in Asia/Taipei of an aware timestamp."""
    return (now.astimezone(UTC) + TAIPEI).date()


def parse_datasets(value: str | Iterable[str] | None) -> tuple[str, ...]:
    if value is None:
        return DATASETS
    items = value.split(",") if isinstance(value, str) else list(value)
    chosen = tuple(dict.fromkeys(i.strip().upper() for i in items if i.strip()))
    if not chosen or any(d not in DATASETS for d in chosen):
        raise ValueError(f"datasets must be a nonempty subset of {','.join(DATASETS)}")
    return tuple(d for d in DATASETS if d in chosen)


def check_window(start: str, end: str, today: date) -> None:
    check_iso(start, "start")
    check_iso(end, "end")
    if start < DATA_START:
        raise ValueError(f"start must not be before {DATA_START}")
    if start > end:
        raise ValueError("start must not be after end")
    if end >= today.isoformat():
        raise ValueError("end must be earlier than today (Asia/Taipei)")


def _slash(day: str) -> str:
    return day.replace("-", "/")


def _compact(day: str) -> str:
    return day.replace("-", "")


def _month_end(year: int, month: int) -> str:
    return date(year, month, calendar.monthrange(year, month)[1]).isoformat()


def _months(start: str, end: str) -> list[tuple[int, int]]:
    y, m = int(start[:4]), int(start[5:7])
    out: list[tuple[int, int]] = []
    while (y, m) <= (int(end[:4]), int(end[5:7])):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _roc_month(year: int, month: int) -> str:
    return f"{year - 1911:03d}{month:02d}"


def _day_units(
    dataset: str,
    endpoint: str,
    days: Iterable[str],
    fmt: Callable[[str], str],
    fixed: Mapping[str, str],
) -> list[Unit]:
    return [
        Unit(dataset, endpoint, {"date": fmt(d), **fixed}, {"date": d, "through": d}) for d in days
    ]


def plan(
    start: str,
    end: str,
    datasets: Iterable[str],
    sessions: Mapping[str, Sequence[str]],
    today: date,
) -> list[Unit]:
    """Requests needed to cover ``[start, end]`` for the chosen datasets.

    ``sessions`` holds the trading days of ``twse`` and ``tpex``; ``today`` is the current
    date in Asia/Taipei. ``end`` must be earlier than ``today``.
    """
    check_window(start, end, today)
    chosen = parse_datasets(list(datasets))
    days = {
        m: sorted(d for d in sessions.get(m, ()) if start <= d <= end) for m in ("twse", "tpex")
    }
    units: list[Unit] = []
    if "D1" in chosen:
        units += _plan_fut(start, end, days["twse"], today)
    if "D2" in chosen:
        units += _plan_large_trader(start, end)
    if "D3" in chosen:
        units += [
            Unit(
                "D3",
                "taifex_adjust",
                {"query_year": str(y)},
                {"year": y, "through": f"{y}-12-31"},
            )
            for y in sorted({int(end[:4]), int(end[:4]) - 1})
        ]
    if "D4" in chosen:
        units += _day_units("D4", "twse_quotes", days["twse"], _compact, ALL_QUOTES)
    if "D5" in chosen:
        units += _day_units("D5", "tpex_quotes", days["tpex"], _slash, WARRANT_QUOTES)
    if "D6" in chosen:
        units += _plan_terms(start, end)
    if "D7" in chosen:
        units += _day_units(
            "D7", "twse_oddlot", [d for d in days["twse"] if d >= ODDLOT_START], _compact, JSON
        )
    if "D8" in chosen:
        units += _day_units(
            "D8", "tpex_oddlot", [d for d in days["tpex"] if d >= ODDLOT_START], _slash, JSON
        )
    return units


def _plan_fut(start: str, end: str, twse_days: Sequence[str], today: date) -> list[Unit]:
    years = [
        y
        for y in range(int(start[:4]), int(end[:4]) + 1)
        if f"{y}-01-01" >= start and f"{y}-12-31" <= end and y < today.year
    ]
    units = [
        Unit(
            "D1",
            "taifex_fut_year",
            {"down_type": "2", "his_year": str(y)},
            {"year": y, "through": f"{y}-12-31"},
        )
        for y in years
    ]
    months = sorted({(int(d[:4]), int(d[5:7])) for d in twse_days if int(d[:4]) not in years})
    for y, m in months:
        first, last = max(start, f"{y}-{m:02d}-01"), min(end, _month_end(y, m))
        units.append(
            Unit(
                "D1",
                "taifex_fut_range",
                {
                    "down_type": "1",
                    "commodity_id": "all",
                    "commodity_id2": "",
                    "queryStartDate": _slash(first),
                    "queryEndDate": _slash(last),
                },
                {"start": first, "end": last, "through": last},
            )
        )
    return units


def _plan_large_trader(start: str, end: str) -> list[Unit]:
    units: list[Unit] = []
    quarters = sorted({(y, (m - 1) // 3) for y, m in _months(start, end)})
    for y, q in quarters:
        first = max(start, f"{y}-{3 * q + 1:02d}-01")
        last = min(end, _month_end(y, 3 * q + 3))
        units.append(
            Unit(
                "D2",
                "taifex_large_trader",
                {"queryStartDate": _slash(first), "queryEndDate": _slash(last)},
                {"start": first, "end": last, "through": last},
            )
        )
    return units


def _plan_terms(start: str, end: str) -> list[Unit]:
    first = max(start, "2018-01-01")
    head = {"encodeURIComponent": "1", "step": "1", "firstin": "ture", "off": "1"}
    units: list[Unit] = []
    for r, market in MARKET_OF_R.items():
        for y, m in _months(first, end):
            roc = _roc_month(y, m)
            units.append(
                Unit(
                    "D6",
                    "mops_expired",
                    {**head, "r": r, "rc": "0", "start_date": roc, "end_date": roc},
                    {"market": market, "rc": 0, "month": f"{y}-{m:02d}", "through": f"{y}-{m:02d}"},
                )
            )
        units.append(
            Unit("D6", "mops_listed", {**head, "r": r, "rc": "1"}, {"market": market, "rc": 1})
        )
    return units


def is_refresh(unit: Unit, end: str) -> bool:
    """Whether a planned unit covers a source that keeps growing and is requested on every
    backfill: listed warrant terms, the two newest expiry months of ``end`` and the adjustment
    notice years planned for ``end``."""
    if unit.endpoint in ("taifex_adjust", "mops_listed"):
        return True
    if unit.endpoint == "mops_expired":
        year, month = int(end[:4]), int(end[5:7])
        previous = f"{year - 1}-12" if month == 1 else f"{year}-{month - 1:02d}"
        return str(unit.meta["month"]) in (end[:7], previous)
    return False


def page_unit(parent: Unit, page: int, total: int) -> Unit:
    """Follow-up page ``page`` (>= 2) of a MOPS listing.

    ``parent`` is the first page of the listing or any follow-up page of the same listing.
    """
    q = parent.query
    query = {
        "encodeURIComponent": "1",
        "step": "1",
        "firstin": "1",
        "off": "1",
        "isShowForm": "1",
        "r": q["r"],
        "rc": q["rc"],
    }
    if "start_date" in q:
        query["start_date"], query["end_date"] = q["start_date"], q["end_date"]
    query["pageno"] = str(page)
    query["pagesize"] = ""
    first = str(parent.meta["parent"]) if parent.endpoint == "mops_page" else parent.unit_id
    meta = {**parent.meta, "parent": first, "page": page, "total": total}
    return Unit("D6", "mops_page", query, meta)
