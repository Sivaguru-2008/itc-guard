"""Report dataclasses and their JSON form (the schema of cases/*/expected.json; decisions 8-9, E13-E14)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal

from itc_guard.normalise import ZERO
from itc_guard.validate import ParsedRow, StopReason

SCHEMA_VERSION = 1

CATEGORIES = (
    "INVALID_ROW",
    "DUPLICATE_IN_BOOKS",
    "MATCHED",
    "TAX_HEAD_MISMATCH",
    "VALUE_MISMATCH",
    "PROBABLE_MATCH",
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
    claimable: Decimal
    at_risk: Decimal
    reason: str
    action: str | None  # "vendor_email" | "reversal_entry" | "ask_user" | None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "category": self.category,
            "books_ref": self.books_ref,
            "gstr2b_ref": self.gstr2b_ref,
            "gstin": self.gstin,
            "invoice_no": self.invoice_no,
            "invoice_no_raw": self.invoice_no_raw,
            "books_tax": _money(self.books_tax),
            "gstr2b_tax": _money(self.gstr2b_tax),
            "claimable": _money(self.claimable),
            "at_risk": _money(self.at_risk),
            "reason": self.reason,
            "action": self.action,
        }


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
    claimable: Total
    at_risk: Total
    held_pending_confirmation: Total

    def to_dict(self) -> dict:
        return {
            "books_itc": self.books_itc.to_dict(),
            "gstr2b_itc": self.gstr2b_itc.to_dict(),
            "claimable": self.claimable.to_dict(),
            "at_risk": self.at_risk.to_dict(),
            "held_pending_confirmation": self.held_pending_confirmation.to_dict(),
        }


def _total(pairs: list[tuple[str, Decimal]]) -> Total:
    return Total(sum((amount for _, amount in pairs), ZERO), tuple(item_id for item_id, _ in pairs))


def compute_totals(items: list[Item]) -> Totals:
    """Decision 9 with the item_ids of E14. Every total lists the items it sums."""
    books = [(it.id, it.books_tax) for it in items if it.books_ref and it.category != "INVALID_ROW"]
    gstr2b = [(it.id, it.gstr2b_tax) for it in items if it.gstr2b_tax is not None and it.category != "INVALID_ROW"]
    claimable = [(it.id, it.claimable) for it in items if it.claimable > 0]
    at_risk = [(it.id, it.at_risk) for it in items if it.at_risk > 0]
    held = [(it.id, it.books_tax) for it in items if it.category == "PROBABLE_MATCH" and it.action == "ask_user"]
    return Totals(_total(books), _total(gstr2b), _total(claimable), _total(at_risk), _total(held))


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
