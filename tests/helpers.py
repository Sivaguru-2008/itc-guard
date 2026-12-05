"""Shared test helpers: load the generator script and compare an engine report with expected.json."""

from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal
from functools import cache
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CASES = REPO / "cases"

EXACT_ITEM_FIELDS = ("category", "books_ref", "gstr2b_ref", "gstin", "invoice_no", "invoice_no_raw", "action")
MONEY_ITEM_FIELDS = ("books_tax", "gstr2b_tax", "itc_supported_by_2b", "at_risk")
TOLERANCE = Decimal("1.00")


@cache
def load_gen_case():
    """scripts/gen_case.py is a script, not a package module: load it by path."""
    spec = importlib.util.spec_from_file_location("gen_case", REPO / "scripts" / "gen_case.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["gen_case"] = module
    spec.loader.exec_module(module)
    return module


def _money_differs(e: str | None, a: str | None) -> bool:
    if e is None or a is None:
        return e is not a
    return abs(Decimal(e) - Decimal(a)) > TOLERANCE


def compare_reports(expected: dict, actual: dict) -> list[str]:
    """Every disagreement between expected.json and engine output, as readable lines (empty = agree).

    Items: same ids; category, refs, gstin, invoice numbers and action exact; money within Rs 1.
    Totals: amount within Rs 1 and item_ids equal as sets. Reasons are free text and not compared.
    """
    diffs: list[str] = []
    if expected["status"] != actual["status"]:
        return [f"status: expected {expected['status']}, engine {actual['status']} (stop={actual['stop']})"]
    if expected["status"] == "stopped":
        e, a = expected["stop"], actual["stop"]
        if (e["code"], e["file"]) != (a["code"], a["file"]):
            diffs.append(f"stop: expected {e['code']} in {e['file']}, engine {a['code']} in {a['file']}")
        return diffs

    for key in ("files", "row_counts", "category_counts"):
        if expected[key] != actual[key]:
            diffs.append(f"{key}: expected {expected[key]}, engine {actual[key]}")

    e_items = {it["id"]: it for it in expected["items"]}
    a_items = {it["id"]: it for it in actual["items"]}
    for missing in sorted(set(e_items) - set(a_items)):
        diffs.append(f"{missing}: expected {e_items[missing]['category']}, engine has no such item")
    for extra in sorted(set(a_items) - set(e_items)):
        diffs.append(f"{extra}: engine {a_items[extra]['category']}, not expected")
    for item_id in sorted(set(e_items) & set(a_items)):
        e, a = e_items[item_id], a_items[item_id]
        for f in EXACT_ITEM_FIELDS:
            if e[f] != a[f]:
                diffs.append(f"{item_id}.{f}: expected {e[f]!r}, engine {a[f]!r} ({a['reason']})")
        for f in MONEY_ITEM_FIELDS:
            if _money_differs(e[f], a[f]):
                diffs.append(f"{item_id}.{f}: expected {e[f]}, engine {a[f]}")
        if e.get("candidate_refs", []) != a.get("candidate_refs", []):
            diffs.append(
                f"{item_id}.candidate_refs: expected {e.get('candidate_refs')}, engine {a.get('candidate_refs')}"
            )

    for name, e in expected["totals"].items():
        a = actual["totals"][name]
        if _money_differs(e["amount"], a["amount"]):
            diffs.append(f"totals.{name}: expected {e['amount']}, engine {a['amount']}")
        if set(e["item_ids"]) != set(a["item_ids"]):
            only_e = sorted(set(e["item_ids"]) - set(a["item_ids"]))
            only_a = sorted(set(a["item_ids"]) - set(e["item_ids"]))
            diffs.append(f"totals.{name}.item_ids: only expected {only_e}, only engine {only_a}")
    return diffs


def write_pair(folder: Path, register_csv: str | bytes, gstr2b_csv: str | bytes) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    reg, g2b = folder / "purchase_register.csv", folder / "gstr2b.csv"
    reg.write_bytes(register_csv if isinstance(register_csv, bytes) else register_csv.encode("utf-8"))
    g2b.write_bytes(gstr2b_csv if isinstance(gstr2b_csv, bytes) else gstr2b_csv.encode("utf-8"))
    return reg, g2b
