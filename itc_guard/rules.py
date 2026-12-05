"""The 8 categories, applied in the order of decision 4 (AGENTS.md "Categories", decisions 4-8, E8-E16).

classify() is pure: parsed rows in, items out (books items by register row, then 2B items by 2B row).
"""

from __future__ import annotations

from decimal import Decimal

# rapidfuzz 3.14.7, rapidfuzz/distance/Levenshtein_py.py: distance(s1, s2, *, weights=(1, 1, 1),
# processor=None, score_cutoff=None, score_hint=None) -> int; above score_cutoff it returns score_cutoff + 1.
from rapidfuzz.distance import Levenshtein

from itc_guard.normalise import ZERO, within_one_rupee
from itc_guard.report import Item
from itc_guard.validate import ParsedRow

MAX_EDIT_DISTANCE = 2
MAX_DATE_GAP_DAYS = 7

_AMOUNT_LABELS = ("taxable value", "IGST", "CGST", "SGST")
ACTIONS = {
    "DUPLICATE_IN_BOOKS": "reversal_entry",
    "TAX_HEAD_MISMATCH": "vendor_email",
    "VALUE_MISMATCH": "vendor_email",
    "PROBABLE_MATCH": "ask_user",
    "MISSING_IN_2B": "vendor_email",
}
_DEFAULT_ACTION = object()


def _item(
    category: str,
    b: ParsedRow | None,
    g: ParsedRow | None,
    reason: str,
    *,
    books_tax: Decimal | None = None,
    gstr2b_tax: Decimal | None = None,
    claimable: Decimal = ZERO,
    at_risk: Decimal = ZERO,
    action: str | None | object = _DEFAULT_ACTION,
) -> Item:
    """Build an item for a books row b (id PR-<row>) or, when b is None, for a 2B row g (id 2B-<row>)."""
    src = b if b is not None else g
    return Item(
        id=f"PR-{b.row}" if b is not None else f"2B-{g.row}",
        category=category,
        books_ref=b.ref if b is not None else None,
        gstr2b_ref=g.ref if g is not None else None,
        gstin=src.gstin,
        invoice_no=src.invoice_no,
        invoice_no_raw=src.raw["invoice_no"],
        books_tax=books_tax,
        gstr2b_tax=gstr2b_tax,
        claimable=claimable,
        at_risk=at_risk,
        reason=reason,
        action=ACTIONS.get(category) if action is _DEFAULT_ACTION else action,
    )


def _days_apart(b: ParsedRow, g: ParsedRow) -> int:
    return abs((b.invoice_date - g.invoice_date).days)


def _date_note(b: ParsedRow, g: ParsedRow) -> str:
    days = _days_apart(b, g)
    return "" if days == 0 else f"; invoice dates {days} day{'s' if days != 1 else ''} apart"


def _differences(b: ParsedRow, g: ParsedRow, only_over_one: bool) -> list[str]:
    notes = []
    for label, bv, gv in zip(_AMOUNT_LABELS, b.amounts, g.amounts, strict=True):
        diff = gv - bv
        if diff and (not only_over_one or not within_one_rupee(bv, gv)):
            notes.append(f"{label} {abs(diff):.2f} {'higher' if diff > 0 else 'lower'} in 2B")
    return notes


def _key_match(b: ParsedRow, g: ParsedRow) -> Item:
    """Rules 3-5 for a books row whose key is in the 2B. Dates never decide the category (decision 5)."""
    btax, gtax = b.tax, g.tax
    if all(within_one_rupee(x, y) for x, y in zip(b.amounts, g.amounts, strict=True)):
        small = _differences(b, g, only_over_one=False)
        reason = "all amounts equal" if not small else "all amounts within Rs 1 (" + ", ".join(small) + ")"
        return _item(
            "MATCHED", b, g, reason + _date_note(b, g), books_tax=btax, gstr2b_tax=gtax, claimable=btax
        )  # claimable at books tax (E9)
    if within_one_rupee(btax, gtax) and not within_one_rupee(b.igst, g.igst):  # rule 4 (E10)
        reason = (
            f"tax heads differ: books IGST {b.igst:.2f}, CGST+SGST {b.cgst + b.sgst:.2f}; "
            f"2B IGST {g.igst:.2f}, CGST+SGST {g.cgst + g.sgst:.2f}"
        )
        return _item(
            "TAX_HEAD_MISMATCH", b, g, reason + _date_note(b, g), books_tax=btax, gstr2b_tax=gtax, at_risk=btax
        )
    claimable = min(btax, gtax)
    reason = "; ".join(_differences(b, g, only_over_one=True))
    return _item(
        "VALUE_MISMATCH",
        b,
        g,
        reason + _date_note(b, g),
        books_tax=btax,
        gstr2b_tax=gtax,
        claimable=claimable,
        at_risk=btax - claimable,
    )


def _probable_candidate(b: ParsedRow, g: ParsedRow) -> int | None:
    """Edit distance if g qualifies as a probable match for b (rule 6, E12), else None."""
    if _days_apart(b, g) > MAX_DATE_GAP_DAYS:
        return None
    if not all(within_one_rupee(x, y) for x, y in zip(b.amounts, g.amounts, strict=True)):
        return None
    distance = Levenshtein.distance(b.invoice_no, g.invoice_no, score_cutoff=MAX_EDIT_DISTANCE)
    return distance if distance <= MAX_EDIT_DISTANCE else None


def classify(books: list[ParsedRow], gstr2b: list[ParsedRow], confirmed: frozenset[str] = frozenset()) -> list[Item]:
    """Run the 8 rules. `confirmed` holds ids of PROBABLE_MATCH items the user has confirmed."""
    books_items: dict[int, Item] = {}  # books row -> item
    g_items: dict[int, Item] = {}  # 2B row -> item (only unmatched or invalid 2B rows get one)

    # (a) validate. An invalid 2B row is out of matching (decision 7); a later valid copy of a 2B key
    #     is INVALID_ROW "duplicate in 2B" (decision 6). Duplicates count among valid rows only (E8).
    g_first: dict[tuple[str, str], ParsedRow] = {}
    for g in gstr2b:
        if not g.valid:
            g_items[g.row] = _item("INVALID_ROW", None, g, "; ".join(g.problems))
        elif g.key in g_first:
            g_items[g.row] = _item("INVALID_ROW", None, g, f"duplicate in 2B: repeats {g_first[g.key].ref}")
        else:
            g_first[g.key] = g

    # (b) duplicates in books: the first valid copy goes on; each extra copy is at risk (rule 2).
    b_first: dict[tuple[str, str], ParsedRow] = {}
    live_books: list[ParsedRow] = []
    for b in books:
        if not b.valid:
            books_items[b.row] = _item("INVALID_ROW", b, None, "; ".join(b.problems))  # null taxes (E13)
        elif b.key in b_first:
            reason = f"repeats {b_first[b.key].ref}"
            books_items[b.row] = _item("DUPLICATE_IN_BOOKS", b, None, reason, books_tax=b.tax, at_risk=b.tax)
        else:
            b_first[b.key] = b
            live_books.append(b)

    # (c) exact key matches (rules 3-5). Each 2B row is used at most once.
    used_g: set[int] = set()
    unmatched_books: list[ParsedRow] = []
    for b in live_books:
        g = g_first.get(b.key)
        if g is None:
            unmatched_books.append(b)
        else:
            used_g.add(g.row)
            books_items[b.row] = _key_match(b, g)

    # (d) probable matches among rows still unmatched on both sides, working down the register (E11).
    #     Pick the smallest edit distance, then the earliest 2B row.
    open_g_by_gstin: dict[str, list[ParsedRow]] = {}
    for g in g_first.values():
        if g.row not in used_g:
            open_g_by_gstin.setdefault(g.gstin, []).append(g)
    for b in unmatched_books:
        best: tuple[int, int, ParsedRow] | None = None
        for g in open_g_by_gstin.get(b.gstin, []):
            if g.row in used_g:
                continue
            distance = _probable_candidate(b, g)
            if distance is not None and (best is None or (distance, g.row) < best[:2]):
                best = (distance, g.row, g)
        if best is None:
            continue
        distance, _, g = best
        used_g.add(g.row)
        days = _days_apart(b, g)
        reason = (
            f"{b.invoice_no} vs {g.invoice_no}, edit distance {distance}, "
            f"{days} day{'s' if days != 1 else ''} apart; same GSTIN and amounts within Rs 1"
        )
        item_id = f"PR-{b.row}"
        if item_id in confirmed:
            books_items[b.row] = _item(
                "PROBABLE_MATCH",
                b,
                g,
                reason + "; confirmed by user",
                books_tax=b.tax,
                gstr2b_tax=g.tax,
                claimable=b.tax,
                action=None,
            )  # confirmed: claimable at books tax (E9), nothing left to ask
        else:
            books_items[b.row] = _item(
                "PROBABLE_MATCH",
                b,
                g,
                reason + "; held until the user confirms",
                books_tax=b.tax,
                gstr2b_tax=g.tax,
                at_risk=b.tax,
            )

    # (e) books rows still open: MISSING_IN_2B (rule 7). Note an invalid 2B row with the same key.
    invalid_g_by_key = {g.key: g for g in gstr2b if not g.valid}
    for b in unmatched_books:
        if b.row in books_items:
            continue
        reason = "no 2B row with this GSTIN and invoice number"
        if b.key in invalid_g_by_key:
            reason += f" ({invalid_g_by_key[b.key].ref} has this key but is invalid)"
        books_items[b.row] = _item("MISSING_IN_2B", b, None, reason, books_tax=b.tax, at_risk=b.tax)

    # (f) valid 2B rows never used: MISSING_IN_BOOKS (rule 8). Not counted; review only.
    invalid_b_by_key = {b.key: b for b in books if not b.valid}
    for g in g_first.values():
        if g.row in used_g:
            continue
        reason = "no register row with this GSTIN and invoice number"
        if g.key in invalid_b_by_key:
            reason += f" ({invalid_b_by_key[g.key].ref} has this key but is invalid)"
        g_items[g.row] = _item("MISSING_IN_BOOKS", None, g, reason, gstr2b_tax=g.tax)

    return [books_items[r] for r in sorted(books_items)] + [g_items[r] for r in sorted(g_items)]


def unknown_confirmations(items: list[Item], confirmed: frozenset[str]) -> list[str]:
    """Ids in `confirmed` that are not PROBABLE_MATCH items: these cannot be confirmed."""
    probable = {it.id for it in items if it.category == "PROBABLE_MATCH"}
    return sorted(confirmed - probable)
