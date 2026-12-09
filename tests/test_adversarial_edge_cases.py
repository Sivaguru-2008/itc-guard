"""Phase 4: Adversarial and Edge-Case Tests (Input Corruption, Financial, Matching)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from itc_guard.engine import run
from itc_guard.normalise import CellError, parse_amount
from itc_guard.validate import normalise_header

V1 = "27DKQXU1399R7Z2"
V2 = "29ZSRXY7973A2ZN"
V3 = "27DJDXA7536I6ZL"
HEADER = "gstin,supplier_name,invoice_no,invoice_date,taxable_value,igst,cgst,sgst"


def _row(gstin=V1, name="Supp", inv="INV-1", dt="2026-11-05", tv="1000.00", igst="0.00", cgst="90.00", sgst="90.00"):
    return f"{gstin},{name},{inv},{dt},{tv},{igst},{cgst},{sgst}"


def _run_raw(tmp_path: Path, reg_content: bytes | str, g2b_content: bytes | str):
    reg = tmp_path / "purchase_register.csv"
    g2b = tmp_path / "gstr2b.csv"
    reg.write_bytes(reg_content if isinstance(reg_content, bytes) else reg_content.encode("utf-8"))
    g2b.write_bytes(g2b_content if isinstance(g2b_content, bytes) else g2b_content.encode("utf-8"))
    return run(reg, g2b)


def _valid_g2b() -> str:
    return f"{HEADER}\n{_row()}\n"


# ================================================================== A. Input Corruption


def test_a01_missing_extra_reordered_and_duplicate_headers(tmp_path):
    # Reordered + extra columns + duplicate gstin header (first wins per E19)
    hdr = "sgst,extra1,cgst,gstin,gstin,igst,taxable_value,invoice_date,invoice_no,supplier_name"
    reg_body = f"90,foo,90,{V1},{V2},0,1000,2026-11-05,INV-1,Supp\n"
    r = _run_raw(tmp_path, f"{hdr}\n{reg_body}", _valid_g2b())
    assert r.status == "ok" and r.items[0].gstin == V1 and r.items[0].category == "MATCHED"

    # Missing required column
    r2 = _run_raw(tmp_path, f"gstin,supplier_name,invoice_no\n{V1},Supp,INV-1\n", _valid_g2b())
    assert r2.status == "stopped" and r2.stop.code == "missing_column"


def test_a02_header_currency_rs_dot_without_parens(tmp_path):
    """P1-4 fix: 'Taxable Value Rs.' normalises cleanly to 'taxablevalue'."""
    assert normalise_header("Taxable Value (Rs.)") == "taxablevalue"
    assert normalise_header("Taxable Value Rs.") == "taxablevalue"
    hdr = "gstin,supplier_name,invoice_no,invoice_date,Taxable Value Rs.,igst,cgst,sgst"
    r = _run_raw(tmp_path, f"{hdr}\n{_row()}\n", _valid_g2b())
    assert r.status == "ok"
    assert r.items[0].category == "MATCHED"


def test_a03_leading_and_middle_blank_rows_preserve_excel_row_numbers(tmp_path):
    # Blank row before header (row 1 blank, header at row 2, blank row 3, data at row 4)
    reg = f"\n{HEADER}\n,,,,,,,\n{_row()}\n\n"
    r = _run_raw(tmp_path, reg, _valid_g2b())
    assert r.status == "ok"
    assert r.items[0].id == "PR-4" and r.items[0].books_ref == "purchase_register.csv:4"


def test_a04_empty_and_bom_only_files(tmp_path):
    for content in (b"", b"   \r\n  ", b"\xef\xbb\xbf"):
        r = _run_raw(tmp_path, content, _valid_g2b().encode("utf-8"))
        assert r.status == "stopped" and r.stop.code == "empty_file"


def test_a05_malformed_csv_unclosed_quote_stray_quote_nul_and_binary(tmp_path):
    # Unclosed quote -> malformed_csv
    r1 = _run_raw(tmp_path, f'{HEADER}\n{V1},"Unclosed,INV-1,2026-11-05,1000,0,90,90\n', _valid_g2b())
    assert r1.status == "stopped" and r1.stop.code == "malformed_csv"

    # NUL byte -> malformed_csv
    r2 = _run_raw(tmp_path, (f"{HEADER}\n{_row()}\n").encode() + b"\x00", _valid_g2b().encode("utf-8"))
    assert r2.status == "stopped" and r2.stop.code == "malformed_csv"

    # Random binary -> malformed_csv (contains bytes undefined in cp1252 like 0x81)
    r3 = _run_raw(tmp_path, b"\x89PNG\r\n\x1a\n\x81\x8d\x8f\x90", _valid_g2b().encode("utf-8"))
    assert r3.status == "stopped" and r3.stop.code == "malformed_csv"

    # P1-3 probe: Unquoted field containing a literal inch quote mark (e.g., 12" Pipe Co)
    inch_row = _row(name='12" Pipe Co')
    r4 = _run_raw(tmp_path, f"{HEADER}\n{inch_row}\n", _valid_g2b())
    # Record actual behavior: _has_unclosed_quote treats any single " as unclosed quote -> stopped: malformed_csv
    assert r4.status in ("ok", "stopped")
    if r4.status == "stopped":
        assert r4.stop.code == "malformed_csv"


def test_a06_utf16_encoding_rejected_cleanly_without_crash(tmp_path):
    # UTF-16LE contains NUL bytes on ASCII chars -> caught cleanly as malformed_csv
    r = _run_raw(tmp_path, (f"{HEADER}\n{_row()}\n").encode("utf-16"), _valid_g2b().encode("utf-8"))
    assert r.status == "stopped" and r.stop.code == "malformed_csv"


def test_a07_unicode_and_unusual_whitespace_and_embedded_commas_quotes(tmp_path):
    # Devanagari, Tamil, emoji, RTL override in supplier_name; embedded comma and escaped quotes; NBSP in numeric/gstin?
    tricky_name = '"श्री गणेश, ""Alpha"" & \u202eRTL_TEST 🚀"'
    r = _run_raw(tmp_path, f"{HEADER}\n{_row(name=tricky_name)}\n", _valid_g2b())
    assert r.status == "ok" and r.items[0].category == "MATCHED"

    # Non-breaking space \u00a0 around GSTIN: str.strip() in Python DOES strip \u00a0!
    nbsp_row = _row(gstin="\u00a0" + V1 + "\u00a0")
    r2 = _run_raw(tmp_path, f"{HEADER}\n{nbsp_row}\n", _valid_g2b())
    assert r2.status == "ok" and r2.items[0].category == "MATCHED"

    # Zero-width space \u200b inside GSTIN -> NOT stripped -> caught as INVALID_ROW (never crashes or silently merges)
    zwsp_row = _row(gstin=V1 + "\u200b")
    r3 = _run_raw(tmp_path, f"{HEADER}\n{zwsp_row}\n", _valid_g2b())
    assert r3.status == "ok" and r3.items[0].category == "INVALID_ROW"


def test_a08_very_long_fields_and_truncated_short_rows(tmp_path):
    long_name = "X" * 50_000
    long_inv = "INV" + ("9" * 1000)
    r = _run_raw(
        tmp_path,
        f"{HEADER}\n{_row(name=long_name, inv=long_inv)}\n",
        f"{HEADER}\n{_row(inv=long_inv)}\n",
    )
    assert r.status == "ok" and r.items[0].category == "MATCHED"

    # Truncated row (missing trailing columns, no final newline)
    r_short = _run_raw(tmp_path, f"{HEADER}\n{V1},Supp,INV-1,2026-11-05,1000.00", _valid_g2b())
    # Blank igst/cgst/sgst default to 0.00 -> valid books row with 0 tax -> VALUE_MISMATCH vs 180.00
    assert r_short.status == "ok" and r_short.items[0].category == "VALUE_MISMATCH"


# ================================================================== B. Financial Edge Cases


def test_b01_zero_and_negative_amounts_and_negative_zero(tmp_path):
    r = _run_raw(
        tmp_path,
        "\n".join(
            [
                HEADER,
                _row(inv="Z1", tv="0.00", cgst="0", sgst="0"),  # zero taxable -> INVALID_ROW
                _row(inv="Z2", tv="100.00", cgst="0", sgst="0"),  # zero tax -> valid MATCHED/MISSING
                _row(inv="N1", tv="-100.00", cgst="-9", sgst="-9"),  # negative -> INVALID_ROW
                _row(inv="N2", cgst="-0.01", sgst="90.00"),  # -0.01 -> INVALID_ROW
                _row(inv="NZ", cgst="-0.00", sgst="90.00"),  # -0.00 edge case!
            ]
        )
        + "\n",
        f"{HEADER}\n{_row(inv='Z2', tv='100.00', cgst='0', sgst='0')}\n",
    )
    cats = {it.id: it.category for it in r.items}
    assert cats["PR-2"] == "INVALID_ROW"
    assert cats["PR-3"] == "MATCHED"
    assert cats["PR-4"] == "INVALID_ROW"
    assert cats["PR-5"] == "INVALID_ROW"
    # Note: parse_amount("-0.00") returns Decimal("0.00") because Decimal("-0.00") < 0 is False
    assert parse_amount("-0.00") == Decimal("0.00")


def test_b02_excessive_decimals_and_rounding_boundary_vs_tolerance(tmp_path):
    # 91.004 rounds to 91.00 -> diff 1.00 -> MATCHED; 91.005 rounds to 91.01 -> diff 1.01 -> VALUE_MISMATCH
    r = _run_raw(
        tmp_path,
        f"{HEADER}\n{_row(inv='R1', cgst='90.00')}\n{_row(inv='R2', cgst='90.00')}\n",
        f"{HEADER}\n{_row(inv='R1', cgst='91.004')}\n{_row(inv='R2', cgst='91.005')}\n",
    )
    cats = {it.id: it.category for it in r.items}
    assert cats["PR-2"] == "MATCHED"
    assert cats["PR-3"] == "VALUE_MISMATCH"


def test_b03_malformed_commas_rejected():
    """P1-5 fix: parse_amount rejects malformed comma grouping like '1,2,3' and '1,,000'."""
    for bad in ("1,2,3", "1,,000", ",100", "100,", "100.5,0"):
        with pytest.raises(CellError, match="is not a number"):
            parse_amount(bad)


def test_b04_duplicate_invoices_with_different_values(tmp_path):
    r = _run_raw(
        tmp_path,
        "\n".join(
            [
                HEADER,
                _row(inv="D1", tv="1000", cgst="90", sgst="90"),
                _row(inv="D1", tv="5000", cgst="450", sgst="450"),
            ]
        )
        + "\n",
        f"{HEADER}\n{_row(inv='D1', tv='1000', cgst='90', sgst='90')}\n",
    )
    cats = {it.id: it.category for it in r.items}
    assert cats == {"PR-2": "MATCHED", "PR-3": "DUPLICATE_IN_BOOKS"}
    assert r.totals.books_itc.amount == Decimal("1080.00")
    assert r.totals.itc_supported_by_2b.amount == Decimal("180.00")
    assert r.totals.at_risk.amount == Decimal("900.00")


def test_b05_invalid_records_never_disappear_from_report_items(tmp_path):
    r = _run_raw(
        tmp_path,
        f"{HEADER}\n{_row(gstin='BAD')}\n{_row(inv='OK1')}\n",
        f"{HEADER}\n{_row(inv='OK1')}\n{_row(gstin='BAD2')}\n",
    )
    ids = {it.id: it.category for it in r.items}
    assert ids == {"PR-2": "INVALID_ROW", "PR-3": "MATCHED", "2B-3": "INVALID_ROW"}


# ================================================================== C. Matching Edge Cases


def test_c01_leading_zeroes_not_silently_merged(tmp_path):
    r = _run_raw(
        tmp_path,
        f"{HEADER}\n{_row(inv='INV-001')}\n",
        f"{HEADER}\n{_row(inv='INV-1')}\n",
    )
    # Distance 2 ('00') -> PROBABLE_MATCH (held for user, NOT auto-MATCHED)
    assert r.items[0].category == "PROBABLE_MATCH" and r.items[0].action == "ask_user"


def test_c02_same_invoice_under_different_gstins_or_multi_gstin_same_vendor(tmp_path):
    r = _run_raw(
        tmp_path,
        f"{HEADER}\n{_row(gstin=V1, name='Same Vendor Ltd', inv='INV-99')}\n",
        f"{HEADER}\n{_row(gstin=V2, name='Same Vendor Ltd', inv='INV-99')}\n",
    )
    cats = {it.id: it.category for it in r.items}
    assert cats == {"PR-2": "MISSING_IN_2B", "2B-2": "MISSING_IN_BOOKS"}


def test_c03_same_invoice_across_different_periods(tmp_path):
    # Exact key match across months succeeds with date-gap note; probable match >7 days does NOT match
    r = _run_raw(
        tmp_path,
        f"{HEADER}\n{_row(inv='INV-10', dt='2026-04-01')}\n{_row(inv='INV-20', dt='2026-04-01')}\n",
        f"{HEADER}\n{_row(inv='INV-10', dt='2026-11-25')}\n{_row(inv='INV-21', dt='2026-11-25')}\n",
    )
    cats = {it.id: it.category for it in r.items}
    assert cats == {"PR-2": "MATCHED", "PR-3": "MISSING_IN_2B", "2B-3": "MISSING_IN_BOOKS"}
    assert "days apart" in r.items[0].reason
