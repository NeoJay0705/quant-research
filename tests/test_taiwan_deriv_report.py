from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_taiwan_deriv_derive_support import (  # noqa: E402
    fut_row,
    lt_row,
    map_row,
    oddlot_row,
    put,
    terms_row,
    warrant_row,
)
from test_taiwan_flows_support import make_cache  # noqa: E402

from quant_research.taiwan import cli  # noqa: E402
from quant_research.taiwan.derivatives import report, store  # noqa: E402

TWSE = [
    "2018-01-02", "2018-01-03", "2018-01-04", "2018-01-05", "2018-01-08", "2018-01-09",
    "2018-01-10", "2019-01-02", "2019-01-03", "2020-10-23", "2020-10-26", "2020-10-27",
    "2020-10-28",
]  # fmt: skip
CALENDAR = {"twse": TWSE, "tpex": TWSE}


def calendar(market, start, end):
    return [d for d in CALENDAR[market] if start <= d <= end]


def add_audit(root, dataset, first, last, status, key="date"):
    meta = {"date": first} if key == "date" else {"start": first, "end": last}
    db = sqlite3.connect(root / "audit.sqlite3")
    try:
        with db:
            db.execute(
                "INSERT INTO requests (source, dataset, params, started_at, status) "
                "VALUES ('x', ?, ?, '2018-02-01T00:00:00+00:00', ?)",
                (dataset, json.dumps({"meta": meta}), status),
            )
    finally:
        db.close()


@pytest.fixture
def root(tmp_path):
    return store.init_root(tmp_path / "deriv")


def test_classify_missing_priorities():
    units = [("2018-01-02", "2018-01-05", "done"), ("2018-01-04", "2018-01-04", "empty")]
    assert report.classify_missing("2018-01-04", units) == "audit_empty"
    assert report.classify_missing("2018-01-03", units) == "finished_without_rows"
    assert report.classify_missing("2018-01-08", units) == "not_downloaded"
    assert report.classify_missing("2018-01-03", [("2018-01-03", "2018-01-03", "failed")]) == (
        "not_downloaded"
    )


def test_missing_days_counts_and_year_statistics(root):
    rows = [fut_row("2018-01-02", c) for c in ("A", "B")]
    rows += [fut_row("2018-01-03", c) for c in ("A", "B", "C")]
    rows += [fut_row("2018-01-08", "A"), fut_row("2018-01-10", "A")]
    rows += [fut_row("2018-01-07", "A")]  # stored day that is not a calendar day
    rows += [fut_row("2019-01-02", c) for c in ("A", "B")]
    rows += [fut_row("2019-01-03", c) for c in ("A", "B", "C", "D")]
    put(root, "fut_daily", rows)
    add_audit(root, "D1", "2018-01-02", "2018-01-05", "done", key="range")
    add_audit(root, "D1", "2018-01-04", "2018-01-04", "empty", key="range")
    doc = report.build_report(root, calendar)
    fut = doc["datasets"]["fut_daily"]  # type: ignore[index]
    assert fut["first_day"] == "2018-01-02" and fut["last_day"] == "2019-01-03"
    assert fut["missing_days"] == {
        "audit_empty": ["2018-01-04"],
        "finished_without_rows": ["2018-01-05"],
        "not_downloaded": ["2018-01-09"],
    }
    assert fut["years"]["2018"] == {
        "days": 7, "rows_min": 1, "rows_median": 1.5, "rows_max": 3, "rows_total": 7,
        "missing": 3, "extra_days": 1,
    }  # fmt: skip
    assert fut["years"]["2019"] == {
        "days": 2, "rows_min": 2, "rows_median": 3.0, "rows_max": 4, "rows_total": 6,
        "missing": 0, "extra_days": 0,
    }  # fmt: skip
    assert fut["rows"] == 14


def test_market_tables_use_their_own_market_and_oddlots_start_in_2020(root):
    put(root, "warrant_daily", [warrant_row("2018-01-02", "030001", 1)])
    put(root, "warrant_daily", [warrant_row("2018-01-03", "71001", 1, "tpex")])
    odd = [oddlot_row("2020-10-20", "1101"), oddlot_row("2020-10-26", "1101")]
    odd += [oddlot_row("2020-10-28", s) for s in ("1101", "2330")]
    odd += [oddlot_row("2020-10-28", "6488", "tpex")]
    put(root, "oddlot_daily", odd)
    add_audit(root, "D7", "2020-10-27", "2020-10-27", "empty")
    doc = report.build_report(root, calendar)["datasets"]  # type: ignore[index]
    twse, tpex = doc["warrant_daily.twse"], doc["warrant_daily.tpex"]
    assert (twse["first_day"], twse["last_day"], twse["rows"]) == ("2018-01-02", "2018-01-02", 1)
    assert (tpex["first_day"], tpex["rows"]) == ("2018-01-03", 1)
    assert twse["years"]["2018"]["missing"] == 0
    o_twse, o_tpex = doc["oddlot_daily.twse"], doc["oddlot_daily.tpex"]
    assert o_twse["first_day"] == "2020-10-26"  # the earlier stored day is outside the lane
    assert o_twse["missing_days"] == {
        "audit_empty": ["2020-10-27"], "finished_without_rows": [], "not_downloaded": [],
    }  # fmt: skip
    assert o_twse["years"]["2020"]["rows_median"] == 1.5
    assert (o_tpex["first_day"], o_tpex["last_day"]) == ("2020-10-28", "2020-10-28")
    assert doc["large_trader"] == {"rows": 0, "note": "no rows stored"}


def test_null_rates_per_year(root):
    rows = [fut_row("2018-01-02", "A", settle=None), fut_row("2018-01-02", "B", settle=None)]
    rows += [fut_row("2018-01-03", "A"), fut_row("2018-01-03", "B", best_bid=None)]
    rows += [fut_row("2019-01-02", "A", settle=None)]
    put(root, "fut_daily", rows)
    rates = report.build_report(root, calendar)["datasets"]["fut_daily"]["null_rates"]  # type: ignore[index]
    assert rates["2018"]["rows"] == 4
    assert rates["2018"]["null_rate"]["settle"] == 0.5
    assert rates["2018"]["null_rate"]["best_bid"] == 0.25
    assert rates["2018"]["null_rate"]["volume"] == 0.0
    assert "trade_date" not in rates["2018"]["null_rate"]  # key columns are never null
    assert rates["2019"]["null_rate"]["settle"] == 1.0


def populate_coverage(root):
    put(
        root,
        "contract_map",
        [
            map_row("2018-01-02", "CA", "CAF", "1101", "same_day", "台泥期貨"),
            map_row("2018-01-03", "CA", "CAF", "1101", "same_day", "台泥期貨"),
            map_row("2018-01-03", "CB", "CBF", None, "unmapped", "某某期貨"),
            map_row("2018-01-03", "TX", "TXF", None, "unmapped", "臺股期貨"),
            map_row("2018-01-03", "CZ", None, None, "unmapped", "無行情期貨", "none"),
            map_row("2019-01-02", "CA", "CAF", "1101", "near_365", "台泥期貨"),
        ],
    )
    put(
        root,
        "fut_daily",
        [
            fut_row("2018-01-02", "CAF", expiry="201801", volume=100),
            fut_row("2018-01-02", "CAF", expiry="201802", volume=50),
            fut_row("2018-01-02", "CAF", expiry="201801", session="盤後", volume=999),
            fut_row("2018-01-02", "CAF", expiry="201801/201802", volume=7),
            fut_row("2018-01-03", "CAF", volume=200),
            fut_row("2018-01-03", "CBF", volume=30),
            fut_row("2018-01-03", "TXF", volume=70),
            fut_row("2019-01-02", "CAF", volume=40),
        ],
    )
    put(
        root,
        "warrant_terms",
        [
            terms_row("twse", "03001P", "2018-01-01", last_trade_date="2018-01-31"),
            terms_row("twse", "030020a", "2018-01-02", expiry="2018-01-04"),
            terms_row("tpex", "71001", "2018-01-02", last_trade_date="2018-12-31"),
        ],
    )
    put(
        root,
        "warrant_daily",
        [
            warrant_row("2018-01-02", "03001P", 100),
            warrant_row("2018-01-31", "03001P", 50),  # last trade date is inclusive
            warrant_row("2018-02-01", "03001P", 25),  # after the last trade date
            warrant_row("2018-01-03", "030020", 200),  # lowercase tail stripped, expiry fallback
            warrant_row("2018-01-05", "030020", 300),  # after expiry
            warrant_row("2018-01-03", "999999", 10),  # no terms
            warrant_row("2018-01-03", "71001", 77),  # terms exist for the other market only
            warrant_row("2019-01-02", "03001P", 10),
            warrant_row("2018-01-02", "71001", 1000, "tpex"),
            warrant_row("2018-01-01", "71001", 500, "tpex"),  # before the list date
        ],
    )


def test_coverage_with_hand_computed_values(root):
    populate_coverage(root)
    doc = report.build_report(root, calendar)
    cm = doc["contract_map_coverage"]["2018"]  # type: ignore[index]
    # volume of mapped contracts 150 + 200; all 150 + 200 + 30 + 70; spreads and 盤後 are left out
    assert (cm["pairs"], cm["mapped"], cm["mapped_share"]) == (5, 2, 0.4)
    assert (cm["volume"], cm["mapped_volume"]) == (450, 350)
    assert cm["mapped_volume_share"] == round(350 / 450, 6)
    assert cm["by_method"] == {"same_day": 2, "unmapped": 3}
    assert cm["unmapped_contracts"] == 3
    assert cm["unmapped"] == [
        {"contract": "TX", "contract_name": "臺股期貨", "days": 1, "volume": 70},
        {"contract": "CB", "contract_name": "某某期貨", "days": 1, "volume": 30},
        {"contract": "CZ", "contract_name": "無行情期貨", "days": 1, "volume": 0},
    ]
    assert doc["contract_map_coverage"]["2019"]["mapped_volume_share"] == 1.0  # type: ignore[index]
    wt = doc["warrant_terms_coverage"]["2018"]  # type: ignore[index]
    assert wt["twse"] == {
        "rows": 7, "matched_rows": 3, "amount": 762, "matched_amount": 350,
        "matched_amount_share": round(350 / 762, 6), "unmatched_codes": 4,
        "invalid_list_date_rows": 0,
    }  # fmt: skip
    assert wt["tpex"] == {
        "rows": 2, "matched_rows": 1, "amount": 1500, "matched_amount": 1000,
        "matched_amount_share": round(1000 / 1500, 6), "unmatched_codes": 1,
        "invalid_list_date_rows": 0,
    }  # fmt: skip
    assert doc["warrant_terms_coverage"]["2019"]["twse"]["matched_amount_share"] == 0.0  # type: ignore[index]
    assert doc["small_tables"] == {
        "warrant_terms": 3, "contract_map": 6, "security_names": 0, "adjust_events": 0
    }  # fmt: skip


def test_placeholder_list_date_is_matched_by_last_trade_date(root):
    put(
        root,
        "warrant_terms",
        [
            # placeholder list date after the last trade date; valid ones are checked
            terms_row("tpex", "71001", "2023-12-26", last_trade_date="2018-06-30"),
            terms_row("tpex", "71002", "2018-03-01", last_trade_date="2018-06-30"),
        ],
    )
    put(
        root,
        "warrant_daily",
        [
            warrant_row("2018-01-02", "71001", 10, "tpex"),  # placeholder list date: matched
            warrant_row("2018-06-30", "71001", 20, "tpex"),  # last trade date is inclusive
            warrant_row("2018-07-02", "71001", 40, "tpex"),  # after the last trade date
            warrant_row("2018-01-02", "71002", 80, "tpex"),  # valid list date, not yet listed
            warrant_row("2018-03-01", "71002", 160, "tpex"),
        ],
    )
    wt = report.build_report(root, calendar)["warrant_terms_coverage"]["2018"]["tpex"]  # type: ignore[index]
    assert (wt["rows"], wt["matched_rows"], wt["matched_amount"]) == (5, 3, 190)
    assert wt["unmatched_codes"] == 2 and wt["invalid_list_date_rows"] == 1


def test_recycled_code_is_matched_to_the_earliest_ending_terms_row(root):
    put(
        root,
        "warrant_terms",
        [
            terms_row("twse", "03001a", "2018-01-01", last_trade_date="2018-03-31"),
            terms_row("twse", "03001b", "2018-07-01", last_trade_date="2018-12-31"),
            # same end as the row above: the larger code (c) wins the tie
            terms_row("twse", "03001c", "2018-11-01", last_trade_date="2018-12-31"),
            # the same code of the other market is not a candidate
            terms_row("tpex", "03001", "2018-01-01", last_trade_date="2018-12-31"),
        ],
    )
    put(
        root,
        "warrant_daily",
        [
            warrant_row("2018-02-01", "03001", 1),  # first terms row
            warrant_row("2018-05-01", "03001", 2),  # tied rows end first: c wins, not yet listed
            warrant_row("2018-07-02", "03001", 4),  # c still wins the tie and is not yet listed
            warrant_row("2018-11-02", "03001", 8),  # c is listed
            warrant_row("2019-01-02", "03001", 16),  # all ended
        ],
    )
    wt = report.build_report(root, calendar)["warrant_terms_coverage"]
    assert wt["2018"]["twse"]["matched_amount"] == 1 + 8  # type: ignore[index]
    assert wt["2018"]["twse"]["matched_rows"] == 2  # type: ignore[index]
    assert wt["2019"]["twse"]["matched_rows"] == 0  # type: ignore[index]


def test_counts_only_from_leaves_out_values_of_later_years(root):
    populate_coverage(root)
    put(root, "fut_daily", [fut_row("2019-01-03", "ZZZ", settle=None)])
    put(root, "large_trader", [lt_row(d, "CA", "台泥期貨") for d in ("2019-01-02", "2020-10-23")])
    doc = report.build_report(root, calendar, counts_only_from="2019-01-01")
    assert doc["counts_only_from"] == "2019-01-01"
    assert set(doc["contract_map_coverage"]) == {"2018"}  # type: ignore[arg-type]
    assert set(doc["warrant_terms_coverage"]) == {"2018"}  # type: ignore[arg-type]
    fut = doc["datasets"]["fut_daily"]  # type: ignore[index]
    assert set(fut["null_rates"]) == {"2018"}
    assert set(fut["years"]) == {"2018", "2019"}  # counts and missing days stay
    assert fut["years"]["2019"]["rows_max"] == 1
    lt = doc["datasets"]["large_trader"]  # type: ignore[index]
    assert lt["rows"] == 2 and "null_rates" not in lt  # only later days: no null rates at all
    assert "2019" in lt["years"] and lt["missing_days"]["not_downloaded"] == ["2019-01-03"]
    assert "2019" not in json.dumps(
        {k: doc[k] for k in ("contract_map_coverage", "warrant_terms_coverage")}
    )
    # everything on or after the date stays out of the aggregates
    wide = report.build_report(root, calendar)
    assert set(wide["contract_map_coverage"]) == {"2018", "2019"}  # type: ignore[arg-type]
    assert "2019" in wide["datasets"]["fut_daily"]["null_rates"]  # type: ignore[index]


def test_counts_only_from_inside_a_year_uses_earlier_days_only(root):
    populate_coverage(root)
    doc = report.build_report(root, calendar, counts_only_from="2018-01-03")
    cm = doc["contract_map_coverage"]  # type: ignore[assignment]
    assert (cm["2018"]["pairs"], cm["2018"]["volume"]) == (1, 150)
    assert doc["warrant_terms_coverage"]["2018"]["twse"]["rows"] == 1  # type: ignore[index]
    rates = doc["datasets"]["fut_daily"]["null_rates"]  # type: ignore[index]
    assert rates["2018"]["rows"] == 4  # the 2018-01-02 rows only
    assert "2019" not in rates and "2019" not in cm


def test_report_is_read_only_and_validates_input(tmp_path, root):
    populate_coverage(root)
    db_file = root / "derivatives.sqlite3"
    before = hashlib.sha256(db_file.read_bytes()).hexdigest()
    report.build_report(root, calendar)
    assert hashlib.sha256(db_file.read_bytes()).hexdigest() == before
    assert not (root / "deriv.lock").exists()
    with pytest.raises(ValueError, match="not a derivatives root"):
        report.build_report(tmp_path, calendar)
    with pytest.raises(ValueError):
        report.build_report(root, calendar, counts_only_from="2018/01/01")


def test_cli_deriv_report_to_stdout_and_file(tmp_path, root, capsys):
    cache = make_cache(tmp_path / "calendar.sqlite3")
    put(root, "fut_daily", [fut_row("2018-01-02", "A"), fut_row("2018-01-04", "A")])
    base = ["deriv-report", "--deriv-root", str(root), "--calendar-cache", str(cache)]
    assert cli.main(base) == 0
    doc = json.loads(capsys.readouterr().out)
    fut = doc["datasets"]["fut_daily"]
    assert fut["missing_days"]["not_downloaded"] == ["2018-01-03"]
    out = tmp_path / "report.json"
    assert cli.main([*base, "--counts-only-from", "2018-01-04", "--out", str(out)]) == 0
    assert json.loads(capsys.readouterr().out) == {"written": str(out)}
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["counts_only_from"] == "2018-01-04"
    assert set(written["datasets"]["fut_daily"]["null_rates"]) == {"2018"}
    code = cli.main([*base, "--counts-only-from", "bad"])
    assert code == 2 and "error" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["deriv-report", "--deriv-root", "r"])
