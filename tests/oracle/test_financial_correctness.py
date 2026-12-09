"""Phase 2: Independent Financial Correctness Tests against the standalone Oracle."""

from __future__ import annotations

import ast
import json
from decimal import Decimal
from pathlib import Path

import pytest

from itc_guard.engine import run as prod_run
from oracle.oracle import (
    oracle_gstin_check_char,
    oracle_reconcile,
)

REPO = Path(__file__).resolve().parent.parent.parent
CASES = REPO / "cases"
HEADER = "gstin,supplier_name,invoice_no,invoice_date,taxable_value,igst,cgst,sgst"
PORTAL_HEADER = (
    "GSTIN of supplier,Trade/Legal name,Invoice number,Invoice Date,"
    "Taxable Value (₹),Integrated Tax(₹),Central Tax(₹),State/UT Tax(₹),Cess(₹)"
)

# Valid synthetic GSTINs built independently using oracle_gstin_check_char
G1_BODY = "27AABXC1234D1Z"
G1 = G1_BODY + oracle_gstin_check_char(G1_BODY)
G2_BODY = "29PQAXE5678F2Z"
G2 = G2_BODY + oracle_gstin_check_char(G2_BODY)
G3_BODY = "07LMNXG9012H3Z"
G3 = G3_BODY + oracle_gstin_check_char(G3_BODY)


def _row(
    gstin=G1,
    name="Synthetic Traders",
    inv="INV-001",
    dt="2026-11-05",
    tv="10000.00",
    igst="0.00",
    cgst="900.00",
    sgst="900.00",
    cess=None,
) -> str:
    base = f"{gstin},{name},{inv},{dt},{tv},{igst},{cgst},{sgst}"
    return base if cess is None else f"{base},{cess}"


def _write_csv(
    tmp_path: Path, reg_lines: list[str], g2b_lines: list[str], header: str = HEADER, g_header: str | None = None
):
    reg = tmp_path / "purchase_register.csv"
    g2b = tmp_path / "gstr2b.csv"
    reg.write_text("\n".join([header, *reg_lines]) + "\n", encoding="utf-8")
    g2b.write_text("\n".join([g_header or header, *g2b_lines]) + "\n", encoding="utf-8")
    return reg, g2b


def _assert_matches_oracle(reg: Path, g2b: Path, confirmations: dict[str, str] | None = None) -> tuple[dict, dict]:
    expected = oracle_reconcile(reg, g2b, confirmations=confirmations)
    actual = prod_run(reg, g2b, confirmations=confirmations).to_dict()

    assert actual["status"] == expected["status"]
    if expected["status"] == "stopped":
        assert actual["stop"]["code"] == expected["stop"]["code"]
        assert actual["stop"]["file"] == expected["stop"]["file"]
        return expected, actual

    assert actual["row_counts"] == expected["row_counts"]
    assert actual["category_counts"] == expected["category_counts"]
    for tname, et in expected["totals"].items():
        at = actual["totals"][tname]
        assert Decimal(at["amount"]) == Decimal(et["amount"]), f"{tname}: {at['amount']} != {et['amount']}"
        assert set(at["item_ids"]) == set(et["item_ids"]), f"{tname} ids mismatch"

    e_items = {it["id"]: it for it in expected["items"]}
    a_items = {it["id"]: it for it in actual["items"]}
    assert set(a_items) == set(e_items)
    for iid, ei in e_items.items():
        ai = a_items[iid]
        for f in ("category", "books_ref", "gstr2b_ref", "gstin", "invoice_no", "invoice_no_raw", "action"):
            assert ai[f] == ei[f], f"{iid}.{f}: {ai[f]!r} != {ei[f]!r}"
        for mf in ("books_tax", "gstr2b_tax", "itc_supported_by_2b", "at_risk"):
            assert ai[mf] == ei[mf], f"{iid}.{mf}: {ai[mf]!r} != {ei[mf]!r}"
        assert ai.get("candidate_refs", []) == ei.get("candidate_refs", [])
    return expected, actual


def test_oracle_has_zero_production_imports():
    tree = ast.parse((REPO / "tests" / "oracle" / "oracle.py").read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    forbidden = {m for m in imported if m.startswith(("itc_guard", "rapidfuzz"))}
    assert forbidden == set(), f"Oracle must not import production or rapidfuzz modules: {forbidden}"


# ------------------------------------------------------------------ Scenarios 1-25


def test_01_exact_invoice_matches(tmp_path):
    reg, g2b = _write_csv(
        tmp_path,
        [_row(inv="INV/001"), _row(gstin=G2, inv="B-12", igst="1800.00", cgst="0", sgst="0")],
        [_row(inv="inv001"), _row(gstin=G2, inv="B/12", igst="1800.00", cgst="0", sgst="0")],
    )
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["category_counts"]["MATCHED"] == 2
    assert exp["totals"]["itc_supported_by_2b"]["amount"] == "3600.00"


def test_02_03_missing_in_2b_and_missing_in_books(tmp_path):
    reg, g2b = _write_csv(tmp_path, [_row(inv="M-2B")], [_row(inv="M-BK", cgst="450.00", sgst="450.00")])
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["category_counts"]["MISSING_IN_2B"] == 1
    assert exp["category_counts"]["MISSING_IN_BOOKS"] == 1
    assert exp["totals"]["at_risk"]["amount"] == "1800.00"
    assert exp["totals"]["gstr2b_itc"]["amount"] == "900.00"


def test_04_taxable_value_differences(tmp_path):
    # Diff 1.00 -> MATCHED; Diff 1.01 -> VALUE_MISMATCH (supported=books tax, at_risk=0, vendor_email)
    reg, g2b = _write_csv(
        tmp_path,
        [_row(inv="TV-1", tv="10000.00"), _row(inv="TV-2", tv="10000.00")],
        [_row(inv="TV-1", tv="10001.00"), _row(inv="TV-2", tv="10001.01")],
    )
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["category_counts"]["MATCHED"] == 1
    assert exp["category_counts"]["VALUE_MISMATCH"] == 1
    assert exp["items"][1]["action"] == "vendor_email"


def test_05_06_07_cgst_sgst_igst_differences(tmp_path):
    # CGST down by 100 -> VALUE_MISMATCH (at_risk=100)
    # SGST up by 50 -> VALUE_MISMATCH (supported=books, at_risk=0, vendor_email)
    # IGST vs CGST+SGST swap -> TAX_HEAD_MISMATCH (supported=0, at_risk=1800)
    # IGST down by 200 -> VALUE_MISMATCH (at_risk=200)
    reg, g2b = _write_csv(
        tmp_path,
        [
            _row(inv="C1", cgst="900.00", sgst="900.00"),
            _row(inv="S1", cgst="900.00", sgst="900.00"),
            _row(gstin=G2, inv="IH1", igst="1800.00", cgst="0", sgst="0"),
            _row(gstin=G2, inv="I2", igst="1800.00", cgst="0", sgst="0"),
        ],
        [
            _row(inv="C1", cgst="800.00", sgst="900.00"),
            _row(inv="S1", cgst="900.00", sgst="950.00"),
            _row(gstin=G2, inv="IH1", igst="0.00", cgst="900.00", sgst="900.00"),
            _row(gstin=G2, inv="I2", igst="1600.00", cgst="0", sgst="0"),
        ],
    )
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["category_counts"]["VALUE_MISMATCH"] == 3
    assert exp["category_counts"]["TAX_HEAD_MISMATCH"] == 1
    assert exp["totals"]["itc_supported_by_2b"]["amount"] == "5100.00"
    assert exp["totals"]["at_risk"]["amount"] == "2100.00"


def test_08_gstin_mismatch_same_invoice_no(tmp_path):
    reg, g2b = _write_csv(tmp_path, [_row(gstin=G1, inv="SAME-01")], [_row(gstin=G2, inv="SAME-01")])
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["category_counts"]["MISSING_IN_2B"] == 1
    assert exp["category_counts"]["MISSING_IN_BOOKS"] == 1


def test_09_10_duplicates_in_either_and_both_datasets(tmp_path):
    # Same invoice duplicated in books AND duplicated in 2B
    reg, g2b = _write_csv(
        tmp_path,
        [_row(inv="DUP-1"), _row(inv="dup/1")],
        [_row(inv="DUP-1"), _row(inv="DUP 1")],
    )
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["category_counts"] == {
        "INVALID_ROW": 1,  # 2B-3 duplicate in 2B
        "DUPLICATE_IN_BOOKS": 1,  # PR-3
        "MATCHED": 1,  # PR-2 <-> 2B-2
        "TAX_HEAD_MISMATCH": 0,
        "VALUE_MISMATCH": 0,
        "PROBABLE_MATCH": 0,
        "AMBIGUOUS_MATCH": 0,
        "MISSING_IN_2B": 0,
        "MISSING_IN_BOOKS": 0,
    }
    assert exp["totals"]["books_itc"]["amount"] == "3600.00"
    assert exp["totals"]["gstr2b_itc"]["amount"] == "1800.00"
    assert exp["totals"]["itc_supported_by_2b"]["amount"] == "1800.00"
    assert exp["totals"]["at_risk"]["amount"] == "1800.00"


def test_11_12_14_15_credit_debit_zero_negative_out_of_scope(tmp_path):
    # Negative taxable, negative tax head, zero taxable -> INVALID_ROW; positive taxable + zero tax -> valid 0 tax
    reg, g2b = _write_csv(
        tmp_path,
        [
            _row(inv="CN-1", tv="-5000.00", cgst="-450.00", sgst="-450.00"),
            _row(inv="CN-2", tv="5000.00", cgst="-450.00", sgst="0"),
            _row(inv="Z-1", tv="0.00", cgst="0.00", sgst="0.00"),
            _row(inv="EX-1", tv="2500.00", igst="0", cgst="0", sgst="0"),
        ],
        [_row(inv="EX-1", tv="2500.00", igst="0", cgst="0", sgst="0")],
    )
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["category_counts"]["INVALID_ROW"] == 3
    assert exp["category_counts"]["MATCHED"] == 1
    assert exp["totals"]["books_itc"]["amount"] == "0.00"
    assert exp["totals"]["books_itc"]["item_ids"] == ["PR-5"]


def test_13_date_and_reporting_period_mismatches(tmp_path):
    # Exact key match ignores date gap (even > 30 days across months); probable match cuts off at 7 days
    reg, g2b = _write_csv(
        tmp_path,
        [
            _row(inv="EX-OLD", dt="2026-09-15"),
            _row(inv="PR-7D", dt="2026-11-05"),
            _row(inv="PR-8D", dt="2026-11-05"),
        ],
        [
            _row(inv="EX-OLD", dt="2026-11-28"),
            _row(inv="PR-7E", dt="2026-11-12"),  # dist=1, 7 days -> PROBABLE_MATCH
            _row(inv="PR-8E", dt="2026-11-13"),  # dist=1, 8 days -> NOT probable
        ],
    )
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["category_counts"]["MATCHED"] == 1
    assert exp["category_counts"]["PROBABLE_MATCH"] == 1
    assert exp["category_counts"]["MISSING_IN_2B"] == 1
    assert exp["category_counts"]["MISSING_IN_BOOKS"] == 1


def test_16_decimal_precision_and_float_rounding_traps(tmp_path):
    # Classic binary float traps: 2.675 -> 2.68 (float gives 2.67), 0.005 -> 0.01, 0.004 -> 0.00, 100.10 + 200.20
    reg, g2b = _write_csv(
        tmp_path,
        [
            _row(inv="FP-1", tv="100.00", cgst="2.675", sgst="2.675"),
            _row(inv="FP-2", tv="100.00", cgst="0.005", sgst="0.004"),
            _row(inv="FP-3", tv="100.00", cgst="0.10", sgst="0.20"),
        ],
        [
            _row(inv="FP-1", tv="100.00", cgst="2.68", sgst="2.68"),
            _row(inv="FP-2", tv="100.00", cgst="0.01", sgst="0.00"),
            _row(inv="FP-3", tv="100.00", cgst="0.10", sgst="0.20"),
        ],
    )
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["category_counts"]["MATCHED"] == 3
    assert exp["items"][0]["books_tax"] == "5.36"
    assert exp["items"][1]["books_tax"] == "0.01"
    assert exp["items"][2]["books_tax"] == "0.30"
    assert exp["totals"]["books_itc"]["amount"] == "5.67"


def test_17_20_21_22_missing_fields_bad_dates_bad_gstin_bad_numbers(tmp_path):
    reg, g2b = _write_csv(
        tmp_path,
        [
            _row(gstin="", inv="I1"),
            _row(inv="", dt="2026-11-05"),
            _row(inv="I3", dt=""),
            _row(inv="I4", tv=""),
            _row(inv="I5", dt="11/25/2026"),  # month-first rejected
            _row(inv="I6", dt="2026-11-05 10:00:00"),
            _row(inv="I7", gstin=G1[:14] + ("0" if G1[14] != "0" else "1")),
            _row(inv="I8", cgst="1e3"),
            _row(inv="I9", sgst="NaN"),
            _row(inv="I10", tv="(1000.00)"),
            _row(inv="OK1"),
        ],
        [_row(inv="OK1")],
    )
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["category_counts"]["INVALID_ROW"] == 10
    assert exp["category_counts"]["MATCHED"] == 1
    assert exp["totals"]["books_itc"]["amount"] == "1800.00"


def test_18_empty_datasets(tmp_path):
    reg, g2b = _write_csv(tmp_path, [], [_row()])
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["status"] == "ok" and exp["category_counts"]["MISSING_IN_BOOKS"] == 1
    reg.write_bytes(b"")
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["status"] == "stopped" and exp["stop"]["code"] == "empty_file"


def test_19_header_variations_portal_and_cess(tmp_path):
    reg, g2b = _write_csv(
        tmp_path,
        [_row(inv="P1", cess="50.00")],
        [_row(inv="P1", cess="50.00")],
        header=PORTAL_HEADER,
        g_header=(
            "GSTIN of supplier,Trade/Legal name,Invoice number,Invoice Date,"
            "Taxable Value,Integrated Tax,Central Tax,State/UT Tax,Cess"
        ),
    )
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["category_counts"]["MATCHED"] == 1
    assert exp["totals"]["books_itc"]["amount"] == "1850.00"


def test_19b_header_variation_taxable_value_rs_dot(tmp_path):
    """P1-4 fix: 'Taxable Value Rs.' without parentheses normalises and matches oracle."""
    hdr_rs_dot = "GSTIN,Supplier Name,Invoice No,Invoice Date,Taxable Value Rs.,IGST Rs.,CGST Rs.,SGST Rs."
    reg, g2b = _write_csv(tmp_path, [_row()], [_row()], header=hdr_rs_dot, g_header=HEADER)
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["category_counts"]["MATCHED"] == 1


def test_23_very_large_invoice_values(tmp_path):
    # 1000 crore invoice (10^10) + paise precision (float would lose precision at 2^53 ~ 9e15 cents)
    reg, g2b = _write_csv(
        tmp_path,
        [_row(inv="BIG-1", tv="999999999999.99", igst="179999999999.99", cgst="0", sgst="0")],
        [_row(inv="BIG-1", tv="999999999999.99", igst="179999999999.99", cgst="0", sgst="0")],
    )
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["totals"]["books_itc"]["amount"] == "179999999999.99"


def test_24_multiple_vendors_similar_names(tmp_path):
    reg, g2b = _write_csv(
        tmp_path,
        [
            _row(gstin=G1, name="Alpha Traders Pvt Ltd", inv="INV-1"),
            _row(gstin=G2, name="Alpha Traders Pvt. Ltd.", inv="INV-1"),
        ],
        [_row(gstin=G1, name="Alpha Traders", inv="INV-1"), _row(gstin=G3, name="Alpha Traders Pvt Ltd", inv="INV-1")],
    )
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["category_counts"]["MATCHED"] == 1
    assert exp["category_counts"]["MISSING_IN_2B"] == 1
    assert exp["category_counts"]["MISSING_IN_BOOKS"] == 1


def test_25_multiple_invoices_similar_numbers(tmp_path):
    # AB-1234 vs AB-1235 (dist 1) & AB-1236 (dist 2 from 1234, dist 1 from 1235)
    # Also leading zero distinction: INV-001 vs INV-1 (dist 2 -> PROBABLE_MATCH, never auto-MATCHED)
    reg, g2b = _write_csv(
        tmp_path,
        [_row(inv="AB-1234"), _row(inv="INV-001")],
        [_row(inv="AB-1235"), _row(inv="AB-1233"), _row(inv="INV-1")],
    )
    exp, _ = _assert_matches_oracle(reg, g2b)
    assert exp["category_counts"]["AMBIGUOUS_MATCH"] == 1  # AB-1234 tied at d=1 on AB-1235 & AB-1233
    assert exp["category_counts"]["PROBABLE_MATCH"] == 1  # INV-001 -> INV-1 (d=2)


# --------------------------------------------------------- Cross-check all 19 gold cases against Independent Oracle

GOLD_CASES = sorted(p.parent for p in CASES.glob("*/expected.json"))


@pytest.mark.parametrize("case_dir", GOLD_CASES, ids=[p.name for p in GOLD_CASES])
def test_oracle_agrees_with_production_and_gold_expected(case_dir):
    reg = case_dir / "purchase_register.csv"
    g2b = case_dir / "gstr2b.csv"
    oracle_res = oracle_reconcile(reg, g2b)
    prod_res = prod_run(reg, g2b).to_dict()
    gold = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))

    assert oracle_res["status"] == prod_res["status"] == gold["status"]
    if gold["status"] == "stopped":
        assert oracle_res["stop"]["code"] == prod_res["stop"]["code"] == gold["stop"]["code"]
        assert oracle_res["stop"]["file"] == prod_res["stop"]["file"] == gold["stop"]["file"]
        return

    assert oracle_res["category_counts"] == prod_res["category_counts"] == gold["category_counts"]
    for tname, gt in gold["totals"].items():
        ot = oracle_res["totals"][tname]
        pt = prod_res["totals"][tname]
        assert Decimal(ot["amount"]) == Decimal(pt["amount"])
        assert abs(Decimal(ot["amount"]) - Decimal(gt["amount"])) <= Decimal("1.00")
        assert set(ot["item_ids"]) == set(pt["item_ids"]) == set(gt["item_ids"])

    # Also test post-confirmation states if answers.json / answers_none.json exist
    for fname in ("answers.json", "answers_none.json"):
        ap = case_dir / fname
        if ap.exists():
            ans = json.loads(ap.read_text(encoding="utf-8"))
            conf_map = {c["item_id"]: c["choice"] for c in ans["confirmations"]}
            _assert_matches_oracle(reg, g2b, confirmations=conf_map)
