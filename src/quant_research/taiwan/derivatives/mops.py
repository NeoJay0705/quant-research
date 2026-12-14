"""Pure parser for the MOPS warrant-terms listing (HTML, paginated).

Every contract violation raises ``sources.ContractError`` (fail closed).
"""

from __future__ import annotations

import re

from . import _common as c
from ._common import ParseResult, Row

MARKETS = {"twse": "上市日期", "tpex": "上櫃日期"}
_HEAD = ["權證代號", "權證簡稱", "發行機構名稱", "權證類型", "流動量提供者報價方式"]
_MIDDLE = [
    "履約開始日",
    "最後交易日",
    "履約截止日",
    "結算方式說明(詳備註一)",
    "權證發行數量(仟單位)",
    "標的代號",
    "標的名稱",
    "最新標的履約配發數量(每仟單位權證)",
    "原始履約價格(元)/履約點數(備註二)",
    "原始上限價格(元)/上限點數",
    "原始下限價格(元)/下限點數",
    "最新履約價格(元)/履約點數(備註二)",
    "最新上限價格(元)/上限點數",
    "最新下限價格(元)/下限點數",
]
PAGE_SIZE = 1000  # rows per result page; a page of exactly this size may have a successor
_NO_DATA = "查無所需資料"
_PAGER = re.compile(r"&nbsp;&nbsp;(\d+)/(\d+)&nbsp;&nbsp;")


def terms_header(market: str) -> list[str]:
    if market not in MARKETS:
        raise ValueError("market must be 'twse' or 'tpex'")
    return [*_HEAD, MARKETS[market], *_MIDDLE]


def _has_terms_header(text: str) -> bool:
    """True when the body has a result table whose header is the warrant-terms header."""
    heads = [[c.normalize(h) for h in terms_header(m)] for m in MARKETS]
    return any(
        cls == "hasBorder" and rows and [c.normalize(x) for x in rows[0]] in heads
        for cls, rows in c.html_tables(text)
    )


def has_no_data_text(body: bytes) -> bool:
    """True when the body carries the server's no-data text and no warrant-terms table."""
    text = c.decode_utf8(body)
    return _NO_DATA in text and not _has_terms_header(text)


def page_info(body: bytes, *, beyond_total: bool = False) -> tuple[int, int] | None:
    """``(current page, total pages)`` from the pager of a result page, None without a pager.

    The server writes the pager ``1/0`` on some single-page results. It is read as
    ``(1, 1)`` only when the body also has the warrant-terms result table; without that
    table, ``1/0`` is an invalid pager like any other with ``page`` outside ``1..total``.
    The server rounds the total instead of rounding it up, so the last partial page of a long
    listing is shown as ``total + 1``/``total``; ``beyond_total`` accepts such a page (>= 1).
    """
    text = c.decode_utf8(body)
    m = _PAGER.search(text)
    if not m:
        return None
    page, total = int(m[1]), int(m[2])
    if (page, total) == (1, 0) and _has_terms_header(text):
        return 1, 1
    if not 1 <= page <= (max(total, page) if beyond_total else total):
        raise c.err("invalid pager")
    return page, total


def _date(text: str, field: str, required: bool = False) -> str | None:
    s = c.clean(text)
    if s in c.PLACEHOLDERS:
        if required:
            raise c.err(f"missing {field}")
        return None
    return c.roc_date(s, field)


def parse_warrant_terms(body: bytes, market: str) -> ParseResult:
    """One result page of warrant terms; ``market`` is ``twse`` (r=1) or ``tpex`` (r=2)."""
    header = terms_header(market)
    text = c.decode_utf8(body)
    tables = [rows for cls, rows in c.html_tables(text) if cls == "hasBorder"]
    if not tables:
        if _NO_DATA in text:
            return ParseResult((), "empty", None)
        raise c.err("terms table not found")
    if len(tables) != 1:
        raise c.err("unexpected table layout")
    rows = tables[0]
    if not rows or [c.normalize(x) for x in rows[0]] != [c.normalize(h) for h in header]:
        raise c.err("unknown terms table header")
    out: list[Row] = []
    seen: set[tuple[str, str]] = set()
    for r in rows[1:]:
        if len(r) != len(header):
            raise c.err("terms row width mismatch")
        code = c.clean(r[0])
        if not re.fullmatch(r"[0-9A-Za-z]+", code):
            raise c.err("invalid warrant code")
        list_date = _date(r[5], "list_date", required=True)
        key = (code, str(list_date))
        if key in seen:
            raise c.err("duplicate warrant row")
        seen.add(key)
        out.append(
            {
                "market": market,
                "code": code,
                "name": c.clean(r[1]),
                "issuer": c.clean(r[2]),
                "wtype": c.clean(r[3]),
                "quote_method": c.clean(r[4]),
                "list_date": list_date,
                "exercise_start": _date(r[6], "exercise_start"),
                "last_trade_date": _date(r[7], "last_trade_date"),
                "expiry": _date(r[8], "expiry"),
                "settle_method": c.clean(r[9]),
                "issue_units": c.integer(r[10], "issue_units"),
                "underlying_symbol": c.clean(r[11]),
                "underlying_name": c.clean(r[12]),
                "ratio_latest": c.number(r[13], "ratio_latest"),
                "strike_orig": c.number(r[14], "strike_orig"),
                "upper_orig": c.number(r[15], "upper_orig"),
                "lower_orig": c.number(r[16], "lower_orig"),
                "strike_latest": c.number(r[17], "strike_latest"),
                "upper_latest": c.number(r[18], "upper_latest"),
                "lower_latest": c.number(r[19], "lower_latest"),
            }
        )
    return ParseResult(tuple(out), "ok" if out else "empty", None)
