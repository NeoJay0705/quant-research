"""Shared helpers for the derivatives parsers: values, dates, HTML tables, results.

Every contract violation raises ``sources.ContractError`` (fail closed).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser

from ..sources import ContractError

PLACEHOLDERS = frozenset({"", "-", "--", "---"})
_INT = re.compile(r"[+-]?\d+")
_NUM = re.compile(r"[+-]?\d+(?:\.\d+)?")
_SYMBOL = re.compile(r"[0-9A-Za-z]+", re.ASCII)
_YMD_SLASH = re.compile(r"(\d{4})/(\d{2})/(\d{2})")
_ROC_SLASH = re.compile(r"(\d{2,3})/(\d{2})/(\d{2})")

Row = dict[str, object]


@dataclass(frozen=True)
class ParseResult:
    """Rows of one response. ``state`` is ``ok`` or ``empty`` (a valid response without rows)."""

    rows: tuple[Row, ...]
    state: str = "ok"
    data_date: str | None = None


def err(message: str) -> ContractError:
    return ContractError(message)


def clean(text: object) -> str:
    """Strip padding, including full-width spaces."""
    return str(text).replace("\u3000", " ").strip()


def integer(text: object, field: str) -> int | None:
    s = clean(text).replace(",", "")
    if s in PLACEHOLDERS:
        return None
    if not _INT.fullmatch(s):
        raise err(f"invalid integer in {field}")
    return int(s)


def number(text: object, field: str) -> float | None:
    s = clean(text).replace(",", "")
    if s in PLACEHOLDERS:
        return None
    if not _NUM.fullmatch(s):
        raise err(f"invalid number in {field}")
    return float(s)


def price(text: object, field: str, volume: int | None) -> float | None:
    """Price; a zero price without volume (or with unknown volume) is a missing price."""
    value = number(text, field)
    if value == 0 and not volume:
        return None
    return value


def symbol(text: object, field: str = "symbol") -> str:
    s = clean(text)
    if not _SYMBOL.fullmatch(s):
        raise err(f"invalid {field}")
    return s


def slash_date(text: object, field: str = "date") -> str:
    """``YYYY/MM/DD`` to ISO."""
    m = _YMD_SLASH.fullmatch(clean(text))
    if not m:
        raise err(f"invalid {field}")
    return _iso(int(m[1]), int(m[2]), int(m[3]), field)


def roc_date(text: object, field: str = "date") -> str:
    """ROC ``YYY/MM/DD`` to ISO."""
    m = _ROC_SLASH.fullmatch(clean(text))
    if not m:
        raise err(f"invalid {field}")
    return _iso(int(m[1]) + 1911, int(m[2]), int(m[3]), field)


def compact_date(text: object, field: str = "date") -> str:
    """``YYYYMMDD`` to ISO."""
    s = str(text)
    if not re.fullmatch(r"\d{8}", s):
        raise err(f"invalid {field}")
    return _iso(int(s[:4]), int(s[4:6]), int(s[6:]), field)


def _iso(y: int, m: int, d: int, field: str) -> str:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        raise err(f"invalid {field}") from None


def check_iso(value: str, name: str) -> str:
    """Validate a caller-supplied ISO date argument."""
    try:
        if isinstance(value, str) and date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise ValueError(f"{name} must be valid YYYY-MM-DD")


def decode_big5(body: bytes) -> str:
    for codec in ("big5", "big5hkscs"):
        try:
            return body.decode(codec)
        except UnicodeDecodeError:
            continue
    raise err("unsupported text encoding")


def decode_utf8(body: bytes) -> str:
    try:
        return body.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise err("unsupported text encoding") from None


def normalize(text: str) -> str:
    """Header comparison form: no whitespace at all."""
    return re.sub(r"\s+", "", text)


def check_range(day: str, start: str | None, end: str | None) -> None:
    if (start is not None and day < start) or (end is not None and day > end):
        raise err("row date outside the requested range")


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[tuple[str, list[list[str]]]] = []  # (class, rows)
        self._stack: list[tuple[str, list[list[str]]]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def _end_cell(self) -> None:
        if self._cell is not None and self._row is not None:
            self._row.append("".join(self._cell))
        self._cell = None

    def _end_row(self) -> None:
        self._end_cell()
        if self._row is not None and self._stack:
            self._stack[-1][1].append(self._row)
        self._row = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._end_row()
            self._stack.append((dict(attrs).get("class") or "", []))
        elif not self._stack:
            return
        elif tag == "tr":
            self._end_row()
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._end_cell()
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if not self._stack:
            return
        if tag == "table":
            self._end_row()
            self.tables.append(self._stack.pop())
        elif tag == "tr":
            self._end_row()
        elif tag in ("td", "th"):
            self._end_cell()

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def html_tables(text: str) -> list[tuple[str, list[list[str]]]]:
    """All tables of an HTML page as ``(css class, rows of cell texts)``."""
    parser = _TableParser()
    parser.feed(text)
    parser.close()
    return parser.tables
