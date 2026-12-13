"""Report dataclasses and their JSON/Markdown/CSV form (decisions 8-9, 12-13, 19; E13-E14)."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from itc_guard.normalise import ZERO, aggregate_precision, csv_escape_cell, format_inr
from itc_guard.validate import ParsedRow, StopReason

SCHEMA_VERSION = 1

REPORT_DISCLAIMER = (
    "Reconciliation assessment against GSTR-2B, not a determination of legal ITC eligibility "
    "(s.16/17 conditions not checked)."
)

CATEGORIES = (
    "INVALID_ROW",
    "DUPLICATE_IN_BOOKS",
    "MATCHED",
    "TAX_HEAD_MISMATCH",
    "VALUE_MISMATCH",
    "PROBABLE_MATCH",
    "AMBIGUOUS_MATCH",
    "MISSING_IN_2B",
    "MISSING_IN_BOOKS",
)


def _money(x: Decimal | None) -> str | None:
    return None if x is None else f"{x:.2f}"


@dataclass(frozen=True)
class Item:
    """One reconciliation line: one per books row (PR-<row>), one per unmatched or invalid 2B row (2B-<row>)."""

    id: str
    category: str
    books_ref: str | None
    gstr2b_ref: str | None
    gstin: str
    invoice_no: str
    invoice_no_raw: str
    books_tax: Decimal | None
    gstr2b_tax: Decimal | None
    itc_supported_by_2b: Decimal
    at_risk: Decimal
    reason: str
    action: str | None  # "vendor_email" | "reversal_entry" | "ask_user" | None
    candidate_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        d = {
            "id": self.id,
            "category": self.category,
            "books_ref": self.books_ref,
            "gstr2b_ref": self.gstr2b_ref,
            "gstin": self.gstin,
            "invoice_no": self.invoice_no,
            "invoice_no_raw": self.invoice_no_raw,
            "books_tax": _money(self.books_tax),
            "gstr2b_tax": _money(self.gstr2b_tax),
            "itc_supported_by_2b": _money(self.itc_supported_by_2b),
            "at_risk": _money(self.at_risk),
            "reason": self.reason,
            "action": self.action,
        }
        if self.candidate_refs:
            d["candidate_refs"] = list(self.candidate_refs)
        return d


@dataclass(frozen=True)
class Total:
    amount: Decimal
    item_ids: tuple[str, ...]

    def to_dict(self) -> dict:
        return {"amount": _money(self.amount), "item_ids": list(self.item_ids)}


@dataclass(frozen=True)
class Totals:
    books_itc: Total
    gstr2b_itc: Total
    itc_supported_by_2b: Total
    at_risk: Total
    held_pending_confirmation: Total

    def to_dict(self) -> dict:
        return {
            "books_itc": self.books_itc.to_dict(),
            "gstr2b_itc": self.gstr2b_itc.to_dict(),
            "itc_supported_by_2b": self.itc_supported_by_2b.to_dict(),
            "at_risk": self.at_risk.to_dict(),
            "held_pending_confirmation": self.held_pending_confirmation.to_dict(),
        }


def _total(pairs: list[tuple[str, Decimal]]) -> Total:
    return Total(sum((amount for _, amount in pairs), ZERO), tuple(item_id for item_id, _ in pairs))


def compute_totals(items: list[Item]) -> Totals:
    """Decision 9, 12, 13 with the item_ids of E14. Every total lists the items it sums."""
    books = [(it.id, it.books_tax) for it in items if it.books_ref and it.category != "INVALID_ROW"]
    gstr2b = [(it.id, it.gstr2b_tax) for it in items if it.gstr2b_tax is not None and it.category != "INVALID_ROW"]
    supported = [(it.id, it.itc_supported_by_2b) for it in items if it.itc_supported_by_2b > 0]
    at_risk = [(it.id, it.at_risk) for it in items if it.at_risk > 0]
    held = [
        (it.id, it.books_tax)
        for it in items
        if it.category in ("PROBABLE_MATCH", "AMBIGUOUS_MATCH") and it.action == "ask_user"
    ]
    return Totals(_total(books), _total(gstr2b), _total(supported), _total(at_risk), _total(held))


@dataclass(frozen=True)
class Report:
    status: str  # "ok" | "stopped"
    files: dict[str, str]  # {"register": name, "gstr2b": name}
    stop: StopReason | None = None
    row_counts: dict[str, int] | None = None
    items: tuple[Item, ...] = ()
    totals: Totals | None = None
    # Parsed source rows, kept for explain_item (Phase 3); not part of the JSON schema.
    register_rows: tuple[ParsedRow, ...] = field(default=(), repr=False)
    gstr2b_rows: tuple[ParsedRow, ...] = field(default=(), repr=False)

    @property
    def category_counts(self) -> dict[str, int] | None:
        if self.status != "ok":
            return None
        counts = dict.fromkeys(CATEGORIES, 0)
        for it in self.items:
            counts[it.category] += 1
        return counts

    def to_dict(self) -> dict:
        return {
            "schema_version": SCHEMA_VERSION,
            "disclaimer": REPORT_DISCLAIMER,
            "status": self.status,
            "stop": self.stop.to_dict() if self.stop else None,
            "files": dict(self.files),
            "row_counts": dict(self.row_counts) if self.row_counts is not None else None,
            "category_counts": self.category_counts,
            "totals": self.totals.to_dict() if self.totals else None,
            "items": [it.to_dict() for it in self.items],
        }

    def to_json(self, indent: int | None = None) -> str:
        separators = None if indent is not None else (",", ":")
        return json.dumps(self.to_dict(), indent=indent, separators=separators, ensure_ascii=False)


def render_markdown(report: Report) -> str:
    """Render a human-readable Markdown report with the required disclaimer header (decision 12)."""
    lines = [
        "# ITC Guard Reconciliation Report",
        "",
        f"> {REPORT_DISCLAIMER}",
        "",
        f"- **Purchase Register:** `{report.files.get('register', '')}`",
        f"- **GSTR-2B:** `{report.files.get('gstr2b', '')}`",
    ]
    if report.status == "stopped" and report.stop is not None:
        lines += ["", "## Stopped", "", f"- **Code:** `{report.stop.code}`", f"- **Message:** {report.stop.message}"]
        return "\n".join(lines) + "\n"

    assert report.totals is not None and report.category_counts is not None
    t = report.totals
    lines += [
        "",
        "## Totals",
        "",
        "| Metric | Amount (INR) | Item count |",
        "|--------|-------------:|-----------:|",
        f"| ITC as per books | {t.books_itc.amount:.2f} | {len(t.books_itc.item_ids)} |",
        f"| ITC as per GSTR-2B | {t.gstr2b_itc.amount:.2f} | {len(t.gstr2b_itc.item_ids)} |",
        f"| ITC supported by 2B | {t.itc_supported_by_2b.amount:.2f} | {len(t.itc_supported_by_2b.item_ids)} |",
        f"| At risk | {t.at_risk.amount:.2f} | {len(t.at_risk.item_ids)} |",
        (
            f"| Held pending confirmation | {t.held_pending_confirmation.amount:.2f} | "
            f"{len(t.held_pending_confirmation.item_ids)} |"
        ),
        "",
        "## Category Counts",
        "",
        "| Category | Count |",
        "|----------|------:|",
    ]
    for cat, count in report.category_counts.items():
        lines.append(f"| {cat} | {count} |")

    non_matched = [it for it in report.items if it.category != "MATCHED"]
    lines += ["", "## Non-Matched Items", ""]
    if not non_matched:
        lines.append("All items matched.")
    else:
        lines += [
            "| Item | Category | Books ref | 2B ref | Books tax | 2B tax | Supported | At risk | Action | Reason |",
            "|------|----------|-----------|--------|----------:|-------:|----------:|--------:|--------|--------|",
        ]
        for it in non_matched:
            lines.append(
                f"| {it.id} | {it.category} | {it.books_ref or '-'} | {it.gstr2b_ref or '-'} | "
                f"{_money(it.books_tax) or '-'} | {_money(it.gstr2b_tax) or '-'} | "
                f"{it.itc_supported_by_2b:.2f} | {it.at_risk:.2f} | {it.action or '-'} | {it.reason} |"
            )
    return "\n".join(lines) + "\n"


def render_items_csv(report: Report) -> str:
    """Render items.csv with CSV formula-injection escaping on every cell (decision 19)."""
    cols = [
        "id",
        "category",
        "books_ref",
        "gstr2b_ref",
        "gstin",
        "invoice_no",
        "invoice_no_raw",
        "books_tax",
        "gstr2b_tax",
        "itc_supported_by_2b",
        "at_risk",
        "action",
        "candidate_refs",
        "reason",
    ]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(cols)
    for it in report.items:
        row = [
            it.id,
            it.category,
            it.books_ref or "",
            it.gstr2b_ref or "",
            it.gstin,
            it.invoice_no,
            it.invoice_no_raw,
            _money(it.books_tax) or "",
            _money(it.gstr2b_tax) or "",
            f"{it.itc_supported_by_2b:.2f}",
            f"{it.at_risk:.2f}",
            it.action or "",
            ";".join(it.candidate_refs),
            it.reason,
        ]
        writer.writerow([csv_escape_cell(v) for v in row])
    return buf.getvalue()


def write_items_csv(report: Report, path: Path) -> None:
    path.write_bytes(render_items_csv(report).encode("utf-8"))


PROBLEM_CATEGORY_ORDER = (
    "MISSING_IN_2B",
    "TAX_HEAD_MISMATCH",
    "VALUE_MISMATCH",
    "DUPLICATE_IN_BOOKS",
    "PROBABLE_MATCH",
    "AMBIGUOUS_MATCH",
    "INVALID_ROW",
    "MISSING_IN_BOOKS",
)

NEXT_STEP_BY_CATEGORY = {
    "MISSING_IN_2B": "Ask the supplier to file or amend GSTR-1.",
    "TAX_HEAD_MISMATCH": "Ask the supplier to file or amend GSTR-1.",
    "VALUE_MISMATCH": "Ask the supplier to file or amend GSTR-1.",
    "DUPLICATE_IN_BOOKS": "Reverse the duplicate entry.",
    "PROBABLE_MATCH": "Confirm the probable match.",
    "AMBIGUOUS_MATCH": "Confirm the ambiguous match.",
    "INVALID_ROW": "Fix the invalid invoice data.",
    "MISSING_IN_BOOKS": "Verify whether the invoice belongs in your books.",
}

_NEXT_STEP_PRIORITY = (
    "PROBABLE_MATCH",
    "AMBIGUOUS_MATCH",
    "MISSING_IN_2B",
    "TAX_HEAD_MISMATCH",
    "VALUE_MISMATCH",
    "DUPLICATE_IN_BOOKS",
    "INVALID_ROW",
    "MISSING_IN_BOOKS",
)


def _why_clause(category: str, count: int, risk: Decimal) -> str:
    amt = format_inr(risk)
    if category == "MISSING_IN_2B":
        return f"{count} {'invoice' if count == 1 else 'invoices'} not in your GSTR-2B ({amt})"
    if category == "TAX_HEAD_MISMATCH":
        return f"{count} tax-type {'mismatch' if count == 1 else 'mismatches'} ({amt})"
    if category == "VALUE_MISMATCH":
        return f"{count} value {'mismatch' if count == 1 else 'mismatches'} ({amt})"
    if category == "DUPLICATE_IN_BOOKS":
        return f"{count} duplicate {'entry' if count == 1 else 'entries'} in books ({amt})"
    if category == "PROBABLE_MATCH":
        return f"{count} probable {'match' if count == 1 else 'matches'} pending confirmation ({amt})"
    if category == "AMBIGUOUS_MATCH":
        return f"{count} ambiguous {'match' if count == 1 else 'matches'} pending confirmation ({amt})"
    if category == "INVALID_ROW":
        return f"{count} invalid {'row' if count == 1 else 'rows'} ({amt})"
    return f"{count} {'invoice' if count == 1 else 'invoices'} in GSTR-2B only ({amt})"


def _why_sentence(cat_counts: dict[str, int], cat_risks: dict[str, Decimal]) -> str:
    clauses = [
        _why_clause(cat, cat_counts[cat], cat_risks.get(cat, ZERO))
        for cat in PROBLEM_CATEGORY_ORDER
        if cat_counts.get(cat, 0) > 0
    ]
    if not clauses:
        return ""
    if len(clauses) == 1:
        return f"{clauses[0]}."
    if len(clauses) == 2:
        return f"{clauses[0]} and {clauses[1]}."
    return f"{', '.join(clauses[:-1])}, and {clauses[-1]}."


def _next_step_sentence(cat_counts: dict[str, int], cat_risks: dict[str, Decimal]) -> str:
    best_cat = max(
        cat_counts,
        key=lambda c: (cat_risks.get(c, ZERO), -_NEXT_STEP_PRIORITY.index(c)),
    )
    return NEXT_STEP_BY_CATEGORY[best_cat]


def _item_refs(it: Item) -> list[str]:
    refs: list[str] = []
    if it.books_ref:
        refs.append(it.books_ref)
    if it.gstr2b_ref:
        refs.append(it.gstr2b_ref)
    elif it.candidate_refs:
        refs.extend(it.candidate_refs)
    return refs


@aggregate_precision()
def build_supplier_ranking(
    report: Report,
    *,
    proposed_actions: list[dict] | None = None,
    executed_action_ids: set[str] | None = None,
    rejected_action_ids: set[str] | None = None,
) -> dict:
    """Rank suppliers with at-risk or actionable ITC discrepancies (highest ITC at risk first, tie-break GSTIN).

    status 'proposed' = not executed by the server (it may have been denied in TrueForge).
    """
    if report.totals is None:
        raise ValueError("report has no totals")

    name_by_gstin: dict[str, str] = {}
    for row in (*report.register_rows, *report.gstr2b_rows):
        if row.gstin not in name_by_gstin:
            raw_name = str(row.raw.get("supplier_name") or "").strip()
            if raw_name:
                name_by_gstin[row.gstin] = raw_name

    books_count: dict[str, int] = {}
    grouped_problems: dict[str, list[Item]] = {}
    for it in report.items:
        if it.books_ref is not None:
            books_count[it.gstin] = books_count.get(it.gstin, 0) + 1
        if it.at_risk > ZERO or it.action is not None:
            grouped_problems.setdefault(it.gstin, []).append(it)

    executed_set = set(executed_action_ids or ())
    rejected_set = set(rejected_action_ids or ())
    actions_by_gstin: dict[str, list[dict[str, str]]] = {}
    for act in proposed_actions or []:
        aid = str(act["action_id"])
        status = "executed" if aid in executed_set else ("rejected" if aid in rejected_set else "proposed")
        actions_by_gstin.setdefault(str(act["gstin"]), []).append(
            {
                "action_id": aid,
                "kind": str(act["kind"]),
                "status": status,
            }
        )

    ranked_rows: list[tuple[Decimal, str, dict]] = []
    for gstin, pitems in grouped_problems.items():
        cat_counts: dict[str, int] = {}
        cat_risks: dict[str, Decimal] = {}
        for cat in CATEGORIES:
            cat_items = [it for it in pitems if it.category == cat]
            if cat_items:
                cat_counts[cat] = len(cat_items)
                cat_risks[cat] = sum((it.at_risk for it in cat_items), ZERO)

        itc_at_risk = sum((it.at_risk for it in pitems), ZERO)
        itc_held = sum(
            (
                it.books_tax
                for it in pitems
                if it.category in ("PROBABLE_MATCH", "AMBIGUOUS_MATCH")
                and it.action == "ask_user"
                and it.books_tax is not None
            ),
            ZERO,
        )
        refs = list(dict.fromkeys(r for it in pitems for r in _item_refs(it)))
        entry = {
            "gstin": gstin,
            "supplier_name": name_by_gstin.get(gstin),
            "invoices": books_count.get(gstin, 0),
            "problems": cat_counts,
            "itc_at_risk": f"{itc_at_risk:.2f}",
            "itc_held": f"{itc_held:.2f}",
            "why": _why_sentence(cat_counts, cat_risks),
            "next_step": _next_step_sentence(cat_counts, cat_risks),
            "actions": actions_by_gstin.get(gstin, []),
            "refs": refs,
        }
        ranked_rows.append((itc_at_risk, gstin, entry))

    ranked_rows.sort(key=lambda r: (-r[0], r[1]))
    suppliers = [r[2] for r in ranked_rows]
    supplier_risk_sum = sum((r[0] for r in ranked_rows), ZERO)
    report_at_risk = report.totals.at_risk.amount

    if supplier_risk_sum != report_at_risk:
        return {
            "status": "error",
            "error": {
                "code": "totals_mismatch",
                "message": (
                    f"supplier at-risk sum {supplier_risk_sum:.2f} != reconcile at-risk total {report_at_risk:.2f}"
                ),
            },
        }

    return {
        "status": "ok",
        "disclaimer": REPORT_DISCLAIMER,
        "suppliers": suppliers,
        "supplier_count": len(suppliers),
        "totals": {"itc_at_risk": f"{report_at_risk:.2f}"},
        "message": (
            "No supplier needs follow-up."
            if not suppliers
            else f"{len(suppliers)} {'supplier' if len(suppliers) == 1 else 'suppliers'} ranked by ITC at risk."
        ),
    }


def render_suppliers_csv(suppliers: list[dict]) -> str:
    """Render suppliers.csv with CSV formula-injection escaping on every cell (decision 19)."""
    cols = [
        "gstin",
        "supplier_name",
        "invoices",
        "itc_at_risk",
        "itc_held",
        "problems",
        "why",
        "next_step",
        "actions",
        "refs",
    ]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(cols)
    for s in suppliers:
        problems_str = "; ".join(f"{k}:{v}" for k, v in s["problems"].items())
        actions_str = "; ".join(f"{a['action_id']}:{a['kind']}:{a['status']}" for a in s["actions"])
        row = [
            s["gstin"],
            s["supplier_name"] or "",
            str(s["invoices"]),
            s["itc_at_risk"],
            s["itc_held"],
            problems_str,
            s["why"],
            s["next_step"],
            actions_str,
            ";".join(s["refs"]),
        ]
        writer.writerow([csv_escape_cell(v) for v in row])
    return buf.getvalue()


def write_suppliers_csv(suppliers: list[dict], path: Path) -> None:
    path.write_bytes(render_suppliers_csv(suppliers).encode("utf-8"))
