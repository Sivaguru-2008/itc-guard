"""ITC Guard deterministic engine: run(register_path, gstr2b_path) -> Report.

Pure: reads the two CSVs and nothing else, writes nothing, calls no model. Every figure in the report
is computed here (AGENTS.md golden rule).
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from itc_guard.report import Report, compute_totals
from itc_guard.rules import classify, unknown_confirmations
from itc_guard.validate import StopReason, parse_table, read_table


def run(
    register_path: str | Path,
    gstr2b_path: str | Path,
    confirmed_probable: Iterable[str] = (),
) -> Report:
    """Reconcile one month. `confirmed_probable` lists PROBABLE_MATCH item ids the user confirmed.

    Whole-file stops are checked register first, then 2B (E7); a stop returns status "stopped" with
    no items and no totals. Raises ValueError if a confirmed id is not a PROBABLE_MATCH item.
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
    confirmed = frozenset(confirmed_probable)
    items = classify(books, g2b, confirmed)
    bad = unknown_confirmations(items, confirmed)
    if bad:
        raise ValueError(f"not PROBABLE_MATCH items, cannot confirm: {', '.join(bad)}")

    return Report(
        status="ok",
        files=files,
        row_counts={"register": len(books), "gstr2b": len(g2b)},
        items=tuple(items),
        totals=compute_totals(items),
        register_rows=tuple(books),
        gstr2b_rows=tuple(g2b),
    )
