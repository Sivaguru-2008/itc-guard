"""verify_outcome: the server-written "What I did, and how I checked it" checklist (Phase 18, Part B).

Read-only. Every line is a fixed template filled from the database and the deterministic engine; the
model copies the lines verbatim and never writes or computes one. The per-action checks are the same
post-write verification the judge view shows (itc_guard.store.post_write_findings), not a second copy.

Line markers: "✓" verified, "–" proposed but not executed (nothing written), "✗" a failed check.
"""

from __future__ import annotations

import contextlib
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

from itc_guard.audit import verify_audit_status
from itc_guard.normalise import ZERO, aggregate_precision, format_inr, inert_text
from itc_guard.report import Report
from itc_guard.store import ExecutionCheck, compute_itc_effect, compute_proposed_actions, post_write_findings

OK, NOT_RUN, FAIL = "✓", "–", "✗"


def _rows(db_path: Path, query: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def _supplier_labels(report: Report) -> dict[str, str]:
    """GSTIN -> inert supplier name (first non-blank name in books, then 2B); GSTIN when there is none."""
    labels: dict[str, str] = {}
    for row in (*report.register_rows, *report.gstr2b_rows):
        if row.gstin not in labels:
            name = inert_text(row.raw.get("supplier_name") or "")
            if name:
                labels[row.gstin] = name
    return labels


def _email_line(chk: ExecutionCheck, label: str) -> str:
    if chk.ok:
        return f"{OK} Vendor email to {label} sent once ({chk.action_id})"
    if chk.row_problem is None and chk.duplicate_rows != 1:
        return f"{FAIL} Vendor email to {label}: {chk.duplicate_rows} outbox rows, expected 1 ({chk.action_id})"
    problem = chk.row_problem or "no executed audit entry"
    return f"{FAIL} Vendor email to {label} not verified: {problem} ({chk.action_id})"


def _reversal_line(chk: ExecutionCheck) -> str:
    if chk.debit is not None and chk.credit is not None and chk.debit != chk.credit:
        return f"{FAIL} Reversal posted: Dr {format_inr(chk.debit)} ≠ Cr {format_inr(chk.credit)} ({chk.action_id})"
    if chk.ok and chk.debit is not None and chk.credit is not None:
        return f"{OK} Reversal posted once: Dr {format_inr(chk.debit)} = Cr {format_inr(chk.credit)} ({chk.action_id})"
    if chk.row_problem is None and chk.duplicate_rows != 1:
        return f"{FAIL} Reversal posted {chk.duplicate_rows} times, expected once ({chk.action_id})"
    problem = chk.row_problem or "no executed audit entry"
    return f"{FAIL} Reversal not verified: {problem} ({chk.action_id})"


@aggregate_precision()
def build_outcome(db_path: str | Path, checkpoint_path: str | Path, dataset_id: str, report: Report) -> dict[str, Any]:
    """Build the checklist for one reconciled dataset. Reads the DB with mode=ro and writes nothing."""
    db_p = Path(db_path)
    labels = _supplier_labels(report)
    proposed = compute_proposed_actions(dataset_id, report)
    findings = post_write_findings(db_p, dataset_id)
    executed = {chk.action_id for chk in findings.checks}

    lines: list[str] = []
    for chk in findings.checks:
        if chk.kind == "vendor_email":
            gstin = chk.gstin or next((a["gstin"] for a in proposed if a["action_id"] == chk.action_id), "")
            lines.append(_email_line(chk, labels.get(gstin, gstin) or chk.action_id))
    for chk in findings.checks:
        if chk.kind != "vendor_email":
            lines.append(_reversal_line(chk))
    for act in proposed:
        if act["action_id"] in executed:
            continue
        if act["kind"] == "vendor_email":
            what = f"Vendor email to {labels.get(act['gstin'], act['gstin'])}"
        else:
            what = f"Reversal for duplicate {', '.join(act['item_ids'])}"
        lines.append(f"{NOT_RUN} {what} not executed: nothing written ({act['action_id']})")
    for ref in findings.orphan_refs:
        lines.append(f"{FAIL} {ref} was written with no executed action")

    ledger_rows = _rows(db_p, "SELECT amount FROM ledger WHERE dataset_id = ? ORDER BY id", (dataset_id,))
    outbox_rows = _rows(db_p, "SELECT amount_at_risk FROM outbox WHERE dataset_id = ? ORDER BY id", (dataset_id,))
    effect = compute_itc_effect(report, ledger_rows, outbox_rows)
    before = format_inr(report.totals.books_itc.amount if report.totals else ZERO)
    lines.append(f"{OK} Books ITC {before} → {format_inr(Decimal(effect['net_books_itc_after_reversals']))}")

    audit = verify_audit_status(db_p, checkpoint_path, dataset_id=dataset_id)
    audit_ok = audit["status"] == "intact" and findings.chain_ok
    lines.append(f"{OK if audit_ok else FAIL} {audit['message']}")

    verified = audit_ok and all(chk.ok for chk in findings.checks) and not findings.orphan_refs
    return {
        "status": "verified" if verified else "problem",
        "badge": "Verified" if verified else "Problem",
        "dataset_id": dataset_id,
        "lines": lines,
        "executed_actions": len(findings.checks),
        "not_executed_actions": sum(1 for a in proposed if a["action_id"] not in executed),
        "legend": {OK: "verified (green)", NOT_RUN: "not executed, nothing written (grey)", FAIL: "problem (red)"},
    }
