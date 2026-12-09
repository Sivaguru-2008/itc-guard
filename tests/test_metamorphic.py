"""Phase 5: Metamorphic Invariant Tests for ITC Guard."""

from __future__ import annotations

import csv
import io
import random
from decimal import Decimal
from pathlib import Path

from itc_guard.engine import run

CASES = Path(__file__).resolve().parent.parent / "cases"
HEADER = "gstin,supplier_name,invoice_no,invoice_date,taxable_value,igst,cgst,sgst"
V_UNREL = "33PQRXT5678K2ZY"


def _read_csv_rows(path: Path) -> tuple[list[str], list[list[str]]]:
    rows = list(csv.reader(io.StringIO(path.read_text(encoding="utf-8"), newline="")))
    return rows[0], rows[1:]


def _write_csv_rows(path: Path, header: list[str], rows: list[list[str]]) -> None:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8")


def _totals_dict(rep) -> dict[str, Decimal]:
    return {
        "books_itc": rep.totals.books_itc.amount,
        "gstr2b_itc": rep.totals.gstr2b_itc.amount,
        "itc_supported_by_2b": rep.totals.itc_supported_by_2b.amount,
        "at_risk": rep.totals.at_risk.amount,
        "held": rep.totals.held_pending_confirmation.amount,
    }


def test_m1_shuffle_rows_preserves_financial_totals_and_counts(tmp_path: Path):
    # Test on c00_rubric_example and c06_value_tolerance (identical duplicate copies)
    for cname in ("c00_rubric_example", "c06_value_tolerance"):
        src = CASES / cname
        base = run(src / "purchase_register.csv", src / "gstr2b.csv")
        rh, rrows = _read_csv_rows(src / "purchase_register.csv")
        gh, grows = _read_csv_rows(src / "gstr2b.csv")

        rng = random.Random(42)
        for trial in range(3):
            r_shuf = list(rrows)
            g_shuf = list(grows)
            rng.shuffle(r_shuf)
            rng.shuffle(g_shuf)
            rp = tmp_path / f"{cname}_r_{trial}.csv"
            gp = tmp_path / f"{cname}_g_{trial}.csv"
            _write_csv_rows(rp, rh, r_shuf)
            _write_csv_rows(gp, gh, g_shuf)
            shuf = run(rp, gp)
            assert shuf.category_counts == base.category_counts
            assert _totals_dict(shuf) == _totals_dict(base)


def test_m1_conflicting_duplicate_permutations_follow_first_copy_rule(tmp_path: Path):
    """Conflicting duplicates follow first-copy-wins (AGENTS.md rule 2 / decision 6) and flag conflicts."""
    v1 = "27DKQXU1399R7Z2"
    v2 = V_UNREL
    r_lo = [v1, "SuppA", "INV-1", "2026-11-05", "1000.00", "0", "90.00", "90.00"]
    r_hi = [v1, "SuppA", "INV-1", "2026-11-05", "2000.00", "0", "180.00", "180.00"]
    r_ex = [v2, "SuppB", "INV-2", "2026-11-06", "500.00", "90.00", "0", "0"]

    g_lo = [v1, "SuppA", "INV-1", "2026-11-05", "1000.00", "0", "90.00", "90.00"]
    g_hi = [v1, "SuppA", "INV-1", "2026-11-05", "1500.00", "0", "135.00", "135.00"]
    g_ex = [v2, "SuppB", "INV-2", "2026-11-06", "500.00", "90.00", "0", "0"]
    hdr = HEADER.split(",")

    _write_csv_rows(tmp_path / "r0.csv", hdr, [r_lo, r_hi, r_ex])
    _write_csv_rows(tmp_path / "g0.csv", hdr, [g_lo, g_hi, g_ex])
    base = run(tmp_path / "r0.csv", tmp_path / "g0.csv")
    # First copy wins (row 2 on both sides = 180.00) -> MATCHED
    assert base.category_counts["MATCHED"] == 2
    assert base.category_counts["DUPLICATE_IN_BOOKS"] == 1
    assert base.category_counts["INVALID_ROW"] == 1  # conflicting 2B duplicate
    assert base.totals.itc_supported_by_2b.amount == Decimal("270.00")

    rng = random.Random(20261207)
    for idx in range(25):
        r_perm = [r_lo, r_hi, r_ex]
        g_perm = [g_lo, g_hi, g_ex]
        rng.shuffle(r_perm)
        rng.shuffle(g_perm)
        rp = tmp_path / f"r_{idx}.csv"
        gp = tmp_path / f"g_{idx}.csv"
        _write_csv_rows(rp, hdr, r_perm)
        _write_csv_rows(gp, hdr, g_perm)
        rep = run(rp, gp)

        lo_books_row = r_perm.index(r_lo) + 2
        hi_books_row = r_perm.index(r_hi) + 2
        lo_g2b_row = g_perm.index(g_lo) + 2
        hi_g2b_row = g_perm.index(g_hi) + 2
        first_books_row = min(lo_books_row, hi_books_row)
        later_books_row = max(lo_books_row, hi_books_row)
        first_g2b_row = min(lo_g2b_row, hi_g2b_row)
        later_g2b_row = max(lo_g2b_row, hi_g2b_row)

        by_id = {it.id: it for it in rep.items}
        primary_inv1 = by_id[f"PR-{first_books_row}"]
        dup_inv1 = by_id[f"PR-{later_books_row}"]
        inv_g2b = by_id[f"2B-{later_g2b_row}"]

        expected_match_cat = (
            "MATCHED" if (first_books_row == lo_books_row and first_g2b_row == lo_g2b_row) else "VALUE_MISMATCH"
        )
        assert primary_inv1.category == expected_match_cat
        assert primary_inv1.books_ref == f"r_{idx}.csv:{first_books_row}"
        assert primary_inv1.gstr2b_ref == f"g_{idx}.csv:{first_g2b_row}"
        assert dup_inv1.category == "DUPLICATE_IN_BOOKS"
        assert "conflicting values" in dup_inv1.reason
        assert inv_g2b.category == "INVALID_ROW"
        assert "conflicting values" in inv_g2b.reason


def test_m2_rename_input_files_preserves_totals_updates_refs(tmp_path: Path):
    src = CASES / "c00_rubric_example"
    base = run(src / "purchase_register.csv", src / "gstr2b.csv")
    rp = tmp_path / "nov_books_custom.csv"
    gp = tmp_path / "nov_2b_custom.csv"
    rp.write_bytes((src / "purchase_register.csv").read_bytes())
    gp.write_bytes((src / "gstr2b.csv").read_bytes())
    renamed = run(rp, gp)

    assert renamed.category_counts == base.category_counts
    assert _totals_dict(renamed) == _totals_dict(base)
    assert renamed.files == {"register": "nov_books_custom.csv", "gstr2b": "nov_2b_custom.csv"}
    assert all(it.books_ref.startswith("nov_books_custom.csv:") for it in renamed.items if it.books_ref)


def test_m2b_identical_bytes_different_filenames_distinct_dataset_id_and_correct_refs(tmp_path: Path):
    """Identical file bytes under different filenames yield distinct dataset_ids and keep accurate file:row refs."""
    from itc_guard.store import ITCStore, dataset_id_for_bytes

    src = CASES / "c00_rubric_example"
    reg_bytes = (src / "purchase_register.csv").read_bytes()
    g2b_bytes = (src / "gstr2b.csv").read_bytes()

    ds_jan = dataset_id_for_bytes(reg_bytes, g2b_bytes, "jan_books.csv", "jan_2b.csv")
    ds_feb = dataset_id_for_bytes(reg_bytes, g2b_bytes, "feb_books.csv", "feb_2b.csv")
    assert ds_jan != ds_feb
    # Same filenames + same bytes remains content-addressed (idempotent reload)
    assert dataset_id_for_bytes(reg_bytes, g2b_bytes, "jan_books.csv", "jan_2b.csv") == ds_jan

    store = ITCStore(tmp_path / "itc.db")
    store.save_dataset(ds_jan, "jan_books.csv", "jan_2b.csv", reg_bytes, g2b_bytes)
    store.save_dataset(ds_feb, "feb_books.csv", "feb_2b.csv", reg_bytes, g2b_bytes)

    rep_jan = store.run_engine_for_dataset(ds_jan)
    rep_feb = store.run_engine_for_dataset(ds_feb)
    assert rep_jan is not None and rep_feb is not None
    assert rep_jan.totals.itc_supported_by_2b.amount == rep_feb.totals.itc_supported_by_2b.amount
    assert all(it.books_ref.startswith("jan_books.csv:") for it in rep_jan.items if it.books_ref)
    assert all(it.gstr2b_ref.startswith("jan_2b.csv:") for it in rep_jan.items if it.gstr2b_ref)
    assert all(it.books_ref.startswith("feb_books.csv:") for it in rep_feb.items if it.books_ref)
    assert all(it.gstr2b_ref.startswith("feb_2b.csv:") for it in rep_feb.items if it.gstr2b_ref)


def test_m3_m4_add_exact_and_unmatched_invoices(tmp_path: Path):
    src = CASES / "c01_clean_40"
    base = run(src / "purchase_register.csv", src / "gstr2b.csv")
    rh, rrows = _read_csv_rows(src / "purchase_register.csv")
    gh, grows = _read_csv_rows(src / "gstr2b.csv")

    new_row = [V_UNREL, "Metamorphic Vendor", "META-001", "2026-11-10", "10000.00", "1800.00", "0.00", "0.00"]

    # M3: Add exact invoice to both
    _write_csv_rows(tmp_path / "r3.csv", rh, rrows + [new_row])
    _write_csv_rows(tmp_path / "g3.csv", gh, grows + [new_row])
    m3 = run(tmp_path / "r3.csv", tmp_path / "g3.csv")
    assert m3.category_counts["MATCHED"] == base.category_counts["MATCHED"] + 1
    assert m3.totals.itc_supported_by_2b.amount == base.totals.itc_supported_by_2b.amount + Decimal("1800.00")
    assert m3.totals.at_risk.amount == base.totals.at_risk.amount

    # M4a: Add to books only
    _write_csv_rows(tmp_path / "r4a.csv", rh, rrows + [new_row])
    _write_csv_rows(tmp_path / "g4a.csv", gh, grows)
    m4a = run(tmp_path / "r4a.csv", tmp_path / "g4a.csv")
    assert m4a.category_counts["MISSING_IN_2B"] == base.category_counts["MISSING_IN_2B"] + 1
    assert m4a.totals.at_risk.amount == base.totals.at_risk.amount + Decimal("1800.00")
    assert m4a.totals.itc_supported_by_2b.amount == base.totals.itc_supported_by_2b.amount

    # M4b: Add to 2B only
    _write_csv_rows(tmp_path / "r4b.csv", rh, rrows)
    _write_csv_rows(tmp_path / "g4b.csv", gh, grows + [new_row])
    m4b = run(tmp_path / "r4b.csv", tmp_path / "g4b.csv")
    assert m4b.category_counts["MISSING_IN_BOOKS"] == base.category_counts["MISSING_IN_BOOKS"] + 1
    assert m4b.totals.gstr2b_itc.amount == base.totals.gstr2b_itc.amount + Decimal("1800.00")
    assert m4b.totals.itc_supported_by_2b.amount == base.totals.itc_supported_by_2b.amount


def test_m5_duplicate_invoice_activates_dup_without_inflating_supported_itc(tmp_path: Path):
    src = CASES / "c01_clean_40"
    base = run(src / "purchase_register.csv", src / "gstr2b.csv")
    rh, rrows = _read_csv_rows(src / "purchase_register.csv")
    gh, grows = _read_csv_rows(src / "gstr2b.csv")

    dup_row = list(rrows[0])
    dup_tax = Decimal(dup_row[5]) + Decimal(dup_row[6]) + Decimal(dup_row[7])
    _write_csv_rows(tmp_path / "r5.csv", rh, rrows + [dup_row])
    _write_csv_rows(tmp_path / "g5.csv", gh, grows)
    m5 = run(tmp_path / "r5.csv", tmp_path / "g5.csv")

    assert m5.category_counts["DUPLICATE_IN_BOOKS"] == base.category_counts["DUPLICATE_IN_BOOKS"] + 1
    assert m5.totals.itc_supported_by_2b.amount == base.totals.itc_supported_by_2b.amount  # NOT inflated!
    assert m5.totals.books_itc.amount == base.totals.books_itc.amount + dup_tax  # Decision 9: books_itc includes dups
    assert m5.totals.at_risk.amount == base.totals.at_risk.amount + dup_tax


def test_m6_perturb_taxable_value_by_100_and_tax_by_100(tmp_path: Path):
    v1 = "27DKQXU1399R7Z2"
    hdr = HEADER.split(",")
    base_row = [v1, "Supp", "INV-1", "2026-11-05", "1000.00", "0.00", "90.00", "90.00"]
    _write_csv_rows(tmp_path / "r.csv", hdr, [base_row])
    _write_csv_rows(tmp_path / "g.csv", hdr, [base_row])
    base = run(tmp_path / "r.csv", tmp_path / "g.csv")
    assert base.items[0].category == "MATCHED"

    # Perturb taxable_value by +100 in 2B -> VALUE_MISMATCH, reason mentions 100.00, tax unchanged
    g_tv = list(base_row)
    g_tv[4] = "1100.00"
    _write_csv_rows(tmp_path / "g_tv.csv", hdr, [g_tv])
    m6_tv = run(tmp_path / "r.csv", tmp_path / "g_tv.csv")
    assert m6_tv.items[0].category == "VALUE_MISMATCH"
    assert "taxable value 100.00 higher in 2B" in m6_tv.items[0].reason
    assert m6_tv.totals.at_risk.amount == Decimal("0.00")

    # Perturb CGST by -100 in 2B (on a bigger invoice) -> at_risk increases by 100.00
    big_row = [v1, "Supp", "INV-2", "2026-11-05", "10000.00", "0.00", "900.00", "900.00"]
    big_2b = [v1, "Supp", "INV-2", "2026-11-05", "10000.00", "0.00", "800.00", "900.00"]
    _write_csv_rows(tmp_path / "r_big.csv", hdr, [big_row])
    _write_csv_rows(tmp_path / "g_big.csv", hdr, [big_2b])
    m6_tax = run(tmp_path / "r_big.csv", tmp_path / "g_big.csv")
    assert m6_tax.items[0].category == "VALUE_MISMATCH"
    assert m6_tax.totals.at_risk.amount == Decimal("100.00")


def test_m7_add_unrelated_vendor_preserves_existing_items(tmp_path: Path):
    src = CASES / "c00_rubric_example"
    base = run(src / "purchase_register.csv", src / "gstr2b.csv")
    rh, rrows = _read_csv_rows(src / "purchase_register.csv")
    gh, grows = _read_csv_rows(src / "gstr2b.csv")

    extra = [V_UNREL, "Unrelated Co", "UNR-1", "2026-11-15", "2000.00", "360.00", "0.00", "0.00"]
    _write_csv_rows(tmp_path / "r7.csv", rh, rrows + [extra])
    _write_csv_rows(tmp_path / "g7.csv", gh, grows + [extra])
    m7 = run(tmp_path / "r7.csv", tmp_path / "g7.csv")

    base_by_id = {it.id: it for it in base.items}
    m7_by_id = {it.id: it for it in m7.items}
    for iid, bit in base_by_id.items():
        assert m7_by_id[iid].category == bit.category
        assert m7_by_id[iid].itc_supported_by_2b == bit.itc_supported_by_2b
        assert m7_by_id[iid].at_risk == bit.at_risk


def test_m8_batch_splitting_not_supported_and_breaks_cross_batch_matching(tmp_path: Path):
    # Documented non-invariance: ITC Guard reconciles whole month; splitting across batches breaks counterparts
    src = CASES / "c01_clean_40"
    base = run(src / "purchase_register.csv", src / "gstr2b.csv")
    rh, rrows = _read_csv_rows(src / "purchase_register.csv")
    gh, grows = _read_csv_rows(src / "gstr2b.csv")

    _write_csv_rows(tmp_path / "r_b1.csv", rh, rrows[:20])
    _write_csv_rows(tmp_path / "g_b1.csv", gh, grows[:20])
    _write_csv_rows(tmp_path / "r_b2.csv", rh, rrows[20:])
    _write_csv_rows(tmp_path / "g_b2.csv", gh, grows[20:])
    b1 = run(tmp_path / "r_b1.csv", tmp_path / "g_b1.csv")
    b2 = run(tmp_path / "r_b2.csv", tmp_path / "g_b2.csv")
    # If books and 2B have different ordering or cross-half twins, naive batch recombination fails:
    if (
        b1.totals.itc_supported_by_2b.amount + b2.totals.itc_supported_by_2b.amount
    ) != base.totals.itc_supported_by_2b.amount:
        assert True
    else:
        # Even if sorted identically, shuffling 2B before splitting demonstrates non-recombinability
        grows_rev = list(reversed(grows))
        _write_csv_rows(tmp_path / "g_b1_rev.csv", gh, grows_rev[:20])
        b1_rev = run(tmp_path / "r_b1.csv", tmp_path / "g_b1_rev.csv")
        assert b1_rev.category_counts["MISSING_IN_2B"] > 0

    # Oversized >500-row register stops cleanly with too_many_rows (forces explicit rejection vs silent batch splitting)
    rows_501 = [[V_UNREL, "S", f"OVR-{i}", "2026-11-05", "100.00", "18.00", "0", "0"] for i in range(501)]
    _write_csv_rows(tmp_path / "r_501.csv", rh, rows_501)
    _write_csv_rows(tmp_path / "g_one.csv", gh, rows_501[:1])
    stop_rep = run(tmp_path / "r_501.csv", tmp_path / "g_one.csv")
    assert stop_rep.status == "stopped" and stop_rep.stop is not None
    assert stop_rep.stop.code == "too_many_rows"

    # Server load_month documents the single-month-pair restriction explicitly
    import asyncio

    from itc_guard.server import create_server

    mcp, _ = create_server(inputs_dir=tmp_path, outputs_dir=tmp_path / "out", db_path=tmp_path / "out" / "itc.db")
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    assert "batch splitting" in tools["load_month"].description.lower()


def test_m9_identical_repeat_run_is_byte_deterministic():
    src = CASES / "c12_everything_500"
    r1 = run(src / "purchase_register.csv", src / "gstr2b.csv").to_json()
    r2 = run(src / "purchase_register.csv", src / "gstr2b.csv").to_json()
    assert r1 == r2
