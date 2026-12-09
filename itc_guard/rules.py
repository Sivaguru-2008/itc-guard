"""The 9 categories, applied in the order of decisions 4, 12-14, 20 (AGENTS.md "Categories", E8-E16).

classify() is pure: parsed rows in, items out (books items by register row, then 2B items by 2B row).
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

# rapidfuzz 3.14.7, rapidfuzz/distance/Levenshtein_py.py: distance(s1, s2, *, weights=(1, 1, 1),
# processor=None, score_cutoff=None, score_hint=None) -> int; above score_cutoff it returns score_cutoff + 1.
from rapidfuzz.distance import Levenshtein

from itc_guard.normalise import ZERO, within_one_rupee
from itc_guard.report import Item
from itc_guard.validate import ParsedRow

MAX_EDIT_DISTANCE = 2
MAX_DATE_GAP_DAYS = 7

_AMOUNT_LABELS = ("taxable value", "IGST", "CGST", "SGST", "cess")
ACTIONS = {
    "DUPLICATE_IN_BOOKS": "reversal_entry",
    "TAX_HEAD_MISMATCH": "vendor_email",
    "VALUE_MISMATCH": "vendor_email",
    "PROBABLE_MATCH": "ask_user",
    "AMBIGUOUS_MATCH": "ask_user",
    "MISSING_IN_2B": "vendor_email",
}
_DEFAULT_ACTION = object()


def _with_row_notes(reason: str, b: ParsedRow | None, g: ParsedRow | None) -> str:
    notes: list[str] = []
    for row in (b, g):
        if row is not None:
            for note in row.notes:
                if note not in notes:
                    notes.append(note)
    if not notes:
        return reason
    return f"{reason}; {'; '.join(notes)}" if reason else "; ".join(notes)


def _item(
    category: str,
    b: ParsedRow | None,
    g: ParsedRow | None,
    reason: str,
    *,
    books_tax: Decimal | None = None,
    gstr2b_tax: Decimal | None = None,
    itc_supported_by_2b: Decimal = ZERO,
    at_risk: Decimal = ZERO,
    action: str | None | object = _DEFAULT_ACTION,
    candidate_refs: tuple[str, ...] = (),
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
        itc_supported_by_2b=itc_supported_by_2b,
        at_risk=at_risk,
        reason=_with_row_notes(reason, b, g),
        action=ACTIONS.get(category) if action is _DEFAULT_ACTION else action,
        candidate_refs=candidate_refs,
    )


def _days_apart(b: ParsedRow, g: ParsedRow) -> int:
    return abs((b.invoice_date - g.invoice_date).days)


def _date_note(b: ParsedRow, g: ParsedRow) -> str:
    days = _days_apart(b, g)
    note = "" if days == 0 else f"; invoice dates {days} day{'s' if days != 1 else ''} apart"
    if (b.invoice_date.year, b.invoice_date.month) != (g.invoice_date.year, g.invoice_date.month):
        note += "; dates span different months; both processed as supplied"
    return note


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
            "MATCHED",
            b,
            g,
            reason + _date_note(b, g),
            books_tax=btax,
            gstr2b_tax=gtax,
            itc_supported_by_2b=btax,
        )  # books tax (E9)
    if within_one_rupee(btax, gtax) and not within_one_rupee(b.igst, g.igst):  # rule 4 (E10)
        reason = (
            f"tax heads differ: books IGST {b.igst:.2f}, CGST+SGST {b.cgst + b.sgst:.2f}; "
            f"2B IGST {g.igst:.2f}, CGST+SGST {g.cgst + g.sgst:.2f}"
        )
        return _item(
            "TAX_HEAD_MISMATCH", b, g, reason + _date_note(b, g), books_tax=btax, gstr2b_tax=gtax, at_risk=btax
        )
    supported = min(btax, gtax)
    reason = "; ".join(_differences(b, g, only_over_one=True))
    return _item(
        "VALUE_MISMATCH",
        b,
        g,
        reason + _date_note(b, g),
        books_tax=btax,
        gstr2b_tax=gtax,
        itc_supported_by_2b=supported,
        at_risk=btax - supported,
    )


def _probable_candidate(b: ParsedRow, g: ParsedRow) -> int | None:
    """Edit distance if g qualifies as a probable match for b (rule 6, E12), else None."""
    if _days_apart(b, g) > MAX_DATE_GAP_DAYS:
        return None
    if not all(within_one_rupee(x, y) for x, y in zip(b.amounts, g.amounts, strict=True)):
        return None
    if b.invoice_no.isdigit() and g.invoice_no.isdigit() and b.invoice_no.lstrip("0") == g.invoice_no.lstrip("0"):
        return 1
    distance = Levenshtein.distance(b.invoice_no, g.invoice_no, score_cutoff=MAX_EDIT_DISTANCE)
    return distance if 1 <= distance <= MAX_EDIT_DISTANCE else None


def classify(
    books: list[ParsedRow],
    gstr2b: list[ParsedRow],
    confirmations: Mapping[str, str] | None = None,
) -> list[Item]:
    """Run all rules.

    `confirmations` maps item_id -> chosen gstr2b_ref (or "none") for PROBABLE_MATCH / AMBIGUOUS_MATCH.
    Raises ValueError if a confirmation targets an unknown/ineligible item, chooses an invalid
    candidate ref, or assigns the same 2B row to two books items.
    """
    conf = dict(confirmations) if confirmations else {}
    books_items: dict[int, Item] = {}  # books row -> item
    g_items: dict[int, Item] = {}  # 2B row -> item (only unmatched or invalid 2B rows get one)

    # (a) validate. An invalid 2B row is out of matching (decision 7); among valid 2B rows sharing a key
    #     the first copy (earliest row) is used and every later copy is INVALID_ROW "duplicate in 2B"
    #     (decision 6). Duplicates count among valid rows only (E8).
    g_groups: dict[tuple[str, str], list[ParsedRow]] = {}
    for g in gstr2b:
        if not g.valid:
            g_items[g.row] = _item("INVALID_ROW", None, g, "; ".join(g.problems))
        else:
            g_groups.setdefault(g.key, []).append(g)

    def _dup_primary_key(r: ParsedRow) -> int:
        # First copy wins (AGENTS.md rule 2 and decision 6; RUBRIC.md "Duplicates").
        return r.row

    def _values_signature(r: ParsedRow) -> tuple:
        return (r.taxable_value, r.igst, r.cgst, r.sgst, r.cess, r.invoice_date)

    g_first: dict[tuple[str, str], ParsedRow] = {}
    for key, group in g_groups.items():
        primary = min(group, key=_dup_primary_key)
        g_first[key] = primary
        for g in group:
            if g.row == primary.row:
                continue
            reason = f"duplicate in 2B: repeats {primary.ref}"
            if _values_signature(g) != _values_signature(primary):
                reason += (
                    f"; conflicting values vs {primary.ref} (primary tax {primary.tax:.2f}, duplicate tax {g.tax:.2f})"
                )
            g_items[g.row] = _item("INVALID_ROW", None, g, reason)

    # (b) duplicates in books: the first valid copy goes on; each extra copy is DUPLICATE_IN_BOOKS at risk
    #     (rule 2, decision 14). Copies whose amounts differ say so in the reason.
    b_groups: dict[tuple[str, str], list[ParsedRow]] = {}
    for b in books:
        if not b.valid:
            books_items[b.row] = _item("INVALID_ROW", b, None, "; ".join(b.problems))  # null taxes (E13)
        else:
            b_groups.setdefault(b.key, []).append(b)

    b_first: dict[tuple[str, str], ParsedRow] = {}
    live_books: list[ParsedRow] = []
    for key, group in b_groups.items():
        primary = min(group, key=_dup_primary_key)
        b_first[key] = primary
        live_books.append(primary)
        for b in group:
            if b.row == primary.row:
                continue
            if b.raw["invoice_no"] != primary.raw["invoice_no"]:
                reason = (
                    f"repeats {primary.ref} (normalised {primary.ref} -> {primary.invoice_no}, "
                    f"{b.ref} -> {b.invoice_no}; different raw invoice numbers normalise to same key)"
                )
            else:
                reason = f"repeats {primary.ref} ({b.invoice_no})"
            if _values_signature(b) != _values_signature(primary):
                reason += (
                    f"; conflicting values vs {primary.ref} (primary tax {primary.tax:.2f}, duplicate tax {b.tax:.2f})"
                )
            books_items[b.row] = _item("DUPLICATE_IN_BOOKS", b, None, reason, books_tax=b.tax, at_risk=b.tax)
    live_books.sort(key=lambda r: r.row)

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

    # (d) probable & ambiguous matches among rows still unmatched on both sides (rules 6 & 6b, decision 13).
    open_g_list = sorted((g for g in g_first.values() if g.row not in used_g), key=lambda g: g.row)
    open_g_by_gstin: dict[str, list[ParsedRow]] = {}
    for g in open_g_list:
        open_g_by_gstin.setdefault(g.gstin, []).append(g)

    # Build candidate graph: (b.row, g.row) -> edit distance
    edges: dict[tuple[int, int], int] = {}
    b_by_row = {b.row: b for b in unmatched_books}
    g_by_row = {g.row: g for g in open_g_list}
    for b in unmatched_books:
        for g in open_g_by_gstin.get(b.gstin, []):
            d = _probable_candidate(b, g)
            if d is not None:
                edges[(b.row, g.row)] = d

    # Pass 1: mutually-unique smallest-edit-distance pairs -> PROBABLE_MATCH (rule 6).
    probable_pairs: dict[int, tuple[ParsedRow, int]] = {}  # b.row -> (g, distance)
    remaining_b = {b.row for b in unmatched_books}
    remaining_g = {g.row for g in open_g_list}

    while True:
        best_for_b: dict[int, tuple[int, list[int]]] = {}
        best_for_g: dict[int, tuple[int, list[int]]] = {}
        for (br, gr), d in edges.items():
            if br not in remaining_b or gr not in remaining_g:
                continue
            cur_b = best_for_b.get(br)
            if cur_b is None or d < cur_b[0]:
                best_for_b[br] = (d, [gr])
            elif d == cur_b[0]:
                cur_b[1].append(gr)
            cur_g = best_for_g.get(gr)
            if cur_g is None or d < cur_g[0]:
                best_for_g[gr] = (d, [br])
            elif d == cur_g[0]:
                cur_g[1].append(br)

        found_any = False
        for br in sorted(best_for_b):
            d, gs = best_for_b[br]
            if len(gs) == 1:
                gr = gs[0]
                gd, bs = best_for_g[gr]
                if gd == d and len(bs) == 1 and bs[0] == br:
                    probable_pairs[br] = (g_by_row[gr], d)
                    remaining_b.remove(br)
                    remaining_g.remove(gr)
                    found_any = True
        if not found_any:
            break

    # Pass 2: remaining books rows with >= 1 candidate in remaining_g are ties from either side -> AMBIGUOUS_MATCH.
    ambiguous_cands: dict[int, tuple[int, list[ParsedRow]]] = {}  # b.row -> (min_dist, [g, ...])
    for br in sorted(remaining_b):
        cands = [(d, gr) for (b_r, gr), d in edges.items() if b_r == br and gr in remaining_g]
        if not cands:
            continue
        min_d = min(d for d, _ in cands)
        tied_gs = sorted((g_by_row[gr] for d, gr in cands if d == min_d), key=lambda g: g.row)
        ambiguous_cands[br] = (min_d, tied_gs)

    # Validate confirmations: every key must be a PROBABLE_MATCH or AMBIGUOUS_MATCH item.
    eligible_ids = {f"PR-{br}" for br in probable_pairs} | {f"PR-{br}" for br in ambiguous_cands}
    bad_ids = sorted(set(conf) - eligible_ids)
    if bad_ids:
        raise ValueError(f"not PROBABLE_MATCH or AMBIGUOUS_MATCH items, cannot confirm: {', '.join(bad_ids)}")

    # Materialise PROBABLE_MATCH items (applying confirmations if given).
    for br in sorted(probable_pairs):
        b = b_by_row[br]
        g, distance = probable_pairs[br]
        item_id = f"PR-{br}"
        days = _days_apart(b, g)
        comparison = (
            "numeric identifiers differ only in leading zeros"
            if b.invoice_no.isdigit()
            and g.invoice_no.isdigit()
            and b.invoice_no.lstrip("0") == g.invoice_no.lstrip("0")
            else f"edit distance {distance}"
        )
        base_reason = (
            f"{b.invoice_no} vs {g.invoice_no}, {comparison}, "
            f"{days} day{'s' if days != 1 else ''} apart; same GSTIN and amounts within Rs 1"
        )
        choice = conf.get(item_id)
        if choice is None:
            used_g.add(g.row)
            books_items[br] = _item(
                "PROBABLE_MATCH",
                b,
                g,
                base_reason + "; held until the user confirms",
                books_tax=b.tax,
                gstr2b_tax=g.tax,
                at_risk=b.tax,
                candidate_refs=(g.ref,),
            )
        elif choice.lower() == "none":
            # Decision 22: answered "none" -> MISSING_IN_2B (at risk, vendor_email); g becomes MISSING_IN_BOOKS.
            books_items[br] = _item(
                "MISSING_IN_2B",
                b,
                None,
                base_reason + "; rejected by user (no 2B match)",
                books_tax=b.tax,
                gstr2b_tax=None,
                at_risk=b.tax,
                action="vendor_email",
            )
        elif choice == g.ref or choice.lower() == "confirm":
            used_g.add(g.row)
            books_items[br] = _item(
                "PROBABLE_MATCH",
                b,
                g,
                base_reason + "; confirmed by user",
                books_tax=b.tax,
                gstr2b_tax=g.tax,
                itc_supported_by_2b=b.tax,
                action=None,
                candidate_refs=(g.ref,),
            )
        else:
            raise ValueError(f"invalid confirmation choice {choice!r} for {item_id}; expected {g.ref!r} or 'none'")

    # Materialise AMBIGUOUS_MATCH items (applying confirmations if given).
    claimed_ambiguous_g: set[int] = set()
    for br in sorted(ambiguous_cands):
        b = b_by_row[br]
        min_d, tied_gs = ambiguous_cands[br]
        item_id = f"PR-{br}"
        cand_refs = tuple(g.ref for g in tied_gs)
        cand_by_ref = {g.ref: g for g in tied_gs}
        base_reason = (
            f"ambiguous match for {b.invoice_no} (tied at edit distance {min_d}): candidates {', '.join(cand_refs)}"
        )
        choice = conf.get(item_id)
        if choice is None:
            books_items[br] = _item(
                "AMBIGUOUS_MATCH",
                b,
                None,
                base_reason + "; held until the user chooses",
                books_tax=b.tax,
                gstr2b_tax=None,
                at_risk=b.tax,
                candidate_refs=cand_refs,
            )
        elif choice.lower() == "none":
            # Decision 22: answered "none" -> MISSING_IN_2B (at risk, vendor_email); candidate 2B rows stay unmatched.
            books_items[br] = _item(
                "MISSING_IN_2B",
                b,
                None,
                base_reason + "; rejected by user (no 2B match)",
                books_tax=b.tax,
                gstr2b_tax=None,
                at_risk=b.tax,
                action="vendor_email",
            )
        elif choice in cand_by_ref:
            chosen_g = cand_by_ref[choice]
            if chosen_g.row in claimed_ambiguous_g or chosen_g.row in used_g:
                raise ValueError(f"2B row {chosen_g.ref} already matched to another item")
            claimed_ambiguous_g.add(chosen_g.row)
            used_g.add(chosen_g.row)
            books_items[br] = _item(
                "AMBIGUOUS_MATCH",
                b,
                chosen_g,
                base_reason + f"; confirmed by user as {chosen_g.ref}",
                books_tax=b.tax,
                gstr2b_tax=chosen_g.tax,
                itc_supported_by_2b=b.tax,
                action=None,
                candidate_refs=cand_refs,
            )
        else:
            raise ValueError(
                f"invalid confirmation choice {choice!r} for {item_id}; expected one of {list(cand_refs)} or 'none'"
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
