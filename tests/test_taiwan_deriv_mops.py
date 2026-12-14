from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_taiwan_deriv_support import terms_html, terms_row  # noqa: E402

from quant_research.taiwan.derivatives import mops  # noqa: E402
from quant_research.taiwan.sources import ContractError  # noqa: E402


def test_terms_page_rows_keep_raw_code_and_convert_roc_dates():
    res = mops.parse_warrant_terms(terms_html("twse", [terms_row()]), "twse")
    assert res.state == "ok"
    assert res.rows == (
        {
            "market": "twse",
            "code": "03004Pf",
            "name": "測試元大71售02",
            "issuer": "元大",
            "wtype": "認售",
            "quote_method": "主動報價",
            "list_date": "2017-04-25",
            "exercise_start": "2018-01-24",
            "last_trade_date": "2018-01-22",
            "expiry": "2018-01-24",
            "settle_method": "2",
            "issue_units": 10000,
            "underlying_symbol": "2371",
            "underlying_name": "測試",
            "ratio_latest": 172.0,
            "strike_orig": 11.5,
            "upper_orig": None,
            "lower_orig": None,
            "strike_latest": 11.5,
            "upper_latest": None,
            "lower_latest": None,
        },
    )


def test_terms_tpex_header_uses_its_own_list_date_label():
    html = terms_html("tpex", [terms_row("70009Pb", "112/12/26")])
    res = mops.parse_warrant_terms(html, "tpex")
    assert res.rows[0]["market"] == "tpex" and res.rows[0]["list_date"] == "2023-12-26"
    with pytest.raises(ContractError):
        mops.parse_warrant_terms(html, "twse")  # wrong market header
    with pytest.raises(ValueError):
        mops.parse_warrant_terms(html, "other")


def test_terms_placeholders_become_null():
    row = terms_row(c6="--", c7="", c8="--", c10="--", c13="--", c14=" -- ")
    r = mops.parse_warrant_terms(terms_html("twse", [row]), "twse").rows[0]
    assert r["exercise_start"] is None and r["last_trade_date"] is None and r["expiry"] is None
    assert r["issue_units"] is None and r["ratio_latest"] is None and r["strike_orig"] is None


def test_terms_no_data_notice_is_empty():
    html = "<html><body>查無所需資料!!</body></html>".encode()
    res = mops.parse_warrant_terms(html, "twse")
    assert res.state == "empty" and res.rows == ()


def test_terms_contract_violations():
    good = terms_html("twse", [terms_row()])
    mops.parse_warrant_terms(good, "twse")
    with pytest.raises(ContractError):
        mops.parse_warrant_terms(b"<html><body>too many requests</body></html>", "twse")
    with pytest.raises(ContractError):
        mops.parse_warrant_terms(good.replace("權證類型".encode(), "類型".encode()), "twse")
    with pytest.raises(ContractError):
        mops.parse_warrant_terms(terms_html("twse", [terms_row()[:-1]]), "twse")
    with pytest.raises(ContractError):
        mops.parse_warrant_terms(terms_html("twse", [terms_row(list_date="--")]), "twse")
    with pytest.raises(ContractError):
        mops.parse_warrant_terms(terms_html("twse", [terms_row(c5="106/13/45")]), "twse")
    with pytest.raises(ContractError):
        mops.parse_warrant_terms(terms_html("twse", [terms_row(c10="ten")]), "twse")
    with pytest.raises(ContractError):
        mops.parse_warrant_terms(terms_html("twse", [terms_row(), terms_row()]), "twse")
    with pytest.raises(ContractError):
        mops.parse_warrant_terms(terms_html("twse", [terms_row("03 004")]), "twse")
    with pytest.raises(ContractError):
        mops.parse_warrant_terms(b"\xff\xfe", "twse")


def test_terms_same_code_with_other_list_date_is_a_distinct_row():
    rows = [terms_row("03004P", "106/04/25"), terms_row("03004P", "110/04/25")]
    res = mops.parse_warrant_terms(terms_html("twse", rows), "twse")
    assert [r["list_date"] for r in res.rows] == ["2017-04-25", "2021-04-25"]


def test_pager_info():
    assert mops.page_info(terms_html("twse", [], "&nbsp;&nbsp;2/48&nbsp;&nbsp;")) == (2, 48)
    assert mops.page_info(terms_html("twse", [], None)) is None
    with pytest.raises(ContractError):
        mops.page_info(terms_html("twse", [], "&nbsp;&nbsp;5/2&nbsp;&nbsp;"))


def test_pager_one_of_zero_is_a_single_page_only_with_the_terms_table():
    zero = "&nbsp;&nbsp;1/0&nbsp;&nbsp;"
    body = terms_html("tpex", [terms_row(), terms_row("03005P")], zero)
    assert mops.page_info(body) == (1, 1)
    assert [r["code"] for r in mops.parse_warrant_terms(body, "tpex").rows] == ["03004Pf", "03005P"]
    no_table = f"<html><body>{zero}查無所需資料</body></html>".encode()
    with pytest.raises(ContractError, match="invalid pager"):
        mops.page_info(no_table)
    other = (
        b"<html><body>" + zero.encode() + b"<table class='hasBorder'><tr><th>x</th></tr></table>"
    )
    with pytest.raises(ContractError, match="invalid pager"):
        mops.page_info(other)
    for bad in ("2/1", "0/0", "2/0", "0/1"):
        with pytest.raises(ContractError, match="invalid pager"):
            mops.page_info(terms_html("twse", [terms_row()], f"&nbsp;&nbsp;{bad}&nbsp;&nbsp;"))


def test_pager_beyond_total_is_accepted_only_on_request():
    last = terms_html("twse", [terms_row()], "&nbsp;&nbsp;16/15&nbsp;&nbsp;")
    assert mops.page_info(last, beyond_total=True) == (16, 15)
    with pytest.raises(ContractError, match="invalid pager"):
        mops.page_info(last)
    with pytest.raises(ContractError, match="invalid pager"):
        mops.page_info(terms_html("twse", [], "&nbsp;&nbsp;0/15&nbsp;&nbsp;"), beyond_total=True)
    assert mops.has_no_data_text("<html><body>查無所需資料</body></html>".encode())
    assert not mops.has_no_data_text(terms_html("twse", [], None))
