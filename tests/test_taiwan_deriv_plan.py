from __future__ import annotations

import io
import urllib.error
import urllib.request
from datetime import date, datetime

import pytest

from quant_research.taiwan.derivatives import endpoints, plan
from quant_research.taiwan.derivatives.endpoints import (
    AllowlistError,
    HttpRequest,
    build_request,
    check_request,
)

TODAY = date(2026, 2, 10)


def run_plan(start, end, datasets, twse=(), tpex=(), today=TODAY):
    return plan.plan(start, end, datasets, {"twse": list(twse), "tpex": list(tpex)}, today)


def queries(units, endpoint=None):
    return [dict(u.query) for u in units if endpoint is None or u.endpoint == endpoint]


def test_d1_yearly_and_monthly_split_with_current_year():
    twse = ["2024-12-30", "2025-01-02", "2025-06-03", "2026-01-05", "2026-02-02"]
    units = run_plan("2024-12-01", "2026-02-09", ["D1"], twse=twse)
    # 2025 is a whole calendar year inside the range and earlier than the current year
    yearly = [u for u in units if u.endpoint == "taifex_fut_year"]
    assert [u.query["his_year"] for u in yearly] == ["2025"]
    assert yearly[0].request().body == b"down_type=2&his_year=2025"
    monthly = queries(units, "taifex_fut_range")
    # one request per month with a trading day outside the yearly years, clipped to the range
    assert [(q["queryStartDate"], q["queryEndDate"]) for q in monthly] == [
        ("2024/12/01", "2024/12/31"),
        ("2026/01/01", "2026/01/31"),
        ("2026/02/01", "2026/02/09"),
    ]
    assert units[1].request().body == (
        b"down_type=1&commodity_id=all&commodity_id2=&queryStartDate=2024/12/01"
        b"&queryEndDate=2024/12/31"
    )


def test_d1_current_year_is_never_yearly_and_partial_years_are_monthly():
    twse = ["2025-03-03", "2025-04-01", "2025-12-31", "2026-01-02"]
    # 2025 not fully inside [2025-02-01, ...]: monthly only
    units = run_plan("2025-02-01", "2026-02-09", ["D1"], twse=twse)
    assert not [u for u in units if u.endpoint == "taifex_fut_year"]
    assert [q["queryStartDate"] for q in queries(units)] == [
        "2025/03/01",
        "2025/04/01",
        "2025/12/01",
        "2026/01/01",
    ]
    # current year fully covered by the data range but not complete: only monthly requests
    today = date(2026, 12, 31)
    units = run_plan("2026-01-01", "2026-12-30", ["D1"], twse=["2026-05-04"], today=today)
    assert [u.endpoint for u in units] == ["taifex_fut_range"]
    assert queries(units)[0]["queryEndDate"] == "2026/05/31"
    # a clipped first month
    units = run_plan("2025-03-10", "2025-03-20", ["D1"], twse=["2025-03-12"])
    assert queries(units)[0]["queryStartDate"] == "2025/03/10"
    assert queries(units)[0]["queryEndDate"] == "2025/03/20"


def test_d2_quarters_are_clipped():
    units = run_plan("2025-02-10", "2025-08-20", ["D2"])
    assert [(q["queryStartDate"], q["queryEndDate"]) for q in queries(units)] == [
        ("2025/02/10", "2025/03/31"),
        ("2025/04/01", "2025/06/30"),
        ("2025/07/01", "2025/08/20"),
    ]
    assert units[0].request().body == b"queryStartDate=2025/02/10&queryEndDate=2025/03/31"


def test_d3_notice_years():
    units = run_plan("2018-01-02", "2025-12-02", ["D3"])
    assert [u.query["query_year"] for u in units] == ["2024", "2025"]
    assert units[0].request().body == b"query_year=2024"


def test_daily_units_and_odd_lot_start():
    days = ["2020-10-22", "2020-10-23", "2020-10-26", "2020-10-27"]
    units = run_plan("2020-10-20", "2020-10-30", ["D4", "D5", "D7", "D8"], twse=days, tpex=days)
    by = {d: [u for u in units if u.dataset == d] for d in ("D4", "D5", "D7", "D8")}
    assert len(by["D4"]) == len(by["D5"]) == 4
    assert [u.meta["date"] for u in by["D7"]] == ["2020-10-26", "2020-10-27"]
    assert [u.meta["date"] for u in by["D8"]] == ["2020-10-26", "2020-10-27"]
    assert by["D4"][0].request().url == (
        "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date=20201022&type=ALL&response=json"
    )
    assert by["D5"][0].request().url == (
        "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date=2020/10/22&id=EW"
        "&response=json"
    )
    assert by["D7"][0].request().url.endswith("/TWTC7U?date=20201026&response=json")
    assert by["D8"][0].request().url.endswith("/oddQuote?date=2020/10/26&response=json")
    # trading days outside [start, end] are ignored
    units = run_plan("2020-10-26", "2020-10-26", ["D4"], twse=days)
    assert [u.meta["date"] for u in units] == ["2020-10-26"]


def test_d6_months_and_listed_units():
    units = run_plan("2025-11-10", "2026-01-04", ["D6"], today=date(2026, 1, 5))
    assert len(units) == 8
    expired = [u for u in units if u.endpoint == "mops_expired"]
    assert [(u.query["r"], u.query["start_date"]) for u in expired] == [
        ("1", "11411"),
        ("1", "11412"),
        ("1", "11501"),
        ("2", "11411"),
        ("2", "11412"),
        ("2", "11501"),
    ]
    assert all(u.query["start_date"] == u.query["end_date"] for u in expired)
    assert expired[0].request().body == (
        b"encodeURIComponent=1&step=1&firstin=ture&off=1&r=1&rc=0&start_date=11411&end_date=11411"
    )
    listed = [u for u in units if u.endpoint == "mops_listed"]
    assert [u.query["r"] for u in listed] == ["1", "2"]
    assert listed[1].request().body == b"encodeURIComponent=1&step=1&firstin=ture&off=1&r=2&rc=1"
    page = plan.page_unit(expired[0], 3, 5)
    assert page.request().body == (
        b"encodeURIComponent=1&step=1&firstin=1&off=1&isShowForm=1&r=1&rc=0&start_date=11411"
        b"&end_date=11411&pageno=3&pagesize="
    )
    assert plan.page_unit(listed[0], 2, 2).request().body == (
        b"encodeURIComponent=1&step=1&firstin=1&off=1&isShowForm=1&r=1&rc=1&pageno=2&pagesize="
    )
    # expiry months start at the beginning of the range, never before 2018-01
    first = run_plan("2018-01-01", "2018-02-28", ["D6"])
    assert first[0].query["start_date"] == "10701"


def test_window_rules_and_dataset_names():
    for start, end in (
        ("2025-01-02", "2026-02-10"),  # end is today
        ("2025-01-02", "2026-03-01"),  # end after today
        ("2017-12-29", "2025-01-02"),  # before 2018
        ("2025-02-01", "2025-01-02"),  # start after end
        ("2025-13-01", "2025-12-01"),
    ):
        with pytest.raises(ValueError):
            run_plan(start, end, ["D2"])
    late = datetime.fromisoformat("2026-02-09T17:00:00+00:00")
    assert plan.taipei_today(late) == date(2026, 2, 10)
    assert plan.parse_datasets("d4, D1") == ("D1", "D4")
    assert plan.parse_datasets(None) == plan.DATASETS
    for bad in ("", "D9", "D1,X"):
        with pytest.raises(ValueError):
            plan.parse_datasets(bad)


# -- allowlist ---------------------------------------------------------------------------------


def test_allowlist_table_lists_every_endpoint():
    names = {row[0] for row in endpoints.allowlist_table()}
    assert len(names) == 11
    assert {r[2] for r in endpoints.allowlist_table()} >= {
        "https://www.taifex.com.tw/cht/3/futDataDown",
        "https://mopsov.twse.com.tw/mops/web/ajax_t90sb01",
    }


def test_requests_outside_the_allowlist_are_refused():
    ok = build_request("twse_oddlot", {"date": "20251201", "response": "json"})
    assert check_request(ok).name == "twse_oddlot"
    for name, params in (
        ("unknown", {}),
        ("twse_oddlot", {"date": "20251201", "response": "json", "extra": "1"}),
        ("twse_oddlot", {"date": "20251201"}),
        ("twse_oddlot", {"date": "2025-12-01", "response": "json"}),
        ("twse_quotes", {"date": "20251201", "type": "ALLBUT0999", "response": "json"}),
        ("taifex_adjust", {"query_year": "2025; drop"}),
        ("mops_page", {"encodeURIComponent": "1"}),
    ):
        with pytest.raises(AllowlistError):
            build_request(name, params)
    for request in (
        HttpRequest(
            "GET", "https://example.com/rwd/zh/afterTrading/TWTC7U?date=20251201&response=json"
        ),
        HttpRequest(
            "GET", "http://www.twse.com.tw/rwd/zh/afterTrading/TWTC7U?date=20251201&response=json"
        ),
        HttpRequest(
            "GET", "https://www.twse.com.tw/rwd/zh/afterTrading/OTHER?date=20251201&response=json"
        ),
        HttpRequest(
            "GET",
            "https://www.twse.com.tw/rwd/zh/afterTrading/TWTC7U?date=20251201&response=json&x=1",
        ),
        HttpRequest(
            "POST",
            "https://www.twse.com.tw/rwd/zh/afterTrading/TWTC7U",
            b"date=20251201&response=json",
        ),
        HttpRequest(
            "POST", "https://www.taifex.com.tw/cht/3/futDataDown", b"down_type=3&his_year=2025"
        ),
        HttpRequest(
            "POST", "https://www.taifex.com.tw/cht/3/futDataDown?x=1", b"down_type=2&his_year=2025"
        ),
        HttpRequest(
            "POST",
            "https://www.taifex.com.tw/cht/3/futDataDown",
            b"down_type=2&his_year=2025&his_year=2024",
        ),
        HttpRequest("POST", "https://www.taifex.com.tw/cht/3/futDataDown", b"down_type"),
    ):
        with pytest.raises(AllowlistError):
            check_request(request)
    # the transport checks the allowlist before it touches the network
    with pytest.raises(AllowlistError):
        endpoints.urllib_transport(HttpRequest("GET", "https://example.com/"), 1.0, 10)


class _FakeResponse:
    def __init__(self, status, body):
        self.status = status
        self._body = io.BytesIO(body)

    def read(self, n):
        return self._body.read(n)

    def close(self):
        pass


def test_urllib_transport_headers_post_and_redirects(monkeypatch):
    seen = {}

    class Opener:
        def __init__(self, outcome):
            self.outcome = outcome

        def open(self, req, timeout):
            seen["req"], seen["timeout"] = req, timeout
            if isinstance(self.outcome, Exception):
                raise self.outcome
            return self.outcome

    outcome = _FakeResponse(200, b"payload")
    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: Opener(outcome))
    request = build_request("taifex_adjust", {"query_year": "2025"})
    assert endpoints.urllib_transport(request, 5.0, 100) == endpoints.Response(200, b"payload")
    req = seen["req"]
    assert req.get_method() == "POST" and req.data == b"query_year=2025"
    assert req.get_header("User-agent") == "Mozilla/5.0"
    assert req.get_header("Content-type") == endpoints.FORM_TYPE
    # a 3xx answer is returned as an error status, never followed
    redirect = urllib.error.HTTPError("u", 302, "Found", {}, io.BytesIO(b""))  # type: ignore[arg-type]
    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: Opener(redirect))
    assert endpoints.urllib_transport(request, 5.0, 100).status == 302
    handler = endpoints._NoRedirect()
    assert handler.redirect_request(None, None, 302, "Found", None, "https://x/") is None
    # transport failures keep only the exception class
    boom = Opener(OSError("secret detail"))
    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: boom)
    with pytest.raises(endpoints.TransportError, match="^OSError$"):
        endpoints.urllib_transport(request, 5.0, 100)
    big = _FakeResponse(200, b"x" * 50)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: Opener(big))
    with pytest.raises(endpoints.TransportError, match="ResponseTooLarge"):
        endpoints.urllib_transport(request, 5.0, 10)
