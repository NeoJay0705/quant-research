"""Pure parsers for TAIFEX downloads: futures daily CSV/zip, large traders, contract notices.

Every contract violation raises ``sources.ContractError`` (fail closed).
"""

from __future__ import annotations

import csv
import io
import re
import zipfile

from . import _common as c
from ._common import ParseResult, Row

FUT_HEADER = [
    "交易日期",
    "契約",
    "到期月份(週別)",
    "開盤價",
    "最高價",
    "最低價",
    "收盤價",
    "漲跌價",
    "漲跌%",
    "成交量",
    "結算價",
    "未沖銷契約數",
    "最後最佳買價",
    "最後最佳賣價",
    "歷史最高價",
    "歷史最低價",
    "是否因訊息面暫停交易",
    "交易時段",
    "價差對單式委託成交量",
]
LARGE_TRADER_HEADER = [
    "日期",
    "商品(契約)",
    "商品名稱(契約名稱)",
    "到期月份(週別)",
    "交易人類別",
    "前五大交易人買方",
    "前五大交易人賣方",
    "前十大交易人買方",
    "前十大交易人賣方",
    "全市場未沖銷部位數",
]
ADJUST_HEADER = ["日期", "標題"]
_SESSIONS = frozenset({"一般", "盤後"})
_LARGE_TRADER_FOOTERS = ("月份類別格式", "交易人類別格式", "-表當日")
_ZIP_MEMBER = re.compile(r"(\d{4})_fut\.csv")
_MAX_CSV_BYTES = 1024 * 1024 * 1024
_CODE_GROUP = re.compile(r"[（(]\s*代號\s*([^）)]*)[）)]")
_CODE_SPLIT = re.compile(r"\s*(?:及|、|,|，|和|與|/)\s*")
_CODE = re.compile(r"[A-Z0-9]{2,5}")


def _csv_rows(text: str, header: list[str], footers: tuple[str, ...] = ()) -> list[list[str]]:
    """Data rows of a TAIFEX CSV; the header must match exactly (fail closed).

    One-cell rows starting with a known footer note are skipped; any other short row fails.
    """
    text = text.replace("\x1a", "").lstrip("\ufeff")
    rows = [r for r in csv.reader(io.StringIO(text, newline="")) if r]
    if not rows or [c.clean(x) for x in rows[0]] != header:
        raise c.err("unknown CSV header")
    out = []
    for row in rows[1:]:
        if len(row) == 1 and row[0].strip().startswith(footers):
            continue
        # Rows carry one trailing comma; tolerate exactly one empty extra cell.
        if len(row) == len(header) + 1 and not row[-1].strip():
            row = row[:-1]
        if len(row) != len(header):
            raise c.err("CSV row width mismatch")
        out.append(row)
    return out


def _taifex_text(body: bytes) -> tuple[str, bool]:
    """Decode a Big5 CSV; the second value is True for the known 'no data' HTML notice."""
    head = body[:512].lstrip().lower()
    if head.startswith((b"<!doctype", b"<html", b"<head")):
        if "查無資料".encode() in body:
            return "", True
        raise c.err("HTML response is not CSV")
    return c.decode_big5(body), False


def _halted(text: str) -> int:
    s = c.clean(text)
    if s == "":
        return 0
    if s == "*":
        return 1
    raise c.err("invalid halt flag")


def _fut_rows(text: str, start: str | None, end: str | None, year: int | None) -> tuple[Row, ...]:
    out: list[Row] = []
    seen: set[tuple[object, ...]] = set()
    for r in _csv_rows(text, FUT_HEADER):
        day = c.slash_date(r[0], "trade_date")
        c.check_range(day, start, end)
        if year is not None and int(day[:4]) != year:
            raise c.err("row date outside the requested year")
        contract = c.symbol(r[1], "contract")
        expiry = c.clean(r[2])
        if not re.fullmatch(r"[0-9A-Za-z/]+", expiry):
            raise c.err("invalid expiry")
        session = c.clean(r[17])
        if session not in _SESSIONS:
            raise c.err("unknown session")
        c.number(c.clean(r[8]).removesuffix("%"), "change_pct")  # validated, not stored
        volume = c.integer(r[9], "volume")
        row: Row = {
            "trade_date": day,
            "contract": contract,
            "expiry": expiry,
            "session": session,
            "open": c.number(r[3], "open"),
            "high": c.number(r[4], "high"),
            "low": c.number(r[5], "low"),
            "close": c.number(r[6], "close"),
            "change": c.number(r[7], "change"),
            "volume": volume,
            "settle": c.number(r[10], "settle"),
            "open_interest": c.integer(r[11], "open_interest"),
            "best_bid": c.number(r[12], "best_bid"),
            "best_ask": c.number(r[13], "best_ask"),
            "hist_high": c.number(r[14], "hist_high"),
            "hist_low": c.number(r[15], "hist_low"),
            "halted": _halted(r[16]),
            "spread_volume": c.integer(r[18], "spread_volume"),
        }
        key = (day, contract, expiry, session)
        if key in seen:
            raise c.err("duplicate row key")
        seen.add(key)
        out.append(row)
    return tuple(out)


def parse_fut_daily(
    body: bytes, *, start: str | None = None, end: str | None = None
) -> ParseResult:
    """Daily futures download (Big5 CSV). A header-only file is an empty (holiday) response."""
    text, notice = _taifex_text(body)
    if notice:
        raise c.err("unknown CSV header")
    rows = _fut_rows(text, start, end, None)
    return ParseResult(rows, "ok" if rows else "empty", None)


def parse_fut_year_zip(data: bytes, *, year: int | None = None) -> ParseResult:
    """Yearly futures zip holding exactly one ``YYYY_fut.csv`` member."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise c.err("response is not a zip archive") from None
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) != 1:
            raise c.err("unexpected zip members")
        info = infos[0]
        m = _ZIP_MEMBER.fullmatch(info.filename)
        if not m or (year is not None and int(m[1]) != year):
            raise c.err("unexpected zip member name")
        if info.file_size > _MAX_CSV_BYTES:
            raise c.err("zip member too large")
        body = zf.read(info)
    text = c.decode_big5(body)
    rows = _fut_rows(text, None, None, int(m[1]))
    return ParseResult(rows, "ok" if rows else "empty", None)


def parse_large_trader(
    body: bytes, *, start: str | None = None, end: str | None = None
) -> ParseResult:
    """Large-trader positions (Big5 CSV). The 'no data' notice page is an empty response."""
    text, notice = _taifex_text(body)
    if notice:
        return ParseResult((), "empty", None)
    out: list[Row] = []
    seen: set[tuple[object, ...]] = set()
    for r in _csv_rows(text, LARGE_TRADER_HEADER, _LARGE_TRADER_FOOTERS):
        day = c.slash_date(r[0], "trade_date")
        c.check_range(day, start, end)
        if all(c.clean(x) == "-" for x in r[3:]):
            # Footnote of the file: "-" means there is no weekly-expiry contract after the close.
            continue
        trader_type = c.integer(r[4], "trader_type")
        if trader_type not in (0, 1):
            raise c.err("unknown trader type")
        expiry = c.clean(r[3])
        if not re.fullmatch(r"[0-9A-Za-z/]+", expiry):
            raise c.err("invalid expiry")
        row: Row = {
            "trade_date": day,
            "contract": c.symbol(r[1], "contract"),
            "contract_name": c.clean(r[2]),
            "expiry": expiry,
            "trader_type": trader_type,
            "top5_buy": c.integer(r[5], "top5_buy"),
            "top5_sell": c.integer(r[6], "top5_sell"),
            "top10_buy": c.integer(r[7], "top10_buy"),
            "top10_sell": c.integer(r[8], "top10_sell"),
            "market_oi": c.integer(r[9], "market_oi"),
        }
        key = (day, row["contract"], expiry, trader_type)
        if key in seen:
            raise c.err("duplicate row key")
        seen.add(key)
        out.append(row)
    return ParseResult(tuple(out), "ok" if out else "empty", None)


def contract_codes(title: str) -> list[str]:
    """Contract codes named in a notice title, e.g. ``（代號PSF及PS1）`` gives PSF and PS1."""
    codes: list[str] = []
    for group in _CODE_GROUP.findall(title):
        for token in _CODE_SPLIT.split(group.strip()):
            if not _CODE.fullmatch(token):
                raise c.err("unrecognised contract code in title")
            if token not in codes:
                codes.append(token)
    if "代號" in title and not codes:
        raise c.err("title names no recognisable contract code")
    return codes


def parse_contract_adjust(body: bytes, *, year: int | None = None) -> ParseResult:
    """Contract adjustment notices (HTML list page for one year)."""
    text = c.decode_utf8(body)
    tables = [rows for cls, rows in c.html_tables(text) if "table_c" in cls.split()]
    if len(tables) != 1:
        raise c.err("notice table not found")
    rows = tables[0]
    if not rows or [c.normalize(x) for x in rows[0]] != ADJUST_HEADER:
        raise c.err("unknown notice table header")
    out: list[Row] = []
    seen: set[tuple[str, str]] = set()
    for r in rows[1:]:
        if len(r) != 2:
            raise c.err("notice row width mismatch")
        day = c.slash_date(r[0], "announce_date")
        if year is not None and int(day[:4]) != year:
            raise c.err("row date outside the requested year")
        title = re.sub(r"\s+", " ", c.clean(r[1]))
        if not title:
            raise c.err("empty notice title")
        if (day, title) in seen:
            continue
        seen.add((day, title))
        out.append(
            {
                "announce_date": day,
                "title": title,
                "contract_codes": ",".join(contract_codes(title)),
                "action": "停止交易" if "停止交易" in title else "調整",
            }
        )
    return ParseResult(tuple(out), "ok" if out else "empty", None)
