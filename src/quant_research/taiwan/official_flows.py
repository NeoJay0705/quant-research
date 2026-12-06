"""Pure parsers for official institutional-flow and margin-balance responses.

Imports only ``sources`` (never ``official``) so ``official.parse`` can delegate here.
Every contract violation raises ``sources.ContractError`` (fail closed).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from . import sources

FLOW_DATASETS = frozenset(
    {
        ("twse", "T86"),
        ("twse", "MI_MARGN"),
        ("tpex", "instiDailyTrade"),
        ("tpex", "marginBalance"),
    }
)
# Known TWSE "no matching data" envelope statuses (same wording the quote parser accepts).
_TWSE_EMPTY_STATS = frozenset(
    {
        "很抱歉，沒有符合條件的資料!",
        "查無資料",
        "查無符合條件資料",
        "查無符合條件的資料",
        "沒有符合條件的資料",
    }
)
_PLACEHOLDERS = frozenset({"", "-", "--"})
_INT = re.compile(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)")
_DECIMAL = re.compile(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_SYMBOL = re.compile(r"[0-9A-Za-z]+", re.ASCII)
_UNIT_LABEL = re.compile(r"[^()]+\(([^()]+)\)")

_INST_GROUPS = (
    "foreign_ex_dealer",
    "foreign_dealer",
    "foreign_total",
    "trust",
    "dealer_prop",
    "dealer_hedge",
)
_INST_FIELDS = (
    *(f"{g}_{s}" for g in _INST_GROUPS for s in ("buy", "sell", "net")),
    "dealer_buy",
    "dealer_sell",
    "dealer_net",
    "total_net",
)
_MARGIN_FIELDS = (
    "margin_buy",
    "margin_sell",
    "margin_cash_repay",
    "margin_prev",
    "margin_balance",
    "margin_limit",
    "short_cover",
    "short_sell",
    "short_stock_repay",
    "short_prev",
    "short_balance",
    "short_limit",
    "offset",
    "margin_finance_held",
    "margin_use_pct",
    "short_finance_held",
    "short_use_pct",
)
_PCT_FIELDS = frozenset({"margin_use_pct", "short_use_pct"})

_BUY, _SELL, _NET = "買進股數", "賣出股數", "買賣超股數"
_T86_HEADER = [
    "證券代號",
    "證券名稱",
    "外陸資買進股數(不含外資自營商)",
    "外陸資賣出股數(不含外資自營商)",
    "外陸資買賣超股數(不含外資自營商)",
    "外資自營商買進股數",
    "外資自營商賣出股數",
    "外資自營商買賣超股數",
    "投信買進股數",
    "投信賣出股數",
    "投信買賣超股數",
    "自營商買賣超股數",
    "自營商買進股數(自行買賣)",
    "自營商賣出股數(自行買賣)",
    "自營商買賣超股數(自行買賣)",
    "自營商買進股數(避險)",
    "自營商賣出股數(避險)",
    "自營商買賣超股數(避險)",
    "三大法人買賣超股數",
]
_TPEX_INSTI_NEW_HEADER = ["代號", "名稱", *([_BUY, _SELL, _NET] * 7), "三大法人買賣超股數合計"]
_TPEX_INSTI_OLD_HEADER = [
    "代號",
    "名稱",
    "外資及陸資買股數",
    "外資及陸資賣股數",
    "外資及陸資淨買股數",
    "投信買進股數",
    "投信賣股數",
    "投信淨買股數",
    "自營淨買股數",
    "自營商(自行買賣)買股數",
    "自營商(自行買賣)賣股數",
    "自營商(自行買賣)淨買股數",
    "自營商(避險)買股數",
    "自營商(避險)賣股數",
    "自營商(避險)淨買股數",
    "三大法人買賣超股數",
]
_MARGN_HEADER = [
    "代號",
    "名稱",
    "買進",
    "賣出",
    "現金償還",
    "前日餘額",
    "今日餘額",
    "次一營業日限額",
    "買進",
    "賣出",
    "現券償還",
    "前日餘額",
    "今日餘額",
    "次一營業日限額",
    "資券互抵",
    "註記",
]
_MARGN_GROUPS = [
    {"title": "股票", "span": 2},
    {"title": "融資", "span": 6},
    {"title": "融券", "span": 6},
    {"title": "", "span": 1},
    {"title": "", "span": 1},
]
_MARGN_SUMMARY_HEADER = ["項目", "買進", "賣出", "現金(券)償還", "前日餘額", "今日餘額"]
_TPEX_MARGIN_HEADER = [
    "代號",
    "名稱",
    "前資餘額(張)",
    "資買",
    "資賣",
    "現償",
    "資餘額",
    "資屬證金",
    "資使用率(%)",
    "資限額",
    "前券餘額(張)",
    "券賣",
    "券買",
    "券償",
    "券餘額",
    "券屬證金",
    "券使用率(%)",
    "券限額",
    "資券相抵(張)",
    "備註",
]

# field -> column index per layout
_T86_COLS = {
    **{f"foreign_ex_dealer_{s}": 2 + i for i, s in enumerate(("buy", "sell", "net"))},
    **{f"foreign_dealer_{s}": 5 + i for i, s in enumerate(("buy", "sell", "net"))},
    **{f"trust_{s}": 8 + i for i, s in enumerate(("buy", "sell", "net"))},
    "dealer_net": 11,
    **{f"dealer_prop_{s}": 12 + i for i, s in enumerate(("buy", "sell", "net"))},
    **{f"dealer_hedge_{s}": 15 + i for i, s in enumerate(("buy", "sell", "net"))},
    "total_net": 18,
}
_TPEX_NEW_COLS = {
    **{
        f"{g}_{s}": 2 + 3 * gi + si
        for gi, g in enumerate(
            (
                "foreign_ex_dealer",
                "foreign_dealer",
                "foreign_total",
                "trust",
                "dealer_prop",
                "dealer_hedge",
                "dealer",
            )
        )
        for si, s in enumerate(("buy", "sell", "net"))
    },
    "total_net": 23,
}
_TPEX_OLD_COLS = {
    **{f"foreign_total_{s}": 2 + i for i, s in enumerate(("buy", "sell", "net"))},
    **{f"trust_{s}": 5 + i for i, s in enumerate(("buy", "sell", "net"))},
    "dealer_net": 8,
    **{f"dealer_prop_{s}": 9 + i for i, s in enumerate(("buy", "sell", "net"))},
    **{f"dealer_hedge_{s}": 12 + i for i, s in enumerate(("buy", "sell", "net"))},
    "total_net": 15,
}
_MARGN_COLS = {f: 2 + i for i, f in enumerate(_MARGIN_FIELDS[:12])} | {"offset": 14, "note": 15}
_TPEX_MARGIN_COLS = {
    "margin_prev": 2,
    "margin_buy": 3,
    "margin_sell": 4,
    "margin_cash_repay": 5,
    "margin_balance": 6,
    "margin_finance_held": 7,
    "margin_use_pct": 8,
    "margin_limit": 9,
    "short_prev": 10,
    "short_sell": 11,
    "short_cover": 12,
    "short_stock_repay": 13,
    "short_balance": 14,
    "short_finance_held": 15,
    "short_use_pct": 16,
    "short_limit": 17,
    "offset": 18,
    "note": 19,
}

_MARGIN_SIDE = ("buy", "sell", "cash_repay", "prev", "balance")
_SHORT_SIDE = ("cover", "sell", "stock_repay", "prev", "balance")
_MARGN_MARGIN = tuple(f"margin_{s}" for s in _MARGIN_SIDE)
_MARGN_SHORT = tuple(f"short_{s}" for s in _SHORT_SIDE)
# MI_MARGN summary: label -> (row id, fields for columns 1..5)
_MARGN_SUMMARY_ROWS = (
    ("融資(交易單位)", "margin_units", _MARGN_MARGIN),
    ("融券(交易單位)", "short_units", _MARGN_SHORT),
    ("融資金額(仟元)", "margin_amount", _MARGN_MARGIN),
)
_TPEX_SUMMARY_COLS = {
    "margin_prev": 2,
    "margin_buy": 3,
    "margin_sell": 4,
    "margin_cash_repay": 5,
    "margin_balance": 6,
    "short_prev": 10,
    "short_sell": 11,
    "short_cover": 12,
    "short_stock_repay": 13,
    "short_balance": 14,
}
_TPEX_SUMMARY_ROWS = (
    ("合計(張)", "units", tuple(_TPEX_SUMMARY_COLS)),
    ("融資金(仟元)", "margin_amount", tuple(f for f in _TPEX_SUMMARY_COLS if f[0] == "m")),
)


@dataclass(frozen=True)
class FlowParse:
    records: tuple[dict[str, object], ...]
    coverage_state: str
    actual_date: str | None
    warnings: tuple[str, ...] = ()


def _err(message: str, raw: sources.RawBatch) -> sources.ContractError:
    return sources.ContractError(message, raw)


def _day8(value: object, raw: sources.RawBatch) -> str:
    text = str(value)
    if not re.fullmatch(r"\d{8}", text):
        raise _err("invalid response date", raw)
    try:
        return date(int(text[:4]), int(text[4:6]), int(text[6:])).isoformat()
    except ValueError:
        raise _err("invalid response date", raw) from None


def _roc_slash(value: object, raw: sources.RawBatch) -> str:
    m = re.fullmatch(r"(\d{2,3})/(\d{2})/(\d{2})", str(value))
    if not m:
        raise _err("invalid response date", raw)
    try:
        return date(int(m[1]) + 1911, int(m[2]), int(m[3])).isoformat()
    except ValueError:
        raise _err("invalid response date", raw) from None


def _cells(row: object, width: int, raw: sources.RawBatch) -> list[str]:
    if not isinstance(row, list) or len(row) != width:
        raise _err("flow row width mismatch", raw)
    out: list[str] = []
    for cell in row:
        if isinstance(cell, bool) or not isinstance(cell, str | int):
            raise _err("invalid flow cell type", raw)
        out.append(str(cell))
    return out


def _num(cell: str, field: str, flags: list[str], raw: sources.RawBatch) -> int | None:
    s = cell.strip()
    if s in _PLACEHOLDERS:
        flags.append(f"placeholder:{field}")
        return None
    if not _INT.fullmatch(s):
        raise _err(f"invalid numeric field {field}", raw)
    return int(s.replace(",", ""))


def _pct(cell: str, field: str, flags: list[str], raw: sources.RawBatch) -> str | None:
    s = cell.strip()
    if s in _PLACEHOLDERS:
        flags.append(f"placeholder:{field}")
        return None
    if not _DECIMAL.fullmatch(s):
        raise _err(f"invalid percentage field {field}", raw)
    return s.replace(",", "")


def _symbol(cell: str, seen: set[str], raw: sources.RawBatch) -> str:
    symbol = cell.strip()
    if not _SYMBOL.fullmatch(symbol):
        raise _err("invalid or non-code symbol", raw)
    if symbol in seen:
        raise _err("duplicate symbol", raw)
    seen.add(symbol)
    return symbol


def _count(value: object, expected: int, raw: sources.RawBatch) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value != expected:
        raise _err("row count mismatch", raw)


def _rows(table: Any, header: list[str], raw: sources.RawBatch) -> list[Any]:
    if not isinstance(table, dict) or table.get("fields") != header:
        raise _err("unknown flow table header", raw)
    data = table.get("data")
    if not isinstance(data, list):
        raise _err("flow table data missing", raw)
    return data


def _base(
    raw: sources.RawBatch, kind: str, day: str, key: str, symbol: str | None
) -> dict[str, object]:
    return {
        "kind": kind,
        "source": raw.source,
        "market": raw.source,
        "dataset": raw.dataset,
        "symbol": symbol,
        "date": day,
        "record_date": day,
        "record_key": key,
    }


def _empty(warnings: tuple[str, ...] = ("empty_unverified",)) -> FlowParse:
    return FlowParse((), "empty_unverified", None, warnings)


def _has_rows(table: object) -> bool:
    return isinstance(table, dict) and isinstance(table.get("data"), list) and bool(table["data"])


def parse_flow(raw: sources.RawBatch, doc: dict[str, Any], request_date: str) -> FlowParse:
    """Parse one allowlisted flow response; ``request_date`` is ISO YYYY-MM-DD."""
    key = (raw.source, raw.dataset)
    if key not in FLOW_DATASETS:
        raise _err("unknown flow dataset", raw)
    if raw.source == "twse":
        stat = doc.get("stat")
        if isinstance(stat, str) and stat in _TWSE_EMPTY_STATS:
            return _twse_empty(raw, doc, request_date)
        if stat != "OK":
            raise _err("missing or unknown official response status", raw)
        if "date" not in doc or _day8(doc["date"], raw) != request_date:
            raise _err("response date mismatch", raw)
        if raw.dataset == "T86":
            return _parse_t86(raw, doc, request_date)
        return _parse_margn(raw, doc, request_date)
    if doc.get("stat") != "ok":
        raise _err("missing or unknown official response status", raw)
    tables = doc.get("tables")
    if not isinstance(tables, list) or not all(isinstance(t, dict) for t in tables):
        raise _err("flow tables missing", raw)
    real = [t for t in tables if t]
    if any(not isinstance(t.get("data"), list) for t in real):
        raise _err("flow table data missing", raw)
    if sum(len(t["data"]) for t in real) == 0:
        return _tpex_empty(raw, doc, real, request_date)
    if len(real) != 1 or (raw.dataset == "instiDailyTrade" and len(tables) > 2):
        raise _err("unexpected flow table layout", raw)
    table = real[0]
    if "date" not in doc or _day8(doc["date"], raw) != request_date:
        raise _err("response date mismatch", raw)
    if "date" not in table or _roc_slash(table["date"], raw) != request_date:
        raise _err("response date mismatch", raw)
    if "totalCount" in doc:
        _count(doc["totalCount"], len(table["data"]), raw)
    if "totalCount" in table:
        _count(table["totalCount"], len(table["data"]), raw)
    if raw.dataset == "instiDailyTrade":
        return _parse_tpex_insti(raw, table, request_date)
    return _parse_tpex_margin(raw, table, request_date)


def _twse_empty(raw: sources.RawBatch, doc: dict[str, Any], day: str) -> FlowParse:
    if "date" in doc and _day8(doc["date"], raw) != day:
        raise _err("response date mismatch", raw)
    tables = doc.get("tables")
    if _has_rows(doc) or (isinstance(tables, list) and any(_has_rows(t) for t in tables)):
        raise _err("empty response contains data", raw)
    return _empty()


def _tpex_empty(raw: sources.RawBatch, doc: dict[str, Any], real: list[Any], day: str) -> FlowParse:
    if "date" in doc and _day8(doc["date"], raw) != day:
        raise _err("response date mismatch", raw)
    for table in real:
        if "date" in table and _roc_slash(table["date"], raw) != day:
            raise _err("response date mismatch", raw)
    return _empty()


# --- institutional -----------------------------------------------------------------------------


def _inst_identity(rec: dict[str, object], fmt: str) -> bool:
    def val(name: str) -> int | None:
        v = rec[name]
        return v if isinstance(v, int) else None

    def eq(total: str, parts: tuple[str, ...]) -> bool:
        t, ps = val(total), [val(p) for p in parts]
        if t is None or any(p is None for p in ps):
            return True  # a placeholder null makes this identity unevaluable
        return t == sum(p for p in ps if p is not None)

    for g in (*_INST_GROUPS, "dealer"):
        b, s, n = val(f"{g}_buy"), val(f"{g}_sell"), val(f"{g}_net")
        if b is not None and s is not None and n is not None and b - s != n:
            return False
    ok = eq("dealer_net", ("dealer_prop_net", "dealer_hedge_net"))
    if fmt == "twse_t86_v1":
        ok = ok and eq(
            "total_net", ("foreign_ex_dealer_net", "foreign_dealer_net", "trust_net", "dealer_net")
        )
    else:
        if fmt == "tpex_insti_new_v1":
            ok = ok and eq("foreign_total_net", ("foreign_ex_dealer_net", "foreign_dealer_net"))
        ok = ok and eq("total_net", ("foreign_total_net", "trust_net", "dealer_net"))
    return ok


def _inst_records(
    raw: sources.RawBatch,
    table: Any,
    header: list[str],
    cols: dict[str, int],
    fmt: str,
    day: str,
    extra_flags: tuple[str, ...] = (),
) -> FlowParse:
    data = _rows(table, header, raw)
    if not data:
        raise _err("flow table has no rows", raw)
    seen: set[str] = set()
    records: list[dict[str, object]] = []
    for row in data:
        c = _cells(row, len(header), raw)
        symbol = _symbol(c[0], seen, raw)
        flags = list(extra_flags)
        rec = _base(raw, "flow_institutional", day, f"{raw.dataset}:{symbol}", symbol)
        rec.update(source_format=fmt, name=c[1].strip(), unit="股")
        for field in _INST_FIELDS:
            rec[field] = _num(c[cols[field]], field, flags, raw) if field in cols else None
        if not _inst_identity(rec, fmt):
            raise _err("institutional identity mismatch", raw)
        rec["quality_flags"] = flags
        records.append(rec)
    return FlowParse(tuple(records), "ok", day)


def _parse_t86(raw: sources.RawBatch, doc: dict[str, Any], day: str) -> FlowParse:
    data = _rows(doc, _T86_HEADER, raw)
    _count(doc.get("total", len(data)), len(data), raw)
    return _inst_records(raw, doc, _T86_HEADER, _T86_COLS, "twse_t86_v1", day)


def _parse_tpex_insti(raw: sources.RawBatch, table: dict[str, Any], day: str) -> FlowParse:
    fields = table.get("fields")
    if fields == _TPEX_INSTI_OLD_HEADER:
        return _inst_records(
            raw,
            table,
            _TPEX_INSTI_OLD_HEADER,
            _TPEX_OLD_COLS,
            "tpex_insti_old_v1",
            day,
            ("legacy_foreign_scope_unverified",),
        )
    return _inst_records(
        raw, table, _TPEX_INSTI_NEW_HEADER, _TPEX_NEW_COLS, "tpex_insti_new_v1", day
    )


# --- margin ------------------------------------------------------------------------------------


def _margin_record(
    raw: sources.RawBatch,
    c: list[str],
    cols: dict[str, int],
    fmt: str,
    unit: str,
    day: str,
    seen: set[str],
) -> dict[str, object]:
    symbol = _symbol(c[0], seen, raw)
    flags: list[str] = []
    rec = _base(raw, "flow_margin", day, f"{raw.dataset}:{symbol}", symbol)
    rec.update(source_format=fmt, name=c[1].strip(), unit=unit)
    for field in _MARGIN_FIELDS:
        if field not in cols:
            rec[field] = None
        elif field in _PCT_FIELDS:
            rec[field] = _pct(c[cols[field]], field, flags, raw)
        else:
            rec[field] = _num(c[cols[field]], field, flags, raw)
    rec["note"] = c[cols["note"]].strip()
    rec["quality_flags"] = flags
    return rec


def _summary_record(
    raw: sources.RawBatch,
    day: str,
    row_id: str,
    label: str,
    unit: str,
    values: dict[str, int | None],
    flags: list[str],
) -> dict[str, object]:
    rec = _base(raw, "flow_margin_summary", day, f"summary:{row_id}", None)
    rec.update(row=row_id, label=label, unit=unit, values=values, quality_flags=flags)
    return rec


def _warnings(
    raw: sources.RawBatch,
    day: str,
    stocks: list[dict[str, object]],
    summaries: list[tuple[str, dict[str, int | None]]],
) -> list[dict[str, object]]:
    """Compare unit-denominated summary rows with per-stock column sums (data is untouched)."""
    out: list[dict[str, object]] = []
    for row_id, values in summaries:
        for field, summary_value in values.items():
            if summary_value is None:
                continue
            stock_sum = sum(v for r in stocks if isinstance(v := r[field], int))
            if stock_sum != summary_value:
                rec = _base(raw, "flow_quality_warning", day, f"warning:{row_id}:{field}", None)
                rec.update(
                    summary_row=row_id,
                    field=field,
                    stock_sum=stock_sum,
                    summary_value=summary_value,
                    diff=stock_sum - summary_value,
                    quality_flags=[],
                )
                out.append(rec)
    return out


def _parse_margn(raw: sources.RawBatch, doc: dict[str, Any], day: str) -> FlowParse:
    tables = doc.get("tables")
    if not isinstance(tables, list) or len(tables) != 2:
        raise _err("unexpected flow table layout", raw)
    summary_rows = _rows(tables[0], _MARGN_SUMMARY_HEADER, raw)
    stock_table = tables[1]
    data = _rows(stock_table, _MARGN_HEADER, raw)
    if stock_table.get("groups") != _MARGN_GROUPS:
        raise _err("unknown flow table groups", raw)
    if "totalCount" in stock_table:
        _count(stock_table["totalCount"], len(data), raw)
    if "totalCount" in doc:
        _count(doc["totalCount"], len(summary_rows) + len(data), raw)
    if not data:
        raise _err("flow table has no rows", raw)
    if len(summary_rows) != len(_MARGN_SUMMARY_ROWS):
        raise _err("unknown margin summary rows", raw)
    summary_cells = [_cells(r, len(_MARGN_SUMMARY_HEADER), raw) for r in summary_rows]
    if [c[0].strip() for c in summary_cells] != [label for label, _, _ in _MARGN_SUMMARY_ROWS]:
        raise _err("unknown margin summary labels", raw)
    seen: set[str] = set()
    stocks = [
        _margin_record(
            raw,
            _cells(row, len(_MARGN_HEADER), raw),
            _MARGN_COLS,
            "twse_margn_v1",
            "交易單位",
            day,
            seen,
        )
        for row in data
    ]
    records: list[dict[str, object]] = []
    unit_rows: list[tuple[str, dict[str, int | None]]] = []
    for c, (label, row_id, fields) in zip(summary_cells, _MARGN_SUMMARY_ROWS, strict=True):
        flags: list[str] = []
        values = {f: _num(c[1 + i], f, flags, raw) for i, f in enumerate(fields)}
        unit_match = _UNIT_LABEL.fullmatch(label)
        assert unit_match is not None
        unit = unit_match[1]
        records.append(_summary_record(raw, day, row_id, label, unit, values, flags))
        if unit == "交易單位":
            unit_rows.append((row_id, values))
    records = [*stocks, *records, *_warnings(raw, day, stocks, unit_rows)]
    return FlowParse(tuple(records), "ok", day)


def _parse_tpex_margin(raw: sources.RawBatch, table: dict[str, Any], day: str) -> FlowParse:
    data = _rows(table, _TPEX_MARGIN_HEADER, raw)
    summary = table.get("summary")
    if not isinstance(summary, list) or len(summary) != len(_TPEX_SUMMARY_ROWS):
        raise _err("unknown margin summary rows", raw)
    summary_cells = [_cells(r, len(_TPEX_MARGIN_HEADER), raw) for r in summary]
    if [c[1].strip() for c in summary_cells] != [label for label, _, _ in _TPEX_SUMMARY_ROWS]:
        raise _err("unknown margin summary labels", raw)
    seen: set[str] = set()
    stocks = [
        _margin_record(
            raw,
            _cells(row, len(_TPEX_MARGIN_HEADER), raw),
            _TPEX_MARGIN_COLS,
            "tpex_margin_v1",
            "張",
            day,
            seen,
        )
        for row in data
    ]
    records: list[dict[str, object]] = []
    unit_rows: list[tuple[str, dict[str, int | None]]] = []
    for c, (label, row_id, fields) in zip(summary_cells, _TPEX_SUMMARY_ROWS, strict=True):
        mapped = {_TPEX_SUMMARY_COLS[f] for f in fields}
        if c[0].strip() or any(c[i].strip() for i in range(2, len(c)) if i not in mapped):
            raise _err("unexpected margin summary cells", raw)
        flags: list[str] = []
        values = {f: _num(c[_TPEX_SUMMARY_COLS[f]], f, flags, raw) for f in fields}
        unit_match = _UNIT_LABEL.fullmatch(label)
        assert unit_match is not None
        unit = unit_match[1]
        records.append(_summary_record(raw, day, row_id, label, unit, values, flags))
        if unit == "張":
            unit_rows.append((row_id, values))
    records = [*stocks, *records, *_warnings(raw, day, stocks, unit_rows)]
    return FlowParse(tuple(records), "ok", day)
