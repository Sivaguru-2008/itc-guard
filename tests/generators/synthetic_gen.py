"""Fresh synthetic GST dataset generator (independent of scripts/gen_case.py and itc_guard).

Generates genuinely novel purchase_register.csv + gstr2b.csv pairs across sizes 1..500,
diverse financial periods, GST slabs (0%, 5%, 12%, 18%, 28% + Cess), CSV quoting/whitespace styles,
and discrepancy profiles, and computes ground truth independently via `tests/oracle/oracle.py`.
"""

from __future__ import annotations

import csv
import io
import json
import random
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from oracle.oracle import oracle_gstin_check_char, oracle_reconcile

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
STATE_CODES = ("07", "09", "19", "24", "27", "29", "33", "36")
TAX_RATES = (Decimal("0"), Decimal("5"), Decimal("12"), Decimal("18"), Decimal("28"))
PERIOD_STARTS = (date(2025, 4, 1), date(2026, 2, 1), date(2026, 8, 1), date(2026, 11, 1), date(2027, 1, 1))

PREFIXES = (
    "Nava",
    "Kiran",
    "Pragati",
    "Shakti",
    "Vardhman",
    "Surya",
    "Megha",
    "Tejas",
    "Uday",
    "Arjun",
    "Anand",
    "Vikram",
)
DOMAINS = (
    "Industries",
    "Enterprises",
    "Solutions",
    "Infra",
    "Chemicals",
    "Textiles",
    "Components",
    "Logistics",
    "Exports",
    "Foods",
)
FORMS = ("", " Pvt. Ltd.", " LLP", ", Inc.", " & Sons", " Co-op")
INVOICE_SEPS = ("/", "-", "_", ".", " ")


def _q(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def make_synthetic_gstin(rng: random.Random, state: str | None = None) -> str:
    st = state or rng.choice(STATE_CODES)
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    digits = "0123456789"
    pan = [rng.choice(letters) for _ in range(5)]
    pan[3] = "X"  # Guarantees synthetic, never a real taxpayer PAN
    body = (
        st
        + "".join(pan)
        + "".join(rng.choice(digits) for _ in range(4))
        + rng.choice(letters)
        + rng.choice("123456789")
        + "Z"
    )
    return body + oracle_gstin_check_char(body)


@dataclass
class SynthSpec:
    name: str
    rows: int
    seed: int
    profile: str  # clean | all_mismatch | mostly_match | mostly_missing | high_dup | mixed | unusual_inv | max_size
    quoting: str = "minimal"  # "minimal" | "all" | "crlf" | "portal"
    period_idx: int = 0


def _format_date(d: date, rng: random.Random) -> str:
    style = rng.choice(("iso", "dmy_dash", "dmy_slash", "dmy_dot"))
    if style == "dmy_dash":
        return d.strftime("%d-%m-%Y")
    if style == "dmy_slash":
        return d.strftime("%d/%m/%Y")
    if style == "dmy_dot":
        return d.strftime("%d.%m.%Y")
    return d.isoformat()


def _format_amount(val: Decimal, rng: random.Random, allow_blank_zero: bool = False) -> str:
    if allow_blank_zero and val == ZERO and rng.random() < 0.5:
        return ""
    style = rng.choice(("plain", "western", "rupee", "rs", "inr"))
    if style == "western":
        return f"{val:,.2f}"
    if style == "rupee":
        return f"₹{val:,.2f}"
    if style == "rs":
        return f"Rs. {val:.2f}"
    if style == "inr":
        return f"INR {val:.2f}"
    return f"{val:.2f}"


def _format_inv(parts: tuple[str, str, str], rng: random.Random, unusual: bool = False) -> str:
    p0, p1, p2 = parts
    if unusual:
        style = rng.choice(
            (
                f"  #{p0}/{p1}-{p2} ",
                f"{p0.lower()}.{p1}_{p2}",
                f"00{p0}{p1}{p2}",
                f"{p0}--{p1}//{p2}",
                f"({p0}) {p1}:{p2}",
            )
        )
        return style
    sep = rng.choice(INVOICE_SEPS)
    raw = f"{p0}{sep}{p1}{sep}{p2}"
    if rng.random() < 0.35:
        raw = raw.lower()
    if rng.random() < 0.25:
        raw = f" {raw} "
    return raw


def generate_dataset(spec: SynthSpec, out_inputs_dir: Path, out_expected_dir: Path) -> dict:
    rng = random.Random(spec.seed)
    period_start = PERIOD_STARTS[spec.period_idx % len(PERIOD_STARTS)]

    n_vendors = max(2, min(40, spec.rows // 3 + 2))
    vendors = []
    seen_gstins = set()
    while len(vendors) < n_vendors:
        st = rng.choice(STATE_CODES)
        g = make_synthetic_gstin(rng, st)
        if g in seen_gstins:
            continue
        seen_gstins.add(g)
        name = f"{rng.choice(PREFIXES)} {rng.choice(DOMAINS)}{rng.choice(FORMS)}"
        if rng.random() < 0.15:
            name = f'"{name}"' if False else f"{name} (Unit-{rng.randint(1, 9)})"
        prefix = "".join(rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(rng.choice((2, 3))))
        vendors.append((g, name, st == "27", prefix))

    reg_rows: list[dict[str, str]] = []
    g2b_rows: list[dict[str, str]] = []
    seq_counter = 100

    # Generate rows according to profile
    for idx in range(spec.rows):
        gstin, name, intra, prefix = rng.choice(vendors)
        seq_counter += rng.randint(1, 4)
        inv_parts = (prefix, period_start.strftime("%y%m"), f"{seq_counter:04d}")
        dt = period_start + timedelta(days=rng.randint(0, 27))
        tv = Decimal(rng.randint(50_000, 25_000_000)) / 100
        rate = rng.choice(TAX_RATES)
        cess = _q(tv * Decimal("0.01")) if (rate == Decimal("28") and rng.random() < 0.4) else ZERO
        if intra:
            half = _q(tv * rate / 200)
            igst, cgst, sgst = ZERO, half, half
        else:
            igst, cgst, sgst = _q(tv * rate / 100), ZERO, ZERO

        b_inv_raw = _format_inv(inv_parts, rng, unusual=(spec.profile == "unusual_inv"))
        g_inv_raw = _format_inv(inv_parts, rng, unusual=(spec.profile == "unusual_inv"))

        b_dict = {
            "gstin": gstin.lower() if rng.random() < 0.2 else gstin,
            "supplier_name": name,
            "invoice_no": b_inv_raw,
            "invoice_date": _format_date(dt, rng),
            "taxable_value": _format_amount(tv, rng),
            "igst": _format_amount(igst, rng, allow_blank_zero=True),
            "cgst": _format_amount(cgst, rng, allow_blank_zero=True),
            "sgst": _format_amount(sgst, rng, allow_blank_zero=True),
            "cess": _format_amount(cess, rng, allow_blank_zero=True),
        }

        if spec.profile == "max_size":
            b_dict["supplier_name"] = f"{name} - " + ("Synthetic Long Vendor Description " * 105)

        mode = spec.profile
        if mode in ("clean", "unusual_inv", "max_size"):
            action = "match"
        elif mode == "all_mismatch":
            action = rng.choice(("value", "taxhead", "missing2b", "dup")) if idx > 0 else "value"
        elif mode == "mostly_match":
            r = rng.random()
            action = "match" if r < 0.75 else rng.choice(("value", "taxhead", "missing2b", "typo"))
        elif mode == "mostly_missing":
            action = "missing2b" if rng.random() < 0.8 else "match"
        elif mode == "high_dup":
            action = "dup" if (idx > 0 and rng.random() < 0.45) else "match"
        else:  # mixed
            r = rng.random()
            if r < 0.45:
                action = "match"
            elif r < 0.58:
                action = "value"
            elif r < 0.68:
                action = "taxhead"
            elif r < 0.78:
                action = "missing2b"
            elif r < 0.86 and len(reg_rows) > 0:
                action = "dup"
            elif r < 0.93:
                action = "typo"
            else:
                action = "invalid"

        if action == "dup" and reg_rows:
            src = dict(rng.choice(reg_rows))
            src["invoice_no"] = src["invoice_no"].lower().replace("-", "/")
            reg_rows.append(src)
            continue

        if action == "invalid":
            bad_choice = idx % 4
            if bad_choice == 0:
                b_dict["gstin"] = gstin[:14] + ("0" if gstin[14] != "0" else "1")
            elif bad_choice == 1:
                b_dict["taxable_value"] = f"-{tv:.2f}"
            elif bad_choice == 2:
                b_dict["invoice_date"] = "31-02-2026"
            else:
                b_dict["invoice_no"] = "///"
            reg_rows.append(b_dict)
            continue

        reg_rows.append(b_dict)
        if action == "missing2b":
            continue

        g_dict = {
            "gstin": gstin,
            "supplier_name": name,
            "invoice_no": g_inv_raw,
            "invoice_date": _format_date(dt, rng),
            "taxable_value": _format_amount(tv, rng),
            "igst": _format_amount(igst, rng, allow_blank_zero=True),
            "cgst": _format_amount(cgst, rng, allow_blank_zero=True),
            "sgst": _format_amount(sgst, rng, allow_blank_zero=True),
            "cess": _format_amount(cess, rng, allow_blank_zero=True),
        }

        if action == "value":
            delta = Decimal(rng.randint(200, 50_000)) / 100
            if intra:
                g_dict["cgst"] = f"{cgst + delta:.2f}"
            else:
                g_dict["igst"] = f"{igst + delta:.2f}"
        elif action == "taxhead":
            tot_tax = igst + cgst + sgst
            if tot_tax > Decimal("2.00"):
                if igst > ZERO:
                    half_t = _q(tot_tax / 2)
                    g_dict["igst"] = "0.00"
                    g_dict["cgst"] = f"{half_t:.2f}"
                    g_dict["sgst"] = f"{tot_tax - half_t:.2f}"
                else:
                    g_dict["igst"] = f"{tot_tax:.2f}"
                    g_dict["cgst"] = "0.00"
                    g_dict["sgst"] = "0.00"
            else:
                g_dict["taxable_value"] = f"{tv + Decimal('100.00'):.2f}"
        elif action == "typo":
            # Mutate last digit of seq_counter to create distance=1 within 3 days
            last = inv_parts[2][-1]
            rep_d = str((int(last) + 1) % 10)
            mut_parts = (inv_parts[0], inv_parts[1], inv_parts[2][:-1] + rep_d)
            g_dict["invoice_no"] = _format_inv(mut_parts, rng)
            g_dict["invoice_date"] = _format_date(dt + timedelta(days=rng.randint(0, 3)), rng)

        g2b_rows.append(g_dict)

    # Ensure gstr2b is never empty when spec is valid (add 1 extra 2B-only row if needed)
    if not g2b_rows or spec.profile in ("mostly_missing", "mixed"):
        extra_cnt = 1 if not g2b_rows else max(1, spec.rows // 20)
        for _ in range(min(extra_cnt, 500 - len(g2b_rows))):
            gstin, name, intra, prefix = rng.choice(vendors)
            seq_counter += 7
            tv = Decimal(rng.randint(50_000, 500_000)) / 100
            igst = _q(tv * Decimal("0.18")) if not intra else ZERO
            cgst = _q(tv * Decimal("0.09")) if intra else ZERO
            sgst = cgst
            g2b_rows.append(
                {
                    "gstin": gstin,
                    "supplier_name": name,
                    "invoice_no": f"{prefix}-EX-{seq_counter}",
                    "invoice_date": _format_date(period_start + timedelta(days=5), rng),
                    "taxable_value": f"{tv:.2f}",
                    "igst": f"{igst:.2f}",
                    "cgst": f"{cgst:.2f}",
                    "sgst": f"{sgst:.2f}",
                    "cess": "0.00",
                }
            )

    # Shuffle ordering differently between books and 2B for >1 row
    if len(reg_rows) > 1 and spec.profile != "clean":
        rng.shuffle(reg_rows)
    if len(g2b_rows) > 1:
        rng.shuffle(g2b_rows)

    cols = ["gstin", "supplier_name", "invoice_no", "invoice_date", "taxable_value", "igst", "cgst", "sgst", "cess"]
    portal_hdr = [
        "GSTIN of supplier",
        "Trade/Legal name",
        "Invoice number",
        "Invoice Date",
        "Taxable Value (₹)",
        "Integrated Tax(₹)",
        "Central Tax(₹)",
        "State/UT Tax(₹)",
        "Cess(₹)",
    ]

    def _dump(rows: list[dict[str, str]]) -> bytes:
        buf = io.StringIO()
        lineterm = "\r\n" if spec.quoting == "crlf" else "\n"
        qmode = csv.QUOTE_ALL if spec.quoting == "all" else csv.QUOTE_MINIMAL
        w = csv.writer(buf, lineterminator=lineterm, quoting=qmode)
        w.writerow(portal_hdr if spec.quoting == "portal" else cols)
        for r in rows:
            w.writerow([r[c] for c in cols])
        return buf.getvalue().encode("utf-8")

    case_dir = out_inputs_dir / spec.name
    case_dir.mkdir(parents=True, exist_ok=True)
    reg_p = case_dir / "purchase_register.csv"
    g2b_p = case_dir / "gstr2b.csv"
    reg_p.write_bytes(_dump(reg_rows))
    g2b_p.write_bytes(_dump(g2b_rows))

    expected = oracle_reconcile(reg_p, g2b_p)
    out_expected_dir.mkdir(parents=True, exist_ok=True)
    (out_expected_dir / f"{spec.name}.json").write_text(json.dumps(expected, indent=1), encoding="utf-8")
    return {
        "name": spec.name,
        "rows_reg": len(reg_rows),
        "rows_2b": len(g2b_rows),
        "bytes_reg": reg_p.stat().st_size,
        "bytes_2b": g2b_p.stat().st_size,
        "seed": spec.seed,
        "profile": spec.profile,
        "quoting": spec.quoting,
        "category_counts": expected["category_counts"],
    }
