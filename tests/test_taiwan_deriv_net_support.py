"""Fake transport and per-thread virtual clock for the derivatives downloader tests."""

from __future__ import annotations

import sqlite3
import threading
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from test_taiwan_deriv_support import (
    adjust_html,
    fut_csv,
    fut_zip,
    lt_csv,
    mi_row,
    odd_quote_doc,
    odd_quote_row,
    terms_html,
    terms_row,
    tpex_doc,
    tpex_warrant_row,
    twse_warrant_doc,
    twtc7u_doc,
    twtc7u_row,
)

from quant_research.taiwan.derivatives import exchange, store
from quant_research.taiwan.derivatives.endpoints import HttpRequest, Response, check_request
from quant_research.taiwan.derivatives.runner import Runner

DAY_ROW = (
    "2025/12/01,ZFF,202512  ,2230.4,2245,2220.2,2229.8,-7.4,-0.33%,229,2228.4,304,"
    "2229,2232.8,2254,2089.8,,一般,,"
)
LT_ROW = "2025/12/01,CA     ,南亞期貨                      ,202512  ,0,1400,7155,2183,8208,10024"
DAYS = ["2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05"]
SESSIONS = {"twse": DAYS[:2], "tpex": DAYS[:2]}


def iso_of(text: str) -> str:
    """``YYYYMMDD`` or ``YYYY/MM/DD`` to ISO."""
    d = text.replace("/", "")
    return f"{d[:4]}-{d[4:6]}-{d[6:]}"


class FakeNet:
    """Fake transport. Each thread has its own virtual time, advanced only by ``sleep``."""

    def __init__(self, today: str = "2026-01-05") -> None:
        self.base = datetime.fromisoformat(today).replace(tzinfo=UTC)
        self.local = threading.local()
        self.lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []
        self.script: dict[str, deque[Response | Exception]] = defaultdict(deque)
        self.pages: dict[tuple[str, str], int] = {}  # (r, month) -> pager total
        self.empty_days: set[str] = set()
        self.fail_mops_pages: set[str] = set()
        self.mops_rows: dict[tuple[str, str], int] = {}  # (r, month) -> number of rows served

    # clock ----------------------------------------------------------------------------------
    def _t(self) -> float:
        return float(getattr(self.local, "t", 0.0))

    def clock(self) -> float:
        return self._t()

    def sleep(self, seconds: float) -> None:
        self.local.t = self._t() + seconds

    def now(self) -> datetime:
        return self.base + timedelta(seconds=self._t())

    # transport ------------------------------------------------------------------------------
    def __call__(self, request: HttpRequest, timeout: float, max_bytes: int) -> Response:
        endpoint = check_request(request)
        raw = urlsplit(request.url).query if request.method == "GET" else request.body
        text = raw if isinstance(raw, str) else (raw or b"").decode()
        params = dict(parse_qsl(text, keep_blank_values=True))
        with self.lock:
            self.calls.append(
                {
                    "t": self._t(),
                    "host": endpoint.host,
                    "endpoint": endpoint.name,
                    "params": params,
                    "thread": threading.get_ident(),
                }
            )
            queued = self.script[endpoint.host]
            scripted = queued.popleft() if queued else None
        if endpoint.name == "mops_page" and params["pageno"] in self.fail_mops_pages:
            return Response(520, b"origin error")
        if isinstance(scripted, Exception):
            raise scripted
        if scripted is not None:
            return scripted
        return Response(200, self.body(endpoint.name, params))

    def of(self, endpoint: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["endpoint"] == endpoint]

    def times(self, host: str) -> list[float]:
        return [c["t"] for c in self.calls if c["host"] == host]

    # default responses ----------------------------------------------------------------------
    def body(self, name: str, p: dict[str, str]) -> bytes:
        if name == "taifex_fut_range":
            return fut_csv(DAY_ROW.replace("2025/12/01", p["queryStartDate"]))
        if name == "taifex_fut_year":
            year = p["his_year"]
            line = DAY_ROW.replace("2025/12/01", f"{year}/03/05")
            return fut_zip(fut_csv(line), name=f"{year}_fut.csv")
        if name == "taifex_large_trader":
            return lt_csv(LT_ROW.replace("2025/12/01", p["queryStartDate"]))
        if name == "taifex_adjust":
            year = p["query_year"]
            return adjust_html((f"{year}/01/05", "公告力成期貨（代號PSF及PS1）契約調整事宜。"))
        day = iso_of(p["date"]) if "date" in p else ""
        compact = day.replace("-", "")
        roc = f"{int(day[:4]) - 1911}/{day[5:7]}/{day[8:]}" if day else ""
        if name == "twse_quotes":
            code = "030001" if day not in self.empty_days else "2330"
            return twse_warrant_doc([mi_row(code)], date=compact)
        if name == "tpex_quotes":
            fields = exchange.TPEX_WARRANT_HEADERS_VOLUMES[0]
            return tpex_doc(fields, [tpex_warrant_row("700001")], date=compact, roc=roc)
        if name == "twse_oddlot":
            return twtc7u_doc([twtc7u_row("0050")], date=compact)
        if name == "tpex_oddlot":
            return odd_quote_doc([odd_quote_row("0050")], date=compact)
        return self.mops_body(p)

    def mops_body(self, p: dict[str, str]) -> bytes:
        market = "twse" if p["r"] == "1" else "tpex"
        month = p.get("start_date", "listed")
        page = int(p.get("pageno", "1"))
        total = self.pages.get((p["r"], month), 1)
        if (p["r"], month) in self.mops_rows:
            n = min(1000, self.mops_rows[(p["r"], month)] - (page - 1) * 1000)
            if n <= 0:
                return "<html><body>查無所需資料</body></html>".encode()
            codes = [f"W{p['r']}{p['rc']}{page:03d}{i:04d}" for i in range(n)]
            pager = f"&nbsp;&nbsp;{page}/{total}&nbsp;&nbsp;"
            return terms_html(market, [terms_row(code) for code in codes], pager=pager)
        code = f"W{p['r']}{p['rc']}{page}{month[-4:]}"
        pager = f"&nbsp;&nbsp;{page}/{total}&nbsp;&nbsp;"
        return terms_html(market, [terms_row(code)], pager=pager)

    # runner ---------------------------------------------------------------------------------
    def runner(self, root: Path, **kwargs: Any) -> Runner:
        return Runner(
            root, transport=self, clock=self.clock, sleep=self.sleep, now=self.now, **kwargs
        )


def no_network(request: HttpRequest, timeout: float, max_bytes: int) -> Response:
    raise AssertionError("network access is forbidden")


def init_root(tmp_path: Path) -> Path:
    return store.init_root(tmp_path / "deriv")


def audit_rows(root: Path, sql: str = "SELECT * FROM requests ORDER BY request_id") -> list[Any]:
    db = sqlite3.connect(root / "audit.sqlite3")
    db.row_factory = sqlite3.Row
    try:
        return db.execute(sql).fetchall()
    finally:
        db.close()


def table_rows(root: Path, table: str) -> list[Any]:
    db = sqlite3.connect(root / "derivatives.sqlite3")
    db.row_factory = sqlite3.Row
    try:
        return db.execute(f"SELECT * FROM {table}").fetchall()
    finally:
        db.close()
