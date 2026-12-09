"""ITC Guard deterministic engine: run(register_path, gstr2b_path) -> Report.

Pure: reads the two CSVs and nothing else, writes nothing, calls no model. Every figure in the report
is computed here (AGENTS.md golden rule).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path

from itc_guard.normalise import aggregate_precision
from itc_guard.report import Report, compute_totals
from itc_guard.rules import classify
from itc_guard.validate import StopReason, parse_table, read_table


def _normalise_confirmations(
    confirmations: Mapping[str, str] | Iterable[str] | Iterable[dict] | None,
) -> dict[str, str]:
    """Accept {item_id: choice}, [{item_id, choice}], or legacy Iterable[item_id] (for PROBABLE_MATCH)."""
    if confirmations is None:
        return {}
    if isinstance(confirmations, Mapping):
        return {str(k): str(v) for k, v in confirmations.items()}
    result: dict[str, str] = {}
    for entry in confirmations:
        if isinstance(entry, Mapping):
            if "item_id" not in entry or "choice" not in entry:
                raise ValueError("confirmation entry must include 'item_id' and 'choice'")
            item_id = entry["item_id"]
            choice = entry["choice"]
            if item_id is None or choice is None or not str(item_id).strip() or not str(choice).strip():
                raise ValueError("confirmation 'item_id' and 'choice' must be non-empty")
            result[str(item_id)] = str(choice)
        else:
            result[str(entry)] = "confirm"
    return result


@aggregate_precision()
def run(
    register_path: str | Path,
    gstr2b_path: str | Path,
    confirmations: Mapping[str, str] | Iterable[str] | Iterable[dict] | None = None,
) -> Report:
    """Reconcile one month.

    `confirmations` accepts:
    - {item_id: gstr2b_ref | "none"}
    - [{"item_id": ..., "choice": ...}]
    - Iterable[item_id] (confirms unique PROBABLE_MATCH items)

    Whole-file stops are checked register first, then 2B (decision 16, E7); a stop returns
    status "stopped" with no items and no totals. Raises ValueError for invalid confirmations.
    """
    register_path, gstr2b_path = Path(register_path), Path(gstr2b_path)
    files = {"register": register_path.name, "gstr2b": gstr2b_path.name}

    if register_path.exists() and gstr2b_path.exists() and register_path.samefile(gstr2b_path):
        stop = StopReason(
            "same_file",
            register_path.name,
            "Supply two separate files, one for books and one for GSTR-2B",
        )
        return Report(status="stopped", files=files, stop=stop)

    tables = []
    for path in (register_path, gstr2b_path):
        table = read_table(path)
        if isinstance(table, StopReason):
            return Report(status="stopped", files=files, stop=table)
        tables.append(table)
    register, gstr2b = tables

    books = parse_table(register)
    g2b = parse_table(gstr2b)
    months = {(r.invoice_date.year, r.invoice_date.month) for r in (*books, *g2b) if r.valid}
    if len(months) > 1:

        def note_month(row):
            if not row.valid:
                return row
            note = f"input spans multiple months; {row.invoice_date:%Y-%m} processed as supplied"
            return replace(row, notes=(*row.notes, note))

        books = [note_month(row) for row in books]
        g2b = [note_month(row) for row in g2b]
    conf = _normalise_confirmations(confirmations)
    items = classify(books, g2b, conf)

    return Report(
        status="ok",
        files=files,
        row_counts={"register": len(books), "gstr2b": len(g2b)},
        items=tuple(items),
        totals=compute_totals(items),
        register_rows=tuple(books),
        gstr2b_rows=tuple(g2b),
    )
