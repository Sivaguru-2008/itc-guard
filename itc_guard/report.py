"""Report dataclasses and their JSON/Markdown/CSV form (decisions 8-9, 12-13, 19; E13-E14)."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from itc_guard.normalise import ZERO, csv_escape_cell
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
