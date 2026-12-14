"""Synthetic response builders shared by the derivatives parser tests."""

from __future__ import annotations

import io
import json
import zipfile

from quant_research.taiwan.derivatives import exchange, mops, taifex

FUT_HEADER = ",".join(taifex.FUT_HEADER)
LT_HEADER = ",".join(taifex.LARGE_TRADER_HEADER)
EMPTY_STAT = "很抱歉，沒有符合條件的資料!"


def big5(text: str) -> bytes:
    return text.encode("big5")


def fut_csv(*lines: str, header: str = FUT_HEADER, tail: str = "") -> bytes:
    text = "\r\n".join([header, *lines]) + "\r\n" + tail
    return big5(text)


def fut_zip(csv_bytes: bytes, name: str = "2021_fut.csv") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(name, csv_bytes)
    return buf.getvalue()


def lt_csv(*lines: str, header: str = LT_HEADER, footer: bool = True) -> bytes:
    notes = [
        "月份類別格式: 666666為所有週到期契約合計",
        "交易人類別格式： 0 為前五大或前十大交易人",
        '-表當日收盤後無週到期期貨契約；"0"表該契約於當日收盤後無未沖銷部位。',
    ]
    body = [header, *lines, *(notes if footer else [])]
    return big5("\r\n".join(body) + "\r\n")


def adjust_html(*rows: tuple[str, str], header: tuple[str, str] = ("日期", "標題")) -> bytes:
    trs = "".join(
        f'<tr><td align="center">{d}</td><td align="left"><a href="x.pdf">\n {t}</a></td></tr>'
        for d, t in rows
    )
    return (
        "<html><body><table class='other'><tr><td>x</td></tr></table>"
        '<table width="100%" class="table_c td-wrap"><thead><tr>'
        f"<th>{header[0]}</th><th>{header[1]}</th></tr></thead>{trs}</table></body></html>"
    ).encode()


def twse_warrant_doc(rows: list[list[str]], date: str = "20251201", **over: object) -> bytes:
    quote = {
        "title": "114年12月01日 每日收盤行情(全部)",
        "fields": exchange.MI_INDEX_HEADER,
        "data": rows,
    }
    doc: dict[str, object] = {
        "stat": "OK",
        "date": date,
        "tables": [
            {"title": "114年12月01日 大盤統計資訊", "fields": ["成交統計"], "data": [["x"]]},
            quote,
            {},
        ],
    }
    doc.update(over)
    return json.dumps(doc, ensure_ascii=False).encode()


def mi_row(code: str, name: str = "測試", vol: str = "1,000", **cells: str) -> list[str]:
    base = {
        2: vol,
        3: "2",
        4: "1,400",
        5: "1.40",
        6: "1.50",
        7: "1.30",
        8: "1.45",
        9: "<p style= color:red>+</p>",
        10: "0.05",
        11: "1.40",
        12: "25",
        13: "1.50",
        14: "10",
        15: "32.55",
    }
    row = [code, name] + [base[i] for i in range(2, 16)]
    for k, v in cells.items():
        row[int(k.removeprefix("c"))] = v
    return row


def tpex_doc(
    fields: list[str], rows: list[list[str]], date: str = "20251201", roc: str = "114/12/01"
) -> bytes:
    doc = {
        "date": date,
        "stat": "ok",
        "tables": [
            {
                "title": "上櫃股票行情",
                "date": roc,
                "totalCount": len(rows),
                "fields": fields,
                "data": rows,
            },
            {"title": "管理股票", "totalCount": 0, "fields": fields, "data": []},
        ],
    }
    return json.dumps(doc, ensure_ascii=False).encode()


def tpex_warrant_row(code: str, with_volumes: bool = True, vol: str = "1,000") -> list[str]:
    row = [code, "測試", "1.47", "-0.24 ", "1.47", "1.50", "1.40", "1.46", vol, "1,470", "1"]
    row += ["1.44", "450", "1.46", "10"] if with_volumes else ["1.44", "1.46"]
    return row + ["5,000,000", "1.47", "2.76", "0.18"]


def twtc7u_doc(rows: list[list[str]], date: str = "20251201", **over: object) -> bytes:
    doc: dict[str, object] = {
        "stat": "OK",
        "date": date,
        "title": "114年12月01日 盤中零股交易行情單",
        "fields": exchange.TWTC7U_HEADER,
        "data": rows,
        "total": len(rows),
    }
    doc.update(over)
    return json.dumps(doc, ensure_ascii=False).encode()


def twtc7u_row(sym: str, vol: str = "3,504", price: str = "23.73") -> list[str]:
    return [sym, "測試", vol, "38", "83,428", "24.05", price, "24.20", "23.68", "23.68", "769",
            "23.73", "36"]  # fmt: skip


def odd_quote_row(sym: str, vol: str = "3,504", price: str = "23.73") -> list[str]:
    return [sym, "測試", price, "-0.27", "24.05", "24.20", "23.68", vol, "83,428", "38",
            "23.68", "769", "23.73", "36"]  # fmt: skip


def odd_quote_doc(rows: list[list[str]], date: str = "20251201") -> bytes:
    table = {
        "title": "盤中零股每日收盤行情",
        "date": date,
        "fields": [*exchange.ODD_QUOTE_HEADER[:9], " 成交筆數 ", *exchange.ODD_QUOTE_HEADER[10:]],
        "data": rows,
        "totalCount": len(rows),
        "summary": [],
    }
    return json.dumps({"tables": [table], "date": date, "stat": "ok"}, ensure_ascii=False).encode()


def terms_html(
    market: str, rows: list[list[str]], pager: str | None = "&nbsp;&nbsp;1/2&nbsp;&nbsp;"
) -> bytes:
    heads = "".join(f"<th class='tblHead' nowrap>{h}</th>" for h in mops.terms_header(market))
    heads = heads.replace("流動量提供者", "流動量提供<br>者")
    trs = "".join(
        "<tr class='cColor'>" + "".join(f"<td nowrap>{v}</td>" for v in row) + "</tr>\n"
        for row in rows
    )
    return (
        "<html><body><div id='div01'><form name=fm2>"
        f"{pager or ''}</form>"
        f"<table class='hasBorder' width='99%'><tr>{heads}</tr>\n{trs}</table>"
        "<table class='noBorder'><tr><td>note</td></tr></table></div></body></html>"
    ).encode()


def terms_row(code: str = "03004Pf", list_date: str = "106/04/25", **cells: str) -> list[str]:
    row = [code, "測試元大71售02", "元大", "認售", "主動報價", list_date, "107/01/24",
           "107/01/22", "107/01/24", "2", "             10,000", "2371", "測試",
           "                172.0", "             11.50", "--", "--", "             11.50", "--",
           "--"]  # fmt: skip
    for k, v in cells.items():
        row[int(k.removeprefix("c"))] = v
    return row
