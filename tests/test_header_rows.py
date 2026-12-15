"""Decision 29: the header is found below portal title rows, including the GSTR-2B two-row header."""

from __future__ import annotations

from openpyxl import Workbook

from itc_guard.engine import run
from qa.judge_oracle import judge
from tests.oracle.oracle import oracle_reconcile

V1 = "27DKQXU1399R7Z2"  # synthetic GSTINs from tests/test_gstin.py
V2 = "29ZSRXY7973A2ZN"
HEADER = "gstin,supplier_name,invoice_no,invoice_date,taxable_value,igst,cgst,sgst"
BOOKS = [
    f"{V1},Supp,INV-1,2026-11-05,1000.00,0.00,90.00,90.00",
    f"{V2},Other,INV-2,2026-11-06,2000.00,360.00,0.00,0.00",
]
TITLES = ["Goods and Services Tax - GSTR-2B", "Synthetic taxpayer, tax period November 2026", ""]


def _csv(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _cats(report):
    return {it.id: (it.category, it.books_ref, it.gstr2b_ref) for it in report.items}


def test_csv_title_rows_above_header_are_skipped_and_refs_keep_excel_rows(tmp_path):
    reg = _csv(tmp_path / "purchase_register.csv", [HEADER, *BOOKS])
    plain = run(reg, _csv(tmp_path / "plain.csv", [HEADER, BOOKS[0]]))
    titled = run(reg, _csv(tmp_path / "gstr2b.csv", [*TITLES, HEADER, BOOKS[0]]))
    assert titled.status == plain.status == "ok"
    assert _cats(titled)["PR-2"] == ("MATCHED", "purchase_register.csv:2", "gstr2b.csv:5")
    assert [it.category for it in titled.items] == [it.category for it in plain.items]
    assert titled.totals.itc_supported_by_2b.amount == plain.totals.itc_supported_by_2b.amount


def _portal_2b(path, data_rows, title_rows=4):
    """Portal-style B2B sheet: title rows, then a two-row header with merged group cells."""
    wb = Workbook()
    ws = wb.active
    ws.append(["Goods and Services Tax - GSTR 2B"])
    for _ in range(title_rows - 1):
        ws.append(["Taxable inbound supplies received from registered persons"])
    top = ws.max_row + 1
    ws.append(
        [
            "GSTIN of supplier",
            "Trade/Legal name",
            "Invoice details",
            None,
            None,
            "Taxable Value (₹)",
            "Tax Amount",
            None,
            None,
            None,
        ]
    )
    ws.append(
        [
            None,
            None,
            "Invoice number",
            "Invoice Date",
            "Invoice Value(₹)",
            None,
            "Integrated Tax(₹)",
            "Central Tax(₹)",
            "State/UT Tax(₹)",
            "Cess(₹)",
        ]
    )
    ws.merge_cells(start_row=top, start_column=3, end_row=top, end_column=5)
    ws.merge_cells(start_row=top, start_column=7, end_row=top, end_column=10)
    for r in data_rows:
        ws.append(r)
    wb.save(path)
    return path, top + 2  # first data row in Excel numbering


def test_portal_two_row_header_xlsx_reconciles(tmp_path):
    reg = _csv(tmp_path / "purchase_register.csv", [HEADER, *BOOKS])
    g, first = _portal_2b(
        tmp_path / "gstr2b.xlsx",
        [
            [V1, "Supp", "INV-1", "05-11-2026", 1180, 1000, 0, 90, 90, 0],
            [V2, "Other", "INV-2", "06-11-2026", 2360, 2000, 300, 0, 0, 0],
        ],
    )
    report = run(reg, g)
    assert report.status == "ok"
    cats = _cats(report)
    assert cats["PR-2"] == ("MATCHED", "purchase_register.csv:2", f"gstr2b.xlsx:{first}")
    assert cats["PR-3"][0] == "VALUE_MISMATCH" and cats["PR-3"][2] == f"gstr2b.xlsx:{first + 1}"
    judged = judge(reg, g)
    assert {r["id"]: r["category"] for r in judged["items"]} == {k: v[0] for k, v in cats.items()}


def test_header_must_be_within_first_ten_rows(tmp_path):
    reg = _csv(tmp_path / "purchase_register.csv", [HEADER, *BOOKS])
    g = _csv(tmp_path / "gstr2b.csv", [f"title {i}" for i in range(10)] + [HEADER, BOOKS[0]])
    r = run(reg, g)
    assert r.status == "stopped" and r.stop.code == "missing_column"


def test_broken_header_below_titles_names_only_the_missing_column(tmp_path):
    reg = _csv(tmp_path / "purchase_register.csv", [HEADER, *BOOKS])
    g = _csv(tmp_path / "gstr2b.csv", [*TITLES, HEADER.replace(",sgst", ",s"), BOOKS[0]])
    r = run(reg, g)
    assert r.status == "stopped" and r.stop.code == "missing_column"
    assert r.stop.message.endswith("missing column sgst")


def test_row_limit_counts_data_rows_below_title_rows(tmp_path):
    reg = _csv(tmp_path / "purchase_register.csv", [HEADER, *BOOKS])
    rows = [[V1, "Supp", f"INV-{i}", "05-11-2026", 1180, 1000, 0, 90, 90, 0] for i in range(500)]
    ok, _ = _portal_2b(tmp_path / "gstr2b.xlsx", rows, title_rows=6)
    report = run(reg, ok)
    assert report.status == "ok"
    assert sum(1 for it in report.items if it.gstr2b_ref) == 500  # nothing truncated
    over, _ = _portal_2b(tmp_path / "over.xlsx", rows + [rows[0]], title_rows=6)
    r = run(reg, over)
    assert r.status == "stopped" and r.stop.code == "too_many_rows"


def test_engine_and_both_oracles_agree_on_title_rows(tmp_path):
    reg = _csv(tmp_path / "purchase_register.csv", [*TITLES, HEADER, *BOOKS])
    g = _csv(tmp_path / "gstr2b.csv", [TITLES[0], HEADER, BOOKS[0]])
    engine = {it.id: it.category for it in run(reg, g).items}
    oracle = {it["id"]: it["category"] for it in oracle_reconcile(reg, g)["items"]}
    judged = {r["id"]: r["category"] for r in judge(reg, g)["items"]}
    assert engine == oracle == judged == {"PR-5": "MATCHED", "PR-6": "MISSING_IN_2B"}
