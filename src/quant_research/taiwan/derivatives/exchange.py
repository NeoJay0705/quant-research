"""Pure parsers for TWSE and TPEx JSON responses: warrant daily quotes and odd-lot quotes.

Every contract violation raises ``sources.ContractError`` (fail closed).
"""

from __future__ import annotations

import json
import re
from typing import Any

from . import _common as c
from ._common import ParseResult, Row

_TWSE_EMPTY_STATS = frozenset(
    {
        "很抱歉，沒有符合條件的資料!",
        "查無資料",
        "查無符合條件資料",
        "查無符合條件的資料",
        "沒有符合條件的資料",
    }
)
TWSE_WARRANT = re.compile(r"0[3-8]\d{3}[0-9A-Z]")
TPEX_WARRANT = re.compile(r"7\d{4}[0-9A-Z]")

MI_INDEX_HEADER = [
    "證券代號",
    "證券名稱",
    "成交股數",
    "成交筆數",
    "成交金額",
    "開盤價",
    "最高價",
    "最低價",
    "收盤價",
    "漲跌(+/-)",
    "漲跌價差",
    "最後揭示買價",
    "最後揭示買量",
    "最後揭示賣價",
    "最後揭示賣量",
    "本益比",
]
_TPEX_WARRANT_BASE = [
    "代號",
    "名稱",
    "收盤",
    "漲跌",
    "開盤",
    "最高",
    "最低",
    "均價",
    "成交股數",
    "成交金額(元)",
    "成交筆數",
]
_TPEX_WARRANT_TAIL = ["發行股數", "次日 參考價", "次日 漲停價", "次日 跌停價"]
# Older files carry bid/ask prices only; newer ones add the last bid/ask volumes, whose unit label
# (1,000-share lots) reads either "千股" or "張數" depending on the period.
TPEX_WARRANT_HEADER_PRICES = [*_TPEX_WARRANT_BASE, "最後買價", "最後賣價", *_TPEX_WARRANT_TAIL]


def _with_volumes(unit: str) -> list[str]:
    return [
        *_TPEX_WARRANT_BASE,
        "最後買價",
        f"最後買量({unit})",
        "最後賣價",
        f"最後賣量({unit})",
        *_TPEX_WARRANT_TAIL,
    ]


TPEX_WARRANT_HEADERS_VOLUMES = [_with_volumes("千股"), _with_volumes("張數")]
TWTC7U_HEADER = [
    "證券代號",
    "證券名稱",
    "成交股數",
    "成交筆數",
    "成交金額",
    "當日第一次成交價",
    "當日最後一次成交價",
    "當日最高價",
    "當日最低價",
    "最後揭示買價",
    "最後揭示買量",
    "最後揭示賣價",
    "最後揭示賣量",
]
ODD_QUOTE_HEADER = [
    "代號",
    "名稱",
    "最後成交價",
    "漲跌",
    "首筆成交價",
    "最高",
    "最低",
    "成交股數",
    "成交金額(元)",
    "成交筆數",
    "最後買價",
    "最後買量(股)",
    "最後賣價",
    "最後賣量(股)",
]


def _doc(body: bytes) -> dict[str, Any]:
    try:
        doc = json.loads(c.decode_utf8(body))
    except json.JSONDecodeError:
        raise c.err("invalid JSON response") from None
    if not isinstance(doc, dict):
        raise c.err("invalid response envelope")
    return doc


def _check_date(request_date: str) -> str:
    return c.check_iso(request_date, "request_date")


def _fields_match(fields: object, header: list[str]) -> bool:
    return isinstance(fields, list) and [c.normalize(str(f)) for f in fields] == [
        c.normalize(h) for h in header
    ]


def _table_rows(table: Any, width: int) -> list[list[str]]:
    data = table.get("data") if isinstance(table, dict) else None
    if not isinstance(data, list):
        raise c.err("table data missing")
    out = []
    for row in data:
        if not isinstance(row, list) or len(row) != width:
            raise c.err("table row width mismatch")
        if not all(isinstance(x, str | int) and not isinstance(x, bool) for x in row):
            raise c.err("invalid cell type")
        out.append([str(x) for x in row])
    return out


def _count(value: object, expected: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value != expected:
        raise c.err("row count mismatch")


def _twse_envelope(doc: dict[str, Any], request_date: str) -> bool:
    """Validate the TWSE envelope; True when the response is a known 'no data' answer."""
    stat = doc.get("stat")
    if isinstance(stat, str) and stat in _TWSE_EMPTY_STATS:
        if "date" in doc and c.compact_date(doc["date"]) != request_date:
            raise c.err("response date mismatch")
        if doc.get("data") or any(
            isinstance(t, dict) and t.get("data") for t in doc.get("tables", []) or []
        ):
            raise c.err("empty response contains data")
        return True
    if stat != "OK":
        raise c.err("missing or unknown response status")
    if "date" not in doc or c.compact_date(doc["date"]) != request_date:
        raise c.err("response date mismatch")
    return False


def parse_warrant_twse(body: bytes, request_date: str) -> ParseResult:
    """TWSE all-securities daily quotes (``MI_INDEX`` with ``type=ALL``): warrant rows only."""
    day = _check_date(request_date)
    doc = _doc(body)
    if _twse_envelope(doc, day):
        return ParseResult((), "empty", None)
    tables = doc.get("tables")
    if not isinstance(tables, list):
        raise c.err("tables missing")
    quote = [
        t
        for t in tables
        if isinstance(t, dict) and isinstance(t.get("title"), str) and "每日收盤行情" in t["title"]
    ]
    if len(quote) != 1:
        raise c.err("daily quote table not found")
    table = quote[0]
    if not _fields_match(table.get("fields"), MI_INDEX_HEADER):
        raise c.err("unknown table header")
    out: list[Row] = []
    seen: set[str] = set()
    for r in _table_rows(table, len(MI_INDEX_HEADER)):
        code = c.clean(r[0])
        if not TWSE_WARRANT.fullmatch(code):
            continue
        if code in seen:
            raise c.err("duplicate warrant code")
        seen.add(code)
        volume = c.integer(r[2], "volume")
        bid_vol = c.integer(r[12], "best_bid_vol")
        ask_vol = c.integer(r[14], "best_ask_vol")
        out.append(
            {
                "trade_date": day,
                "market": "twse",
                "code": code,
                "name": c.clean(r[1]),
                "volume": volume,
                "trades": c.integer(r[3], "trades"),
                "amount": c.integer(r[4], "amount"),
                "open": c.price(r[5], "open", volume),
                "high": c.price(r[6], "high", volume),
                "low": c.price(r[7], "low", volume),
                "close": c.price(r[8], "close", volume),
                "best_bid": c.price(r[11], "best_bid", bid_vol),
                "best_bid_vol": bid_vol,
                "best_ask": c.price(r[13], "best_ask", ask_vol),
                "best_ask_vol": ask_vol,
            }
        )
    return ParseResult(tuple(out), "ok" if out else "empty", day)


def _table_date(value: object) -> str:
    """Table date of a TPEx response: ``YYYYMMDD`` or ROC ``YYY/MM/DD``."""
    text = str(value)
    return c.compact_date(text) if re.fullmatch(r"\d{8}", text) else c.roc_date(text)


def _tpex_table(doc: dict[str, Any], request_date: str) -> dict[str, Any]:
    """First table of a TPEx response."""
    if doc.get("stat") != "ok":
        raise c.err("missing or unknown response status")
    if "date" in doc and c.compact_date(doc["date"]) != request_date:
        raise c.err("response date mismatch")
    tables = doc.get("tables")
    if not isinstance(tables, list) or not tables or not isinstance(tables[0], dict):
        raise c.err("tables missing")
    table = tables[0]
    if "date" in table and _table_date(table["date"]) != request_date:
        raise c.err("response date mismatch")
    return table


def parse_warrant_tpex(body: bytes, request_date: str) -> ParseResult:
    """TPEx daily quotes (``dailyQuotes``): warrant rows only.

    The last bid/ask volumes are present only in newer files; they are NULL otherwise.
    """
    day = _check_date(request_date)
    table = _tpex_table(_doc(body), day)
    fields = table.get("fields")
    if any(_fields_match(fields, h) for h in TPEX_WARRANT_HEADERS_VOLUMES):
        with_volumes = True
    elif _fields_match(fields, TPEX_WARRANT_HEADER_PRICES):
        with_volumes = False
    else:
        raise c.err("unknown table header")
    width = len(TPEX_WARRANT_HEADERS_VOLUMES[0] if with_volumes else TPEX_WARRANT_HEADER_PRICES)
    data = _table_rows(table, width)
    if "totalCount" in table:
        _count(table["totalCount"], len(data))
    out: list[Row] = []
    seen: set[str] = set()
    for r in data:
        code = c.clean(r[0])
        if not TPEX_WARRANT.fullmatch(code):
            continue
        if code in seen:
            raise c.err("duplicate warrant code")
        seen.add(code)
        volume = c.integer(r[8], "volume")
        if with_volumes:
            bid_vol = c.integer(r[12], "best_bid_vol")
            ask = r[13]
            ask_vol = c.integer(r[14], "best_ask_vol")
        else:
            bid_vol = None
            ask = r[12]
            ask_vol = None
        out.append(
            {
                "trade_date": day,
                "market": "tpex",
                "code": code,
                "name": c.clean(r[1]),
                "volume": volume,
                "trades": c.integer(r[10], "trades"),
                "amount": c.integer(r[9], "amount"),
                "open": c.price(r[4], "open", volume),
                "high": c.price(r[5], "high", volume),
                "low": c.price(r[6], "low", volume),
                "close": c.price(r[2], "close", volume),
                "best_bid": c.price(r[11], "best_bid", bid_vol),
                "best_bid_vol": bid_vol,
                "best_ask": c.price(ask, "best_ask", ask_vol),
                "best_ask_vol": ask_vol,
            }
        )
    return ParseResult(tuple(out), "ok" if out else "empty", day)


def _oddlot(day: str, market: str, r: list[str], idx: dict[str, int], seen: set[str]) -> Row:
    sym = c.symbol(r[0])
    if sym in seen:
        raise c.err("duplicate symbol")
    seen.add(sym)
    volume = c.integer(r[idx["volume"]], "volume")
    bid_vol = c.integer(r[idx["best_bid_vol"]], "best_bid_vol")
    ask_vol = c.integer(r[idx["best_ask_vol"]], "best_ask_vol")
    return {
        "trade_date": day,
        "market": market,
        "symbol": sym,
        "name": c.clean(r[1]),
        "volume": volume,
        "trades": c.integer(r[idx["trades"]], "trades"),
        "amount": c.integer(r[idx["amount"]], "amount"),
        "first": c.price(r[idx["first"]], "first", volume),
        "last": c.price(r[idx["last"]], "last", volume),
        "high": c.price(r[idx["high"]], "high", volume),
        "low": c.price(r[idx["low"]], "low", volume),
        "best_bid": c.price(r[idx["best_bid"]], "best_bid", bid_vol),
        "best_bid_vol": bid_vol,
        "best_ask": c.price(r[idx["best_ask"]], "best_ask", ask_vol),
        "best_ask_vol": ask_vol,
    }


_TWSE_ODD_COLS = {
    "volume": 2,
    "trades": 3,
    "amount": 4,
    "first": 5,
    "last": 6,
    "high": 7,
    "low": 8,
    "best_bid": 9,
    "best_bid_vol": 10,
    "best_ask": 11,
    "best_ask_vol": 12,
}
_TPEX_ODD_COLS = {
    "last": 2,
    "first": 4,
    "high": 5,
    "low": 6,
    "volume": 7,
    "amount": 8,
    "trades": 9,
    "best_bid": 10,
    "best_bid_vol": 11,
    "best_ask": 12,
    "best_ask_vol": 13,
}


def parse_oddlot_twse(body: bytes, request_date: str) -> ParseResult:
    """TWSE intraday odd-lot quotes (``TWTC7U``); the trailing total row is dropped."""
    day = _check_date(request_date)
    doc = _doc(body)
    if _twse_envelope(doc, day):
        return ParseResult((), "empty", None)
    if not _fields_match(doc.get("fields"), TWTC7U_HEADER):
        raise c.err("unknown table header")
    data = _table_rows(doc, len(TWTC7U_HEADER))
    if "total" in doc:
        _count(doc["total"], len(data))
    out: list[Row] = []
    seen: set[str] = set()
    for r in data:
        if c.clean(r[0]) == "" and c.clean(r[1]) == "合計":
            continue
        out.append(_oddlot(day, "twse", r, _TWSE_ODD_COLS, seen))
    return ParseResult(tuple(out), "ok" if out else "empty", day)


def parse_oddlot_tpex(body: bytes, request_date: str) -> ParseResult:
    """TPEx intraday odd-lot quotes (``oddQuote``)."""
    day = _check_date(request_date)
    table = _tpex_table(_doc(body), day)
    if not _fields_match(table.get("fields"), ODD_QUOTE_HEADER):
        raise c.err("unknown table header")
    data = _table_rows(table, len(ODD_QUOTE_HEADER))
    if "totalCount" in table:
        _count(table["totalCount"], len(data))
    seen: set[str] = set()
    out = [_oddlot(day, "tpex", r, _TPEX_ODD_COLS, seen) for r in data]
    return ParseResult(tuple(out), "ok" if out else "empty", day)
