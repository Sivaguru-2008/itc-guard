"""ITC Guard deterministic engine: run(register_path, gstr2b_path) -> Report.

Pure: reads the two CSVs and nothing else, writes nothing, calls no model. Every figure in the report
is computed here (AGENTS.md golden rule).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path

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
            result[str(entry["item_id"])] = str(entry["choice"])
        else:
            result[str(entry)] = "confirm"
    return result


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

    tables = []
    for path in (register_path, gstr2b_path):
        table = read_table(path)
        if isinstance(table, StopReason):
            return Report(status="stopped", files=files, stop=table)
        tables.append(table)
    register, gstr2b = tables

    books = parse_table(register)
    g2b = parse_table(gstr2b)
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
