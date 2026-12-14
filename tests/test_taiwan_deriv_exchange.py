from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_taiwan_deriv_support import (  # noqa: E402
    EMPTY_STAT,
    mi_row,
    odd_quote_doc,
    odd_quote_row,
    tpex_doc,
    tpex_warrant_row,
    twse_warrant_doc,
    twtc7u_doc,
    twtc7u_row,
)

from quant_research.taiwan.derivatives import exchange  # noqa: E402
from quant_research.taiwan.sources import ContractError  # noqa: E402

DAY = "2025-12-01"


def test_twse_warrant_keeps_warrants_only():
    rows = [
        mi_row("030001"),  # call, six digits
        mi_row("08999P"),  # put, five digits and a letter
        mi_row("03006X"),  # extendable
        mi_row("2330", name="股票"),
        mi_row("00631L", name="ETF"),
        mi_row("00679B", name="ETF"),
        mi_row("1101"),
        mi_row("0999"),
    ]
    res = exchange.parse_warrant_twse(twse_warrant_doc(rows), DAY)
    assert [r["code"] for r in res.rows] == ["030001", "08999P", "03006X"]
    assert res.state == "ok" and res.data_date == DAY
    assert res.rows[0] == {
        "trade_date": DAY,
        "market": "twse",
        "code": "030001",
        "name": "測試",
        "volume": 1000,
        "trades": 2,
        "amount": 1400,
        "open": 1.4,
        "high": 1.5,
        "low": 1.3,
        "close": 1.45,
        "best_bid": 1.4,
        "best_bid_vol": 25,
        "best_ask": 1.5,
        "best_ask_vol": 10,
    }


def test_twse_warrant_placeholders_and_zero_prices_become_null():
    idle = mi_row("030002", vol="0", c5="--", c6="--", c7="--", c8="--", c11="--", c12="0")
    zero = mi_row("030003", vol="0", c5="0.00", c8="0.00", c13="0.00", c14="0")
    res = exchange.parse_warrant_twse(twse_warrant_doc([idle, zero]), DAY)
    a, b = res.rows
    assert a["volume"] == 0 and a["open"] is None and a["close"] is None
    assert a["best_bid"] is None and a["best_bid_vol"] == 0
    assert b["open"] is None and b["close"] is None and b["best_ask"] is None


def test_twse_warrant_zero_price_with_volume_is_kept():
    row = mi_row("030005", c13="0.00")  # ask volume is 10, so the zero price is kept as given
    res = exchange.parse_warrant_twse(twse_warrant_doc([row]), DAY)
    assert res.rows[0]["best_ask"] == 0.0


def test_twse_warrant_holiday_and_no_warrants_are_empty():
    holiday = json.dumps({"stat": EMPTY_STAT, "type": "ALL"}, ensure_ascii=False).encode()
    assert exchange.parse_warrant_twse(holiday, DAY).state == "empty"
    only_stocks = twse_warrant_doc([mi_row("2330")])
    assert exchange.parse_warrant_twse(only_stocks, DAY).state == "empty"


def test_twse_warrant_contract_violations():
    good = twse_warrant_doc([mi_row("030001")])
    exchange.parse_warrant_twse(good, DAY)
    with pytest.raises(ContractError):
        exchange.parse_warrant_twse(good, "2025-12-02")  # date mismatch
    with pytest.raises(ContractError):
        exchange.parse_warrant_twse(twse_warrant_doc([mi_row("030001")], stat="ERR"), DAY)
    with pytest.raises(ContractError):
        exchange.parse_warrant_twse(b"<html></html>", DAY)
    with pytest.raises(ContractError):
        exchange.parse_warrant_twse(twse_warrant_doc([mi_row("030001"), mi_row("030001")]), DAY)
    with pytest.raises(ContractError):
        exchange.parse_warrant_twse(twse_warrant_doc([mi_row("030001")[:-1]]), DAY)
    with pytest.raises(ContractError):
        exchange.parse_warrant_twse(twse_warrant_doc([mi_row("030001", c5="abc")]), DAY)
    with pytest.raises(ContractError):
        exchange.parse_warrant_twse(twse_warrant_doc([], tables=[]), DAY)
    with pytest.raises(ValueError):
        exchange.parse_warrant_twse(good, "20251201")  # request date must be ISO
    stale = json.dumps({"stat": EMPTY_STAT, "data": [["x"]]}, ensure_ascii=False).encode()
    with pytest.raises(ContractError):
        exchange.parse_warrant_twse(stale, DAY)


def test_twse_warrant_changed_header_fails_closed():
    doc = json.loads(twse_warrant_doc([mi_row("030001")]))
    doc["tables"][1]["fields"][8] = "收盤"
    with pytest.raises(ContractError):
        exchange.parse_warrant_twse(json.dumps(doc, ensure_ascii=False).encode(), DAY)
    doc["tables"][1]["fields"] = exchange.MI_INDEX_HEADER[:-1]
    with pytest.raises(ContractError):
        exchange.parse_warrant_twse(json.dumps(doc, ensure_ascii=False).encode(), DAY)


def _tpex_fields(kind: str) -> list[str]:
    if kind == "prices":
        return exchange.TPEX_WARRANT_HEADER_PRICES
    return exchange.TPEX_WARRANT_HEADERS_VOLUMES[0 if kind == "kshares" else 1]


@pytest.mark.parametrize("kind", ["prices", "kshares", "lots"])
def test_tpex_warrant_header_variants(kind):
    with_vol = kind != "prices"
    rows = [
        tpex_warrant_row("700001", with_vol),
        tpex_warrant_row("70001P", with_vol),
        tpex_warrant_row("4415", with_vol),  # ordinary stock
        tpex_warrant_row("00679B", with_vol),  # ETF
        tpex_warrant_row("006201", with_vol),
    ]
    res = exchange.parse_warrant_tpex(tpex_doc(_tpex_fields(kind), rows), DAY)
    assert [r["code"] for r in res.rows] == ["700001", "70001P"]
    first = res.rows[0]
    assert first["market"] == "tpex" and first["name"] == "測試"
    assert (first["volume"], first["trades"], first["amount"]) == (1000, 1, 1470)
    assert (first["open"], first["high"], first["low"], first["close"]) == (1.47, 1.5, 1.4, 1.47)
    assert (first["best_bid"], first["best_ask"]) == (1.44, 1.46)
    if with_vol:
        assert (first["best_bid_vol"], first["best_ask_vol"]) == (450, 10)
    else:
        assert first["best_bid_vol"] is None and first["best_ask_vol"] is None


def test_tpex_warrant_placeholders_and_zero_prices_become_null():
    row = ["700002", "測試", " ---", "--- ", "---", "---", "---", "0.67", "0", "0", "0"]
    row += ["0.00", "0", "0.33", "10", "5,000,000", "0.32", "1.34", "0.01"]
    res = exchange.parse_warrant_tpex(tpex_doc(_tpex_fields("lots"), [row]), DAY)
    r = res.rows[0]
    assert r["close"] is None and r["open"] is None and r["high"] is None and r["low"] is None
    assert r["volume"] == 0 and r["best_bid"] is None and r["best_ask"] == 0.33
    old = ["70002X", "測試", " ---", "--- ", "---", "---", "---", "9.64", "0", "0", "0"]
    old += ["0.00", "9.75", "5,000,000", "9.75", "11.40", "8.10"]
    res = exchange.parse_warrant_tpex(tpex_doc(_tpex_fields("prices"), [old]), DAY)
    assert res.rows[0]["best_bid"] is None and res.rows[0]["best_ask"] == 9.75


def test_tpex_warrant_holiday_is_empty():
    res = exchange.parse_warrant_tpex(tpex_doc(_tpex_fields("lots"), []), DAY)
    assert res.state == "empty" and res.rows == ()


def test_tpex_warrant_contract_violations():
    fields = _tpex_fields("lots")
    rows = [tpex_warrant_row("700001")]
    exchange.parse_warrant_tpex(tpex_doc(fields, rows), DAY)
    with pytest.raises(ContractError):
        exchange.parse_warrant_tpex(tpex_doc(fields, rows, date="20251202"), DAY)
    with pytest.raises(ContractError):
        exchange.parse_warrant_tpex(tpex_doc(fields, rows, roc="114/12/02"), DAY)
    with pytest.raises(ContractError):
        exchange.parse_warrant_tpex(tpex_doc([*fields[:-1], "其他"], rows), DAY)
    with pytest.raises(ContractError):
        exchange.parse_warrant_tpex(tpex_doc(fields[:-1], rows), DAY)
    with pytest.raises(ContractError):
        exchange.parse_warrant_tpex(tpex_doc(fields, rows * 2), DAY)  # duplicate code
    with pytest.raises(ContractError):
        exchange.parse_warrant_tpex(b"{}", DAY)
    with pytest.raises(ContractError):
        exchange.parse_warrant_tpex(b"not json", DAY)
    doc = json.loads(tpex_doc(fields, rows))
    doc["tables"][0]["totalCount"] = 2
    with pytest.raises(ContractError):
        exchange.parse_warrant_tpex(json.dumps(doc).encode(), DAY)


def test_oddlot_twse_drops_total_row_and_nulls_placeholders():
    idle = ["0053", "測試", "0", "0", "0", "-", "-", "-", "-", "50.40", "205", "51.10", "5"]
    never = ["00625K", "測試", "0", "0", "0", "-", "-", "-", "-", "-", "0", "-", "0"]
    total = ["\u3000", "合計", "4,318,754", "46,164", "363,183,111", "--", "--", "--", "--", "--",
             "589,369", "--", "423,141"]  # fmt: skip
    res = exchange.parse_oddlot_twse(
        twtc7u_doc([twtc7u_row("0050"), idle, never, total]), "2025-12-01"
    )
    assert [r["symbol"] for r in res.rows] == ["0050", "0053", "00625K"]
    assert res.rows[0] == {
        "trade_date": DAY,
        "market": "twse",
        "symbol": "0050",
        "name": "測試",
        "volume": 3504,
        "trades": 38,
        "amount": 83428,
        "first": 24.05,
        "last": 23.73,
        "high": 24.2,
        "low": 23.68,
        "best_bid": 23.68,
        "best_bid_vol": 769,
        "best_ask": 23.73,
        "best_ask_vol": 36,
    }
    assert res.rows[1]["first"] is None and res.rows[1]["volume"] == 0
    assert res.rows[1]["best_bid"] == 50.4
    assert res.rows[2]["best_bid"] is None and res.rows[2]["best_ask"] is None


def test_oddlot_twse_holiday_header_and_total_checks():
    holiday = json.dumps({"stat": EMPTY_STAT, "total": 0}, ensure_ascii=False).encode()
    assert exchange.parse_oddlot_twse(holiday, DAY).state == "empty"
    with pytest.raises(ContractError):
        exchange.parse_oddlot_twse(twtc7u_doc([twtc7u_row("0050")], fields=["證券代號"]), DAY)
    with pytest.raises(ContractError):
        exchange.parse_oddlot_twse(twtc7u_doc([twtc7u_row("0050")], total=5), DAY)
    with pytest.raises(ContractError):
        exchange.parse_oddlot_twse(twtc7u_doc([twtc7u_row("0050")], date="20251202"), DAY)
    with pytest.raises(ContractError):
        exchange.parse_oddlot_twse(twtc7u_doc([twtc7u_row("0050"), twtc7u_row("0050")]), DAY)
    with pytest.raises(ContractError):
        exchange.parse_oddlot_twse(twtc7u_doc([twtc7u_row("0050", vol="x")]), DAY)
    with pytest.raises(ContractError):
        exchange.parse_oddlot_twse(twtc7u_doc([twtc7u_row("0050")[:-1]]), DAY)


def test_oddlot_tpex_rows_zero_prices_and_header_padding():
    idle = odd_quote_row("006201", vol="0", price="0.00")
    idle[4:7] = ["0.00", "0.00", "0.00"]
    idle[10], idle[11], idle[12], idle[13] = "15.10", "200", "0.00", "0"
    res = exchange.parse_oddlot_tpex(odd_quote_doc([odd_quote_row("00679B"), idle]), DAY)
    traded, quiet = res.rows
    assert traded["last"] == 23.73 and traded["first"] == 24.05 and traded["trades"] == 38
    assert (traded["best_bid"], traded["best_bid_vol"]) == (23.68, 769)
    assert quiet["volume"] == 0 and quiet["last"] is None and quiet["first"] is None
    assert quiet["high"] is None and quiet["best_ask"] is None
    assert (quiet["best_bid"], quiet["best_bid_vol"]) == (15.1, 200)


def test_oddlot_tpex_holiday_and_violations():
    assert exchange.parse_oddlot_tpex(odd_quote_doc([]), DAY).state == "empty"
    with pytest.raises(ContractError):
        exchange.parse_oddlot_tpex(odd_quote_doc([odd_quote_row("00679B")], date="20251202"), DAY)
    doc = json.loads(odd_quote_doc([odd_quote_row("00679B")]))
    doc["tables"][0]["fields"][2] = "成交價"
    with pytest.raises(ContractError):
        exchange.parse_oddlot_tpex(json.dumps(doc, ensure_ascii=False).encode(), DAY)
    with pytest.raises(ContractError):
        exchange.parse_oddlot_tpex(odd_quote_doc([odd_quote_row("00679B")] * 2), DAY)
    with pytest.raises(ContractError):
        exchange.parse_oddlot_tpex(odd_quote_doc([odd_quote_row("00679B", price="1.2.3")]), DAY)
