"""Shared helpers for the flows-lane tests: fake transport and clock, synthetic calendar cache."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from quant_research.research import cache as research_cache
from quant_research.taiwan.official_workflow import OfficialWorkflow

FIXTURES = Path(__file__).parent / "fixtures" / "flows"
EMPTY_STAT = "很抱歉，沒有符合條件的資料!"
# url fragment -> (fixture name, dataset)
ENDPOINTS = {
    "/fund/T86": ("twse_t86", "T86"),
    "/marginTrading/MI_MARGN": ("twse_margn", "MI_MARGN"),
    "/insti/dailyTrade": ("tpex_insti_old", "instiDailyTrade"),
    "/margin/balance": ("tpex_margin", "marginBalance"),
}
SESSIONS = {
    "twse": ["2018-01-02", "2018-01-03", "2018-01-04"],
    "tpex": ["2018-01-02", "2018-01-03", "2018-01-04", "2018-01-05"],
}


def flow_body(name: str, day: str) -> bytes:
    """A T1 fixture re-dated to ``day`` (YYYY-MM-DD)."""
    text = (FIXTURES / f"{name}.json").read_text()
    roc = f"{int(day[:4]) - 1911}/{day[5:7]}/{day[8:10]}"
    return text.replace("20180102", day.replace("-", "")).replace("107/01/02", roc).encode()


class Net:
    """Fake transport with a fake clock; records (clock time, host, dataset, date)."""

    def __init__(self) -> None:
        self.clock = datetime(2024, 1, 5, tzinfo=UTC)
        self.calls: list[tuple[datetime, str, str, str]] = []
        self.status: dict[str, int] = {}  # host -> forced HTTP status
        self.empty: set[tuple[str, str]] = set()  # (dataset, day) answered with an empty report
        self.after_calls: tuple[int, object] | None = None  # (n, callback) after n calls

    def now(self) -> datetime:
        return self.clock

    def sleep(self, seconds: float) -> None:
        self.clock += timedelta(seconds=seconds)

    def __call__(self, url, headers, timeout, max_bytes):
        parsed = urlparse(url)
        host = "twse" if "twse" in parsed.netloc else "tpex"
        raw = parse_qs(parsed.query)["date"][0].replace("/", "")
        day = f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
        name, dataset = next(v for k, v in ENDPOINTS.items() if k in parsed.path)
        self.calls.append((self.clock, host, dataset, day))
        if self.after_calls and len(self.calls) == self.after_calls[0]:
            self.after_calls[1]()  # type: ignore[operator]
        if host in self.status:
            return self.status[host], b"refused"
        if (dataset, day) in self.empty:
            if host == "twse":
                return 200, json.dumps({"stat": EMPTY_STAT}, ensure_ascii=False).encode()
            return 200, json.dumps({"stat": "ok", "tables": [{}]}).encode()
        return 200, flow_body(name, day)

    def workflow(self, root) -> OfficialWorkflow:
        return OfficialWorkflow(root, transport=self, now=self.now, sleep=self.sleep)


def no_network(url, headers, timeout, max_bytes):
    raise AssertionError("network access is forbidden")


def make_cache(path: Path, sessions: dict[str, list[str]] | None = None) -> Path:
    """Synthetic research cache (only meta/markets/sessions) covering 2018-01-02..2018-01-31."""
    db = sqlite3.connect(path)
    try:
        for statement in research_cache._SCHEMA:
            db.execute(statement)
        db.execute(
            "INSERT INTO meta VALUES('schema_version',?),('adjustment_rule',?)",
            (research_cache.SCHEMA_VERSION, research_cache.ADJUSTMENT_RULE),
        )
        for market, days in (sessions or SESSIONS).items():
            db.execute(
                "INSERT INTO markets VALUES(?,?,?,?,?,?)",
                (market, "2018-01-02", "2018-01-31", "{}", "", "[]"),
            )
            db.executemany("INSERT INTO sessions VALUES(?,?)", ((market, d) for d in days))
        db.commit()
    finally:
        db.close()
    return path
