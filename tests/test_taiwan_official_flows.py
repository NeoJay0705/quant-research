import copy
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from quant_research.taiwan import official, sources

FIXTURES = Path(__file__).parent / "fixtures" / "flows"
EMPTY_STAT = "很抱歉，沒有符合條件的資料!"

# name -> (source, dataset, request date, per-stock kind, per-stock rows, summary rows, format)
CASES = {
    "twse_t86": ("twse", "T86", "2018-01-02", "flow_institutional", 3, 0, "twse_t86_v1"),
    "tpex_insti_new": (
        "tpex",
        "instiDailyTrade",
        "2018-01-15",
        "flow_institutional",
        3,
        0,
        "tpex_insti_new_v1",
    ),
    "tpex_insti_old": (
        "tpex",
        "instiDailyTrade",
        "2018-01-02",
        "flow_institutional",
        3,
        0,
        "tpex_insti_old_v1",
    ),
    "twse_margn": ("twse", "MI_MARGN", "2018-01-02", "flow_margin", 3, 3, "twse_margn_v1"),
    "tpex_margin": ("tpex", "marginBalance", "2018-01-02", "flow_margin", 3, 2, "tpex_margin_v1"),
}


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def run(name, doc=None, date=None):
    source, dataset, day, *_ = CASES[name]
    doc = load(name) if doc is None else doc
    body = json.dumps(doc, ensure_ascii=False).encode()
    raw = sources.RawBatch(source, dataset, "offline", "", 200, body, "", 0)
    return official.parse(raw, {"date": date or day})


def main_table(name, doc):
    if name == "twse_t86":
        return doc
    if name == "twse_margn":
        return doc["tables"][1]
    return next(t for t in doc["tables"] if t)


def stocks(batch, kind):
    return [r for r in batch.records if r["kind"] == kind]


@pytest.mark.parametrize("name", CASES)
def test_header_positive_row_counts_and_reparse(name):
    _, _, _, kind, n_rows, n_summary, fmt = CASES[name]
    batch = run(name)
    assert batch.coverage_state == "ok"
    assert len(stocks(batch, kind)) == n_rows
    assert len(stocks(batch, "flow_margin_summary")) == n_summary
    assert not stocks(batch, "flow_quality_warning")
    assert {r["source_format"] for r in stocks(batch, kind)} == {fmt}
    assert all(s["symbol"] is None for s in stocks(batch, "flow_margin_summary"))
    assert all(
        {"kind", "symbol", "date", "record_date", "record_key"} <= r.keys() for r in batch.records
    )
    assert [json.dumps(r, sort_keys=True) for r in run(name).records] == [
        json.dumps(r, sort_keys=True) for r in batch.records
    ]


def test_field_mapping_samples():
    t86 = stocks(run("twse_t86"), "flow_institutional")[0]
    assert (t86["symbol"], t86["name"], t86["unit"], t86["foreign_total_net"]) == (
        "1101",
        "台泥",
        "股",
        None,
    )
    assert t86["foreign_ex_dealer_net"] == 3000 and t86["total_net"] == 3000 - 2000 + 100 - 500
    old = stocks(run("tpex_insti_old"), "flow_institutional")[1]
    assert old["foreign_ex_dealer_net"] is None and old["foreign_total_net"] == 32000
    assert old["quality_flags"] == ["legacy_foreign_scope_unverified"]
    margin = stocks(run("tpex_margin"), "flow_margin")[1]
    assert (margin["unit"], margin["short_cover"], margin["short_sell"]) == ("張", 8, 3)
    assert margin["margin_use_pct"] == "4.03" and margin["note"] == "11     C"
    assert margin["margin_finance_held"] == 10
    twse = stocks(run("twse_margn"), "flow_margin")[1]
    assert (twse["unit"], twse["short_cover"], twse["margin_use_pct"]) == ("交易單位", 3, None)


@pytest.mark.parametrize("name", CASES)
def test_wrong_column_order_rejected(name):
    doc = load(name)
    fields = main_table(name, doc)["fields"]
    fields[3], fields[4] = fields[4], fields[3]
    with pytest.raises(sources.ContractError):
        run(name, doc)


def test_margn_groups_and_summary_labels_checked():
    doc = load("twse_margn")
    doc["tables"][1]["groups"][1]["span"] = 5
    with pytest.raises(sources.ContractError):
        run("twse_margn", doc)
    doc = load("twse_margn")
    doc["tables"][0]["data"][0][0] = "融資(張)"
    with pytest.raises(sources.ContractError):
        run("twse_margn", doc)


@pytest.mark.parametrize("name", CASES)
def test_date_mismatch_and_missing_date_rejected(name):
    with pytest.raises(sources.ContractError):
        run(name, date="2018-02-01")
    doc = load(name)
    doc.pop("date", None)
    with pytest.raises(sources.ContractError):
        run(name, doc)
    if CASES[name][0] == "tpex":
        doc = load(name)
        main_table(name, doc).pop("date")
        with pytest.raises(sources.ContractError):
            run(name, doc)
        doc = load(name)
        main_table(name, doc)["date"] = "107/01/31"
        with pytest.raises(sources.ContractError):
            run(name, doc)


@pytest.mark.parametrize(
    ("name", "column"), [("twse_t86", 18), ("tpex_insti_new", 23), ("tpex_insti_old", 15)]
)
def test_identity_failure_rejected(name, column):
    doc = load(name)
    main_table(name, doc)["data"][1][column] = "1"
    with pytest.raises(sources.ContractError, match="identity"):
        run(name, doc)


def test_structure_and_symbol_rules():
    doc = load("twse_t86")
    doc["total"] = 4
    with pytest.raises(sources.ContractError):
        run("twse_t86", doc)
    doc = load("twse_t86")
    doc["stat"] = "ok"
    with pytest.raises(sources.ContractError):
        run("twse_t86", doc)
    for symbol in ("合計", "  ", ""):
        doc = load("twse_t86")
        doc["data"][0][0] = symbol
        with pytest.raises(sources.ContractError):
            run("twse_t86", doc)
    doc = load("tpex_margin")
    doc["tables"][0]["data"][1][0] = " 00679B "
    with pytest.raises(sources.ContractError, match="duplicate"):
        run("tpex_margin", doc)


@pytest.mark.parametrize(
    ("name", "dataset_source"),
    [("twse_t86", ("twse", "T86")), ("tpex_margin", ("tpex", "marginBalance"))],
)
def test_unlisted_dataset_or_extra_param_rejected(name, dataset_source):
    source, dataset = dataset_source
    with pytest.raises(ValueError):
        official.request(source, dataset, {"date": "2018-01-02", "extra": "1"})
    with pytest.raises(ValueError):
        official.request(source, dataset, {})
    with pytest.raises(ValueError):
        official.request("tpex" if source == "twse" else "twse", dataset, {"date": "2018-01-02"})
    with pytest.raises(sources.ContractError):
        run(name, date="2018-01-02-x")
    source, dataset, day, *_ = CASES[name]
    raw = sources.RawBatch(
        source, dataset, "offline", "", 200, (FIXTURES / f"{name}.json").read_bytes(), "", 0
    )
    with pytest.raises(sources.ContractError):
        official.parse(raw, {"date": day, "extra": "1"})


@pytest.mark.parametrize(
    ("source", "dataset", "expected"),
    [
        ("twse", "T86", {"date": "20180102", "selectType": "ALLBUT0999", "response": "json"}),
        ("twse", "MI_MARGN", {"date": "20180102", "selectType": "ALL", "response": "json"}),
        (
            "tpex",
            "instiDailyTrade",
            {"date": "2018/01/02", "type": "Daily", "sect": "EW", "response": "json"},
        ),
        ("tpex", "marginBalance", {"date": "2018/01/02", "response": "json"}),
    ],
)
def test_request_url_and_params(source, dataset, expected):
    seen = []

    def transport(url, headers, timeout, max_bytes):
        seen.append(url)
        return 200, b"{}"

    official.request(source, dataset, {"date": "2018-01-02"}, transport=transport)
    url = urlparse(seen[0])
    assert url.hostname == f"www.{source}.{'com.tw' if source == 'twse' else 'org.tw'}"
    assert {k: v[0] for k, v in parse_qs(url.query).items()} == expected


def test_placeholder_becomes_null_with_flag_and_unknown_number_fails():
    doc = load("tpex_margin")
    row = doc["tables"][0]["data"][0]
    row[9], row[7], row[8] = "--", "", "-"
    rec = stocks(run("tpex_margin", doc), "flow_margin")[0]
    assert (rec["margin_limit"], rec["margin_finance_held"], rec["margin_use_pct"]) == (
        None,
        None,
        None,
    )
    assert rec["quality_flags"] == [
        "placeholder:margin_limit",
        "placeholder:margin_finance_held",
        "placeholder:margin_use_pct",
    ]
    for bad in ("1.5", "12a", "1,23", "N/A", "−5"):
        doc = load("twse_t86")
        doc["data"][0][2] = bad
        with pytest.raises(sources.ContractError):
            run("twse_t86", doc)
    doc = load("tpex_margin")
    doc["tables"][0]["data"][0][8] = "abc"
    with pytest.raises(sources.ContractError):
        run("tpex_margin", doc)


@pytest.mark.parametrize(
    ("name", "empty"),
    [
        ("twse_t86", {"stat": EMPTY_STAT, "date": "20180102", "total": 0}),
        ("twse_margn", {"stat": EMPTY_STAT}),
        ("tpex_insti_old", {"stat": "ok", "date": "20180102", "tables": [{}, {"data": []}]}),
        (
            "tpex_margin",
            {"stat": "ok", "tables": [{"date": "107/01/02", "data": [], "summary": []}]},
        ),
    ],
)
def test_empty_response_is_unverified_with_no_records(name, empty):
    batch = run(name, empty)
    assert (batch.coverage_state, batch.records, batch.actual_date) == (
        "empty_unverified",
        (),
        None,
    )


def test_empty_response_with_wrong_date_or_data_rejected():
    with pytest.raises(sources.ContractError):
        run("twse_t86", {"stat": EMPTY_STAT, "date": "20180103"})
    with pytest.raises(sources.ContractError):
        run("twse_t86", {"stat": EMPTY_STAT, "data": [["1"]]})
    with pytest.raises(sources.ContractError):
        run("tpex_margin", {"stat": "ok", "date": "20180103", "tables": [{}]})


@pytest.mark.parametrize("name", ["twse_margn", "tpex_margin"])
def test_summary_mismatch_warns_without_changing_data(name):
    base = run(name)
    doc = load(name)
    if name == "twse_margn":
        doc["tables"][0]["data"][0][5] = "1,000"  # margin_balance of 融資(交易單位)
        total = sum(int(r[6].replace(",", "")) for r in doc["tables"][1]["data"])
        field = "margin_balance"
    else:
        doc["tables"][0]["summary"][0][6] = "1,000"
        total = sum(int(r[6].replace(",", "")) for r in doc["tables"][0]["data"])
        field = "margin_balance"
    batch = run(name, doc)
    warnings = stocks(batch, "flow_quality_warning")
    assert len(warnings) == 1
    w = warnings[0]
    assert (w["field"], w["stock_sum"], w["summary_value"], w["diff"], w["symbol"]) == (
        field,
        total,
        1000,
        total - 1000,
        None,
    )
    assert stocks(batch, "flow_margin") == stocks(base, "flow_margin")


def test_amount_rows_are_stored_but_not_compared():
    doc = load("twse_margn")
    doc["tables"][0]["data"][2][1] = "999"
    batch = run("twse_margn", doc)
    assert not stocks(batch, "flow_quality_warning")
    amount = next(r for r in batch.records if r.get("row") == "margin_amount")
    assert amount["unit"] == "仟元" and amount["values"]["margin_buy"] == 999
    assert copy.deepcopy(amount)["kind"] == "flow_margin_summary"


@pytest.mark.parametrize("name", ["tpex_insti_old", "tpex_margin"])
def test_tpex_nonempty_table_without_list_data_rejected_not_empty(name):
    for table in ({"date": "107/01/02"}, {"date": "107/01/02", "data": None}, {"data": "x"}):
        doc = {"stat": "ok", "date": "20180102", "tables": [table]}
        with pytest.raises(sources.ContractError, match="flow table data missing"):
            run(name, doc)
    doc = {"stat": "ok", "date": "20180102", "tables": [{}, {"date": "107/01/02"}]}
    with pytest.raises(sources.ContractError, match="flow table data missing"):
        run(name, doc)
