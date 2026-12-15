"""Independent GST GSTR-2B vs Purchase Register Reconciliation Oracle.

IMPORTANT:
- Zero imports from `itc_guard` or `rapidfuzz` (pure Python standard library only).
- Implements the documented ITC Guard specification (AGENTS.md & docs/RUBRIC.md) from first principles
  using exact `decimal.Decimal` arithmetic (ROUND_HALF_UP to 2 decimal places).
- Also computes per-row taxable value, IGST, CGST, SGST, Cess, and total tax differences for
  independent financial auditing.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

TWO_DP = Decimal("0.01")
ZERO = Decimal("0.00")
TOLERANCE = Decimal("1.00")
MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 500
MAX_EDIT_DIST = 2
MAX_DAYS_APART = 7

DISCLAIMER = (
    "Reconciliation assessment against GSTR-2B, not a determination of legal ITC eligibility "
    "(s.16/17 conditions not checked)."
)

GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_PATTERN = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
DECIMAL_PATTERN = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
DATE_YMD = re.compile(r"^(\d{4})([-/.])(\d{1,2})\2(\d{1,2})$")
DATE_DMY = re.compile(r"^(\d{1,2})([-/.])(\d{1,2})\2(\d{4})$")

CANONICAL_REQUIRED = (
    "gstin",
    "supplier_name",
    "invoice_no",
    "invoice_date",
    "taxable_value",
    "igst",
    "cgst",
    "sgst",
)
CANONICAL_ALL = (*CANONICAL_REQUIRED, "cess")

HEADER_MAP = {
    "gstin": "gstin",
    "gstinofsupplier": "gstin",
    "suppliername": "supplier_name",
    "tradelegalname": "supplier_name",
    "invoiceno": "invoice_no",
    "invoicenumber": "invoice_no",
    "invoicedate": "invoice_date",
    "taxablevalue": "taxable_value",
    "igst": "igst",
    "integratedtax": "igst",
    "cgst": "cgst",
    "centraltax": "cgst",
    "sgst": "sgst",
    "stateuttax": "sgst",
    "cess": "cess",
}


def oracle_header_key(raw_header: str) -> str:
    """Normalise header to lowercase alphanumerics after stripping currency annotations."""
    s = raw_header.strip().lstrip("\ufeff").lower()
    s = re.sub(r"\(\s*(?:₹|rs\.?|inr)\s*\)", "", s, flags=re.IGNORECASE)
    s = s.replace("₹", "")
    s = re.sub(r"\b(?:rs\.?(?!\w)|inr\b)", "", s, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]", "", s)


def oracle_gstin_check_char(first14: str) -> str:
    """Independent right-to-left Luhn mod-36 check digit per GSTN specification."""
    factor = 2
    total = 0
    for ch in reversed(first14):
        code = GSTIN_CHARS.index(ch)
        prod = code * factor
        total += (prod // 36) + (prod % 36)
        factor = 1 if factor == 2 else 2
    return GSTIN_CHARS[(36 - (total % 36)) % 36]


def oracle_validate_gstin(gstin_norm: str) -> str | None:
    if not gstin_norm:
        return "empty gstin"
    if not GSTIN_PATTERN.match(gstin_norm):
        return "invalid gstin format"
    if oracle_gstin_check_char(gstin_norm[:14]) != gstin_norm[14]:
        return "invalid gstin check digit"
    return None


def oracle_levenshtein(a: str, b: str) -> int:
    """Pure Python Wagner-Fischer Levenshtein edit distance."""
    if a == b:
        return 0
    m, n = len(a), len(b)
    if m == 0:
        return n
    if n == 0:
        return m
    prev = list(range(n + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def oracle_round2(d: Decimal) -> Decimal:
    return d.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def oracle_parse_amount(raw: str) -> tuple[Decimal | None, str | None]:
    """Return (rounded Decimal or None if blank, error_reason or None)."""
    s = raw.strip()
    if not s:
        return None, None
    if s.startswith("?") and len(s) > 1 and s[1].isdigit():
        s = s[1:]
    sign = ""
    if s and s[0] in "+-":
        sign = s[0]
        s = s[1:].lstrip()
    s = re.sub(r"^(?:₹|rs\.?|inr)\s*", "", s, flags=re.IGNORECASE)
    s = s.replace("₹", "").replace(",", "").strip()
    if not s:
        if sign:
            return None, "not a number"
        return None, None
    s = sign + s
    if not DECIMAL_PATTERN.match(s):
        return None, "not a number"
    val = oracle_round2(Decimal(s))
    if val < ZERO:
        return None, "negative amount"
    return val, None


def oracle_parse_date(raw: str) -> tuple[date | None, str | None]:
    s = raw.strip()
    if not s:
        return None, None
    m1 = DATE_YMD.match(s)
    if m1:
        y, mo, d = int(m1.group(1)), int(m1.group(3)), int(m1.group(4))
    else:
        m2 = DATE_DMY.match(s)
        if not m2:
            return None, "invalid date format"
        d, mo, y = int(m2.group(1)), int(m2.group(3)), int(m2.group(4))
    try:
        return date(y, mo, d), None
    except ValueError:
        return None, "impossible date"


@dataclass
class OracleRow:
    file: str
    excel_row: int
    raw: dict[str, str]
    gstin: str
    invoice_no: str
    invoice_date: date | None
    taxable_value: Decimal | None
    igst: Decimal | None
    cgst: Decimal | None
    sgst: Decimal | None
    cess: Decimal | None
    problems: list[str] = field(default_factory=list)

    @property
    def ref(self) -> str:
        return f"{self.file}:{self.excel_row}"

    @property
    def valid(self) -> bool:
        return not self.problems

    @property
    def key(self) -> tuple[str, str]:
        return (self.gstin, self.invoice_no)

    @property
    def total_tax(self) -> Decimal:
        assert self.igst is not None and self.cgst is not None and self.sgst is not None and self.cess is not None
        return self.igst + self.cgst + self.sgst + self.cess


@dataclass
class OracleItem:
    id: str
    category: str
    books_ref: str | None
    gstr2b_ref: str | None
    gstin: str
    invoice_no: str
    invoice_no_raw: str
    books_taxable: Decimal | None
    gstr2b_taxable: Decimal | None
    books_igst: Decimal | None
    gstr2b_igst: Decimal | None
    books_cgst: Decimal | None
    gstr2b_cgst: Decimal | None
    books_sgst: Decimal | None
    gstr2b_sgst: Decimal | None
    books_cess: Decimal | None
    gstr2b_cess: Decimal | None
    books_tax: Decimal | None
    gstr2b_tax: Decimal | None
    itc_supported_by_2b: Decimal
    at_risk: Decimal
    action: str | None
    candidate_refs: tuple[str, ...] = ()

    @property
    def total_tax_diff(self) -> Decimal | None:
        if self.books_tax is None or self.gstr2b_tax is None:
            return None
        return self.gstr2b_tax - self.books_tax


def _has_unclosed_quote(text: str) -> bool:
    in_q = False
    i = 0
    while i < len(text):
        if text[i] == '"':
            if in_q and i + 1 < len(text) and text[i + 1] == '"':
                i += 2
                continue
            in_q = not in_q
        i += 1
    return in_q


def oracle_read_csv(path: Path) -> tuple[list[OracleRow] | None, dict | None]:
    raw_bytes = path.read_bytes()
    name = path.name
    if len(raw_bytes) > MAX_BYTES:
        return None, {"code": "file_too_large", "file": name}
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw_bytes.decode("cp1252")
        except UnicodeDecodeError:
            return None, {"code": "malformed_csv", "file": name}

    if "\x00" in text or _has_unclosed_quote(text):
        return None, {"code": "malformed_csv", "file": name}
    try:
        recs = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error:
        return None, {"code": "malformed_csv", "file": name}

    non_blank = [(idx + 1, r) for idx, r in enumerate(recs) if any(c.strip() for c in r)]
    if not non_blank:
        return None, {"code": "empty_file", "file": name}

    def columns(cells: list[str]) -> dict[str, int]:
        found: dict[str, int] = {}
        for i, cell in enumerate(cells):
            canon = HEADER_MAP.get(oracle_header_key(cell))
            if canon is not None and canon not in found:
                found[canon] = i
        return found

    # Header = first of the first 10 non-blank records (alone, then joined with the next record,
    # lower cell first) holding every required column; title rows above it are skipped.
    tries = []
    for k in range(min(10, len(non_blank))):
        tries.append((non_blank[k][1], k + 1))
        if k + 1 < min(10, len(non_blank)):
            top, low = non_blank[k][1], non_blank[k + 1][1]
            joined = [
                low[j] if j < len(low) and low[j].strip() else (top[j] if j < len(top) else "")
                for j in range(max(len(top), len(low)))
            ]
            tries.append((joined, k + 2))
    complete = [(columns(c), s) for c, s in tries if all(r in columns(c) for r in CANONICAL_REQUIRED)]
    if complete:
        col_idx, first_data = complete[0]
    else:
        col_idx = max((columns(c) for c, _ in tries), key=lambda f: sum(r in f for r in CANONICAL_REQUIRED))
        first_data = 1

    missing = [c for c in CANONICAL_REQUIRED if c not in col_idx]
    if missing:
        return None, {"code": "missing_column", "file": name, "missing": missing}
    data_recs = non_blank[first_data:]
    if len(data_recs) > MAX_ROWS:
        return None, {"code": "too_many_rows", "file": name}

    parsed: list[OracleRow] = []
    for excel_row, rec in data_recs:
        raw = {c: (rec[col_idx[c]] if c in col_idx and col_idx[c] < len(rec) else "") for c in CANONICAL_ALL}
        probs: list[str] = []
        gstin = raw["gstin"].strip().upper()
        g_err = oracle_validate_gstin(gstin)
        if g_err:
            probs.append(g_err)
        inv = re.sub(r"[^A-Z0-9]", "", raw["invoice_no"].upper())
        if not raw["invoice_no"].strip() or not inv:
            probs.append("invalid invoice_no")
        dt, d_err = oracle_parse_date(raw["invoice_date"])
        if d_err:
            probs.append(d_err)
        elif dt is None:
            probs.append("empty invoice_date")

        vals: dict[str, Decimal | None] = {}
        for col in ("taxable_value", "igst", "cgst", "sgst", "cess"):
            v, a_err = oracle_parse_amount(raw[col])
            if a_err:
                probs.append(f"{col}: {a_err}")
            elif v is None:
                if col == "taxable_value":
                    probs.append("empty taxable_value")
                else:
                    v = ZERO
            elif col == "taxable_value" and v == ZERO:
                probs.append("zero taxable_value")
            vals[col] = v

        parsed.append(
            OracleRow(
                file=name,
                excel_row=excel_row,
                raw=raw,
                gstin=gstin,
                invoice_no=inv,
                invoice_date=dt,
                taxable_value=vals["taxable_value"],
                igst=vals["igst"],
                cgst=vals["cgst"],
                sgst=vals["sgst"],
                cess=vals["cess"],
                problems=probs,
            )
        )
    return parsed, None


def _within1(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) <= TOLERANCE


def _amounts_within1(b: OracleRow, g: OracleRow) -> bool:
    return all(
        _within1(bv, gv)
        for bv, gv in (
            (b.taxable_value, g.taxable_value),
            (b.igst, g.igst),
            (b.cgst, g.cgst),
            (b.sgst, g.sgst),
            (b.cess, g.cess),
        )
    )


def _fmt(v: Decimal | None) -> str | None:
    return None if v is None else f"{v:.2f}"


def oracle_reconcile(
    register_path: str | Path,
    gstr2b_path: str | Path,
    confirmations: Mapping[str, str] | None = None,
) -> dict:
    reg_p, g2b_p = Path(register_path), Path(gstr2b_path)
    books_rows, stop = oracle_read_csv(reg_p)
    if stop is not None:
        return {"status": "stopped", "stop": stop, "items": [], "totals": None, "category_counts": None}
    g2b_rows, stop = oracle_read_csv(g2b_p)
    if stop is not None:
        return {"status": "stopped", "stop": stop, "items": [], "totals": None, "category_counts": None}

    assert books_rows is not None and g2b_rows is not None
    conf = dict(confirmations or {})

    books_items: dict[int, OracleItem] = {}
    g2b_items: dict[int, OracleItem] = {}

    def _dup_key(r: OracleRow):
        # Spec: the first copy (earliest Excel row) of a duplicated key is the one used.
        return r.excel_row

    # 1. Validate 2B & deduplicate 2B (first copy is primary)
    g_groups: dict[tuple[str, str], list[OracleRow]] = {}
    for g in g2b_rows:
        if not g.valid:
            g2b_items[g.excel_row] = OracleItem(
                id=f"2B-{g.excel_row}",
                category="INVALID_ROW",
                books_ref=None,
                gstr2b_ref=g.ref,
                gstin=g.gstin,
                invoice_no=g.invoice_no,
                invoice_no_raw=g.raw["invoice_no"],
                books_taxable=None,
                gstr2b_taxable=None,
                books_igst=None,
                gstr2b_igst=None,
                books_cgst=None,
                gstr2b_cgst=None,
                books_sgst=None,
                gstr2b_sgst=None,
                books_cess=None,
                gstr2b_cess=None,
                books_tax=None,
                gstr2b_tax=None,
                itc_supported_by_2b=ZERO,
                at_risk=ZERO,
                action=None,
            )
        else:
            g_groups.setdefault(g.key, []).append(g)

    g_first: dict[tuple[str, str], OracleRow] = {}
    for key, group in g_groups.items():
        primary = min(group, key=_dup_key)
        g_first[key] = primary
        for g in group:
            if g.excel_row != primary.excel_row:
                g2b_items[g.excel_row] = OracleItem(
                    id=f"2B-{g.excel_row}",
                    category="INVALID_ROW",
                    books_ref=None,
                    gstr2b_ref=g.ref,
                    gstin=g.gstin,
                    invoice_no=g.invoice_no,
                    invoice_no_raw=g.raw["invoice_no"],
                    books_taxable=None,
                    gstr2b_taxable=None,
                    books_igst=None,
                    gstr2b_igst=None,
                    books_cgst=None,
                    gstr2b_cgst=None,
                    books_sgst=None,
                    gstr2b_sgst=None,
                    books_cess=None,
                    gstr2b_cess=None,
                    books_tax=None,
                    gstr2b_tax=None,
                    itc_supported_by_2b=ZERO,
                    at_risk=ZERO,
                    action=None,
                )

    # 2. Validate books & deduplicate books (first copy is primary)
    b_groups: dict[tuple[str, str], list[OracleRow]] = {}
    live_books: list[OracleRow] = []
    for b in books_rows:
        if not b.valid:
            books_items[b.excel_row] = OracleItem(
                id=f"PR-{b.excel_row}",
                category="INVALID_ROW",
                books_ref=b.ref,
                gstr2b_ref=None,
                gstin=b.gstin,
                invoice_no=b.invoice_no,
                invoice_no_raw=b.raw["invoice_no"],
                books_taxable=None,
                gstr2b_taxable=None,
                books_igst=None,
                gstr2b_igst=None,
                books_cgst=None,
                gstr2b_cgst=None,
                books_sgst=None,
                gstr2b_sgst=None,
                books_cess=None,
                gstr2b_cess=None,
                books_tax=None,
                gstr2b_tax=None,
                itc_supported_by_2b=ZERO,
                at_risk=ZERO,
                action=None,
            )
        else:
            b_groups.setdefault(b.key, []).append(b)

    for group in b_groups.values():
        primary = min(group, key=_dup_key)
        live_books.append(primary)
        for b in group:
            if b.excel_row != primary.excel_row:
                books_items[b.excel_row] = OracleItem(
                    id=f"PR-{b.excel_row}",
                    category="DUPLICATE_IN_BOOKS",
                    books_ref=b.ref,
                    gstr2b_ref=None,
                    gstin=b.gstin,
                    invoice_no=b.invoice_no,
                    invoice_no_raw=b.raw["invoice_no"],
                    books_taxable=b.taxable_value,
                    gstr2b_taxable=None,
                    books_igst=b.igst,
                    gstr2b_igst=None,
                    books_cgst=b.cgst,
                    gstr2b_cgst=None,
                    books_sgst=b.sgst,
                    gstr2b_sgst=None,
                    books_cess=b.cess,
                    gstr2b_cess=None,
                    books_tax=b.total_tax,
                    gstr2b_tax=None,
                    itc_supported_by_2b=ZERO,
                    at_risk=b.total_tax,
                    action="reversal_entry",
                )
    live_books.sort(key=lambda r: r.excel_row)

    # 3. Exact key matching
    used_g: set[int] = set()
    unmatched_b: list[OracleRow] = []
    for b in live_books:
        g = g_first.get(b.key)
        if g is None:
            unmatched_b.append(b)
            continue
        used_g.add(g.excel_row)
        btax, gtax = b.total_tax, g.total_tax
        if _amounts_within1(b, g):
            cat, sup, risk, act = "MATCHED", btax, ZERO, None
        elif _within1(btax, gtax) and not _within1(b.igst, g.igst):
            cat, sup, risk, act = "TAX_HEAD_MISMATCH", ZERO, btax, "vendor_email"
        else:
            sup = min(btax, gtax)
            cat, risk, act = "VALUE_MISMATCH", btax - sup, "vendor_email"
        books_items[b.excel_row] = OracleItem(
            id=f"PR-{b.excel_row}",
            category=cat,
            books_ref=b.ref,
            gstr2b_ref=g.ref,
            gstin=b.gstin,
            invoice_no=b.invoice_no,
            invoice_no_raw=b.raw["invoice_no"],
            books_taxable=b.taxable_value,
            gstr2b_taxable=g.taxable_value,
            books_igst=b.igst,
            gstr2b_igst=g.igst,
            books_cgst=b.cgst,
            gstr2b_cgst=g.cgst,
            books_sgst=b.sgst,
            gstr2b_sgst=g.sgst,
            books_cess=b.cess,
            gstr2b_cess=g.cess,
            books_tax=btax,
            gstr2b_tax=gtax,
            itc_supported_by_2b=sup,
            at_risk=risk,
            action=act,
        )

    # 4. Probable & Ambiguous matching
    open_g = [g for g in g_first.values() if g.excel_row not in used_g]
    b_map = {b.excel_row: b for b in unmatched_b}
    g_map = {g.excel_row: g for g in open_g}
    edges: dict[tuple[int, int], int] = {}
    for b in unmatched_b:
        for g in open_g:
            if b.gstin != g.gstin:
                continue
            if abs((b.invoice_date - g.invoice_date).days) > MAX_DAYS_APART:
                continue
            if not _amounts_within1(b, g):
                continue
            dist = oracle_levenshtein(b.invoice_no, g.invoice_no)
            if 1 <= dist <= MAX_EDIT_DIST:
                edges[(b.excel_row, g.excel_row)] = dist

    rem_b = set(b_map)
    rem_g = set(g_map)
    probable: dict[int, OracleRow] = {}
    while True:
        best_b: dict[int, tuple[int, list[int]]] = {}
        best_g: dict[int, tuple[int, list[int]]] = {}
        for (br, gr), d in edges.items():
            if br not in rem_b or gr not in rem_g:
                continue
            if br not in best_b or d < best_b[br][0]:
                best_b[br] = (d, [gr])
            elif d == best_b[br][0]:
                best_b[br][1].append(gr)
            if gr not in best_g or d < best_g[gr][0]:
                best_g[gr] = (d, [br])
            elif d == best_g[gr][0]:
                best_g[gr][1].append(br)
        progressed = False
        for br in sorted(best_b):
            d, gs = best_b[br]
            if len(gs) == 1:
                gr = gs[0]
                gd, bs = best_g[gr]
                if gd == d and len(bs) == 1 and bs[0] == br:
                    probable[br] = g_map[gr]
                    rem_b.remove(br)
                    rem_g.remove(gr)
                    progressed = True
        if not progressed:
            break

    ambiguous: dict[int, list[OracleRow]] = {}
    for br in sorted(rem_b):
        cands = [(d, gr) for (b_r, gr), d in edges.items() if b_r == br and gr in rem_g]
        if cands:
            md = min(d for d, _ in cands)
            ambiguous[br] = sorted((g_map[gr] for d, gr in cands if d == md), key=lambda x: x.excel_row)

    for br, g in probable.items():
        b = b_map[br]
        iid = f"PR-{br}"
        ch = conf.get(iid)
        if ch is None:
            used_g.add(g.excel_row)
            books_items[br] = OracleItem(
                id=iid,
                category="PROBABLE_MATCH",
                books_ref=b.ref,
                gstr2b_ref=g.ref,
                gstin=b.gstin,
                invoice_no=b.invoice_no,
                invoice_no_raw=b.raw["invoice_no"],
                books_taxable=b.taxable_value,
                gstr2b_taxable=g.taxable_value,
                books_igst=b.igst,
                gstr2b_igst=g.igst,
                books_cgst=b.cgst,
                gstr2b_cgst=g.cgst,
                books_sgst=b.sgst,
                gstr2b_sgst=g.sgst,
                books_cess=b.cess,
                gstr2b_cess=g.cess,
                books_tax=b.total_tax,
                gstr2b_tax=g.total_tax,
                itc_supported_by_2b=ZERO,
                at_risk=b.total_tax,
                action="ask_user",
                candidate_refs=(g.ref,),
            )
        elif ch.lower() == "none":
            books_items[br] = OracleItem(
                id=iid,
                category="MISSING_IN_2B",
                books_ref=b.ref,
                gstr2b_ref=None,
                gstin=b.gstin,
                invoice_no=b.invoice_no,
                invoice_no_raw=b.raw["invoice_no"],
                books_taxable=b.taxable_value,
                gstr2b_taxable=None,
                books_igst=b.igst,
                gstr2b_igst=None,
                books_cgst=b.cgst,
                gstr2b_cgst=None,
                books_sgst=b.sgst,
                gstr2b_sgst=None,
                books_cess=b.cess,
                gstr2b_cess=None,
                books_tax=b.total_tax,
                gstr2b_tax=None,
                itc_supported_by_2b=ZERO,
                at_risk=b.total_tax,
                action="vendor_email",
            )
        else:
            used_g.add(g.excel_row)
            books_items[br] = OracleItem(
                id=iid,
                category="PROBABLE_MATCH",
                books_ref=b.ref,
                gstr2b_ref=g.ref,
                gstin=b.gstin,
                invoice_no=b.invoice_no,
                invoice_no_raw=b.raw["invoice_no"],
                books_taxable=b.taxable_value,
                gstr2b_taxable=g.taxable_value,
                books_igst=b.igst,
                gstr2b_igst=g.igst,
                books_cgst=b.cgst,
                gstr2b_cgst=g.cgst,
                books_sgst=b.sgst,
                gstr2b_sgst=g.sgst,
                books_cess=b.cess,
                gstr2b_cess=g.cess,
                books_tax=b.total_tax,
                gstr2b_tax=g.total_tax,
                itc_supported_by_2b=b.total_tax,
                at_risk=ZERO,
                action=None,
                candidate_refs=(g.ref,),
            )

    for br, gs in ambiguous.items():
        b = b_map[br]
        iid = f"PR-{br}"
        crefs = tuple(g.ref for g in gs)
        cmap = {g.ref: g for g in gs}
        ch = conf.get(iid)
        if ch is None:
            books_items[br] = OracleItem(
                id=iid,
                category="AMBIGUOUS_MATCH",
                books_ref=b.ref,
                gstr2b_ref=None,
                gstin=b.gstin,
                invoice_no=b.invoice_no,
                invoice_no_raw=b.raw["invoice_no"],
                books_taxable=b.taxable_value,
                gstr2b_taxable=None,
                books_igst=b.igst,
                gstr2b_igst=None,
                books_cgst=b.cgst,
                gstr2b_cgst=None,
                books_sgst=b.sgst,
                gstr2b_sgst=None,
                books_cess=b.cess,
                gstr2b_cess=None,
                books_tax=b.total_tax,
                gstr2b_tax=None,
                itc_supported_by_2b=ZERO,
                at_risk=b.total_tax,
                action="ask_user",
                candidate_refs=crefs,
            )
        elif ch.lower() == "none":
            books_items[br] = OracleItem(
                id=iid,
                category="MISSING_IN_2B",
                books_ref=b.ref,
                gstr2b_ref=None,
                gstin=b.gstin,
                invoice_no=b.invoice_no,
                invoice_no_raw=b.raw["invoice_no"],
                books_taxable=b.taxable_value,
                gstr2b_taxable=None,
                books_igst=b.igst,
                gstr2b_igst=None,
                books_cgst=b.cgst,
                gstr2b_cgst=None,
                books_sgst=b.sgst,
                gstr2b_sgst=None,
                books_cess=b.cess,
                gstr2b_cess=None,
                books_tax=b.total_tax,
                gstr2b_tax=None,
                itc_supported_by_2b=ZERO,
                at_risk=b.total_tax,
                action="vendor_email",
            )
        elif ch in cmap:
            cg = cmap[ch]
            used_g.add(cg.excel_row)
            books_items[br] = OracleItem(
                id=iid,
                category="AMBIGUOUS_MATCH",
                books_ref=b.ref,
                gstr2b_ref=cg.ref,
                gstin=b.gstin,
                invoice_no=b.invoice_no,
                invoice_no_raw=b.raw["invoice_no"],
                books_taxable=b.taxable_value,
                gstr2b_taxable=cg.taxable_value,
                books_igst=b.igst,
                gstr2b_igst=cg.igst,
                books_cgst=b.cgst,
                gstr2b_cgst=cg.cgst,
                books_sgst=b.sgst,
                gstr2b_sgst=cg.sgst,
                books_cess=b.cess,
                gstr2b_cess=cg.cess,
                books_tax=b.total_tax,
                gstr2b_tax=cg.total_tax,
                itc_supported_by_2b=b.total_tax,
                at_risk=ZERO,
                action=None,
                candidate_refs=crefs,
            )

    # 5. Remaining unmatched
    for b in unmatched_b:
        if b.excel_row not in books_items:
            books_items[b.excel_row] = OracleItem(
                id=f"PR-{b.excel_row}",
                category="MISSING_IN_2B",
                books_ref=b.ref,
                gstr2b_ref=None,
                gstin=b.gstin,
                invoice_no=b.invoice_no,
                invoice_no_raw=b.raw["invoice_no"],
                books_taxable=b.taxable_value,
                gstr2b_taxable=None,
                books_igst=b.igst,
                gstr2b_igst=None,
                books_cgst=b.cgst,
                gstr2b_cgst=None,
                books_sgst=b.sgst,
                gstr2b_sgst=None,
                books_cess=b.cess,
                gstr2b_cess=None,
                books_tax=b.total_tax,
                gstr2b_tax=None,
                itc_supported_by_2b=ZERO,
                at_risk=b.total_tax,
                action="vendor_email",
            )

    for g in g_first.values():
        if g.excel_row not in used_g:
            g2b_items[g.excel_row] = OracleItem(
                id=f"2B-{g.excel_row}",
                category="MISSING_IN_BOOKS",
                books_ref=None,
                gstr2b_ref=g.ref,
                gstin=g.gstin,
                invoice_no=g.invoice_no,
                invoice_no_raw=g.raw["invoice_no"],
                books_taxable=None,
                gstr2b_taxable=g.taxable_value,
                books_igst=None,
                gstr2b_igst=g.igst,
                books_cgst=None,
                gstr2b_cgst=g.cgst,
                books_sgst=None,
                gstr2b_sgst=g.sgst,
                books_cess=None,
                gstr2b_cess=g.cess,
                books_tax=None,
                gstr2b_tax=g.total_tax,
                itc_supported_by_2b=ZERO,
                at_risk=ZERO,
                action=None,
            )

    all_items = [books_items[r] for r in sorted(books_items)] + [g2b_items[r] for r in sorted(g2b_items)]

    def _sum_ids(pairs: list[tuple[str, Decimal]]) -> dict:
        return {"amount": f"{sum((a for _, a in pairs), ZERO):.2f}", "item_ids": [i for i, _ in pairs]}

    totals = {
        "books_itc": _sum_ids(
            [(it.id, it.books_tax) for it in all_items if it.books_ref and it.category != "INVALID_ROW"]
        ),
        "gstr2b_itc": _sum_ids(
            [(it.id, it.gstr2b_tax) for it in all_items if it.gstr2b_tax is not None and it.category != "INVALID_ROW"]
        ),
        "itc_supported_by_2b": _sum_ids(
            [(it.id, it.itc_supported_by_2b) for it in all_items if it.itc_supported_by_2b > ZERO]
        ),
        "at_risk": _sum_ids([(it.id, it.at_risk) for it in all_items if it.at_risk > ZERO]),
        "held_pending_confirmation": _sum_ids(
            [
                (it.id, it.books_tax)
                for it in all_items
                if it.category in ("PROBABLE_MATCH", "AMBIGUOUS_MATCH") and it.action == "ask_user"
            ]
        ),
    }

    cats = {
        "INVALID_ROW": 0,
        "DUPLICATE_IN_BOOKS": 0,
        "MATCHED": 0,
        "TAX_HEAD_MISMATCH": 0,
        "VALUE_MISMATCH": 0,
        "PROBABLE_MATCH": 0,
        "AMBIGUOUS_MATCH": 0,
        "MISSING_IN_2B": 0,
        "MISSING_IN_BOOKS": 0,
    }
    for it in all_items:
        cats[it.category] += 1

    item_dicts = []
    for it in all_items:
        d = {
            "id": it.id,
            "category": it.category,
            "books_ref": it.books_ref,
            "gstr2b_ref": it.gstr2b_ref,
            "gstin": it.gstin,
            "invoice_no": it.invoice_no,
            "invoice_no_raw": it.invoice_no_raw,
            "books_tax": _fmt(it.books_tax),
            "gstr2b_tax": _fmt(it.gstr2b_tax),
            "itc_supported_by_2b": _fmt(it.itc_supported_by_2b),
            "at_risk": _fmt(it.at_risk),
            "action": it.action,
            # Extra oracle audit fields (taxable, heads, diffs):
            "books_taxable": _fmt(it.books_taxable),
            "gstr2b_taxable": _fmt(it.gstr2b_taxable),
            "books_igst": _fmt(it.books_igst),
            "gstr2b_igst": _fmt(it.gstr2b_igst),
            "books_cgst": _fmt(it.books_cgst),
            "gstr2b_cgst": _fmt(it.gstr2b_cgst),
            "books_sgst": _fmt(it.books_sgst),
            "gstr2b_sgst": _fmt(it.gstr2b_sgst),
            "total_tax_diff": _fmt(it.total_tax_diff),
        }
        if it.candidate_refs:
            d["candidate_refs"] = list(it.candidate_refs)
        item_dicts.append(d)

    return {
        "status": "ok",
        "disclaimer": DISCLAIMER,
        "row_counts": {"register": len(books_rows), "gstr2b": len(g2b_rows)},
        "category_counts": cats,
        "totals": totals,
        "items": item_dicts,
    }
