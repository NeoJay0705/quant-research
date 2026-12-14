from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_taiwan_deriv_support import (  # noqa: E402
    FUT_HEADER,
    LT_HEADER,
    adjust_html,
    big5,
    fut_csv,
    fut_zip,
    lt_csv,
)

from quant_research.taiwan.derivatives import taifex  # noqa: E402
from quant_research.taiwan.sources import ContractError  # noqa: E402

DAY = (
    "2025/12/01,ZFF,202512  ,2230.4,2245,2220.2,2229.8,-7.4,-0.33%,229,2228.4,304,"
    "2229,2232.8,2254,2089.8,,一般,,"
)
AFTER = (
    "2025/12/01,ZFF,202512  ,2236.8,2238.6,2236.8,2238.4,1.2,0.05%,23,-,-,"
    "2237.4,2239,2254,2089.8,,盤後,,"
)
IDLE = "2025/12/01,TXF,202601  ,-,-,-,-,-,-,0,2221,0,-,-,-,-,*,一般,,"


def test_fut_daily_normal_rows_and_big5_decoding():
    res = taifex.parse_fut_daily(fut_csv(DAY, AFTER), start="2025-12-01", end="2025-12-01")
    assert res.state == "ok"
    first, second = res.rows
    assert first == {
        "trade_date": "2025-12-01",
        "contract": "ZFF",
        "expiry": "202512",
        "session": "一般",
        "open": 2230.4,
        "high": 2245.0,
        "low": 2220.2,
        "close": 2229.8,
        "change": -7.4,
        "volume": 229,
        "settle": 2228.4,
        "open_interest": 304,
        "best_bid": 2229.0,
        "best_ask": 2232.8,
        "hist_high": 2254.0,
        "hist_low": 2089.8,
        "halted": 0,
        "spread_volume": None,
    }
    assert second["session"] == "盤後"
    assert second["settle"] is None and second["open_interest"] is None  # '-' placeholders


def test_fut_daily_placeholders_flags_and_spread_rows():
    spread = "2025/12/01,TXF,202512/202601,-,-,-,-,-,-,,-,-,-,-,-,-,,一般,12,"
    res = taifex.parse_fut_daily(fut_csv(IDLE, spread))
    idle, spr = res.rows
    assert idle["open"] is None and idle["close"] is None and idle["change"] is None
    assert idle["volume"] == 0 and idle["halted"] == 1 and idle["settle"] == 2221.0
    assert spr["expiry"] == "202512/202601" and spr["volume"] is None
    assert spr["spread_volume"] == 12


def test_fut_daily_tolerates_dos_eof_marker_and_blank_lines():
    body = fut_csv(DAY, "", tail="\x1a")
    assert len(taifex.parse_fut_daily(body).rows) == 1


def test_fut_daily_header_only_is_empty_response():
    res = taifex.parse_fut_daily(fut_csv())
    assert res.state == "empty" and res.rows == ()


@pytest.mark.parametrize(
    "header",
    [
        FUT_HEADER.replace("契約", "商品"),
        FUT_HEADER.rsplit(",", 1)[0],  # column removed
        FUT_HEADER + ",新欄位",
        "",
    ],
)
def test_fut_daily_changed_header_fails_closed(header):
    with pytest.raises(ContractError):
        taifex.parse_fut_daily(fut_csv(DAY, header=header))


def test_fut_daily_other_bad_inputs_fail_closed():
    for body in (
        b"<html><body>error</body></html>",
        b"",
        fut_csv(DAY, DAY),  # duplicate key
        fut_csv(DAY.replace("一般", "夜盤")),  # unknown session
        fut_csv(DAY.replace(",229,", ",abc,")),  # bad number
        fut_csv(DAY.replace(",,一般", ",?,一般")),  # bad halt flag
        fut_csv(DAY.replace("2025/12/01", "2025/13/01")),  # bad date
        fut_csv(DAY.rsplit(",", 3)[0]),  # row too short
    ):
        with pytest.raises(ContractError):
            taifex.parse_fut_daily(body)
    with pytest.raises(ContractError):
        taifex.parse_fut_daily(fut_csv(DAY), start="2025-12-02")


def test_fut_year_zip_reads_single_member():
    line = DAY.replace("2025/12/01", "2021/03/05")
    res = taifex.parse_fut_year_zip(fut_zip(fut_csv(line)), year=2021)
    assert [r["trade_date"] for r in res.rows] == ["2021-03-05"]


def test_fut_year_zip_rejects_wrong_member_year_and_non_zip():
    line = DAY.replace("2025/12/01", "2021/03/05")
    with pytest.raises(ContractError):
        taifex.parse_fut_year_zip(fut_zip(fut_csv(line), name="2021_other.csv"))
    with pytest.raises(ContractError):
        taifex.parse_fut_year_zip(fut_zip(fut_csv(line)), year=2022)
    with pytest.raises(ContractError):
        taifex.parse_fut_year_zip(fut_zip(fut_csv(DAY)))  # row dated outside the member year
    with pytest.raises(ContractError):
        taifex.parse_fut_year_zip(b"not a zip")


LT_ROWS = (
    "2025/12/01,CA     ,南亞期貨                      ,202512  ,0,1400,7155,2183,8208,10024",
    "2025/12/01,CA     ,南亞期貨                      ,202512  ,1,420,-,569,8050,10024",
    "2025/12/01,TX     ,臺股期貨                      ,666666  ,0,1,2,3,4,5",
)


def test_large_trader_normal_with_footer_notes():
    res = taifex.parse_large_trader(lt_csv(*LT_ROWS))
    assert res.state == "ok" and len(res.rows) == 3
    assert res.rows[0] == {
        "trade_date": "2025-12-01",
        "contract": "CA",
        "contract_name": "南亞期貨",
        "expiry": "202512",
        "trader_type": 0,
        "top5_buy": 1400,
        "top5_sell": 7155,
        "top10_buy": 2183,
        "top10_sell": 8208,
        "market_oi": 10024,
    }
    assert res.rows[1]["top5_sell"] is None  # '-' placeholder
    assert res.rows[2]["contract_name"] == "臺股期貨"


def test_large_trader_placeholder_rows_without_a_weekly_contract_are_skipped():
    placeholder = "2025/12/01,TX     ,臺股期貨(TX+MTX/4+TMF/20),-,-,-,-,-,-,-"
    res = taifex.parse_large_trader(lt_csv(LT_ROWS[0], placeholder, placeholder))
    assert [r["contract"] for r in res.rows] == ["CA"]
    assert taifex.parse_large_trader(lt_csv(placeholder)).state == "empty"
    with pytest.raises(ContractError):  # only a fully dashed row is a placeholder
        taifex.parse_large_trader(lt_csv(placeholder.replace(",-,-,-,-,-,-,-", ",-,-,1,-,-,-,-")))


def test_large_trader_no_data_notice_and_header_only_are_empty():
    notice = (
        '<html><body><script>alert("查無資料");'
        'window.location.replace("largeTraderFutView");</script></body></html>'
    )
    assert taifex.parse_large_trader(notice.encode()).state == "empty"
    assert taifex.parse_large_trader(lt_csv(footer=False)).state == "empty"


def test_large_trader_bad_inputs_fail_closed():
    with pytest.raises(ContractError):
        taifex.parse_large_trader(lt_csv(*LT_ROWS, header=LT_HEADER.replace("日期", "交易日")))
    with pytest.raises(ContractError):
        taifex.parse_large_trader(b"<html><body>maintenance</body></html>")
    with pytest.raises(ContractError):
        taifex.parse_large_trader(lt_csv(LT_ROWS[0].replace(",0,1400", ",2,1400")))
    with pytest.raises(ContractError):
        taifex.parse_large_trader(lt_csv(LT_ROWS[0], LT_ROWS[0]))
    with pytest.raises(ContractError):
        taifex.parse_large_trader(lt_csv(LT_ROWS[0], "unexpected note line"))
    with pytest.raises(ContractError):
        taifex.parse_large_trader(lt_csv(LT_ROWS[0]), end="2025-11-30")


@pytest.mark.parametrize(
    ("title", "codes"),
    [
        ("公告台積電期貨（代號CDF）、小型台積電期貨（代號QFF）契約調整事宜。", ["CDF", "QFF"]),
        ("公告力成期貨（代號PSF及PS1）契約調整事宜。", ["PSF", "PS1"]),
        ("公告群聯期貨（代號NWF）及小型群聯期貨（代號QNF）契約調整事宜。", ["NWF", "QNF"]),
        ("公告某期貨(代號ABC)契約調整事宜。", ["ABC"]),
        ("公告一般性事項。", []),
    ],
)
def test_contract_codes_from_titles(title, codes):
    assert taifex.contract_codes(title) == codes


def test_contract_codes_unrecognised_code_fails_closed():
    with pytest.raises(ContractError):
        taifex.contract_codes("公告某期貨（代號）契約調整事宜。")
    with pytest.raises(ContractError):
        taifex.contract_codes("公告某期貨（代號abc）契約調整事宜。")


def test_contract_adjust_parses_rows_and_actions():
    html = adjust_html(
        ("2025/12/08", "公告力成期貨（代號PSF及PS1）契約調整事宜。"),
        ("2025/11/03", "公告群聯期貨（代號NWF）及小型群聯期貨（代號QNF）停止交易事宜。"),
        ("2025/11/03", "公告群聯期貨（代號NWF）及小型群聯期貨（代號QNF）停止交易事宜。"),
    )
    res = taifex.parse_contract_adjust(html, year=None)
    assert res.rows == (
        {
            "announce_date": "2025-12-08",
            "title": "公告力成期貨（代號PSF及PS1）契約調整事宜。",
            "contract_codes": "PSF,PS1",
            "action": "調整",
        },
        {
            "announce_date": "2025-11-03",
            "title": "公告群聯期貨（代號NWF）及小型群聯期貨（代號QNF）停止交易事宜。",
            "contract_codes": "NWF,QNF",
            "action": "停止交易",
        },
    )


def test_contract_adjust_empty_year_and_bad_inputs():
    assert taifex.parse_contract_adjust(adjust_html()).state == "empty"
    with pytest.raises(ContractError):
        taifex.parse_contract_adjust(adjust_html(header=("日期", "內容")))
    with pytest.raises(ContractError):
        taifex.parse_contract_adjust(b"<html><body>no table</body></html>")
    with pytest.raises(ContractError):
        taifex.parse_contract_adjust(adjust_html(("2025/12/08", "公告（代號AB1）調整")), year=2024)
    with pytest.raises(ContractError):
        taifex.parse_contract_adjust(adjust_html(("2025/12/32", "公告（代號AB1）調整")))
    with pytest.raises(ContractError):
        taifex.parse_contract_adjust(big5("<html>") + b"\xff")  # not UTF-8
