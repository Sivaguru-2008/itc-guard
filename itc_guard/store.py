"""SQLite persistence, proposed-action computation, and atomic gated-write execution for ITC Guard.

All state lives in one SQLite database (default `outputs/itc.db`):
- `datasets`: content-addressed CSV pairs (dataset_id = sha256(reg_bytes + g2b_bytes)[:16])
- `action_executions`: exactly-once gate (action_id PK)
- `outbox`: mock vendor emails (server-generated text only, never CSV free text)
- `ledger`: mock reversal journal entries (server-generated narration only)
- `audit`: append-only hash-chained log of every tool call (itc_guard/audit.py)

Note on denials: TrueForge blocks denied gated calls before they reach the MCP server, so the
server only ever sees approved calls. Denials are recorded in the TrueForge session, not here.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from itc_guard.audit import (
    append_audit_with_meta,
    default_checkpoint_path,
    ensure_audit_table,
    get_db_lock,
    verify_chain,
    write_checkpoint_atomic,
)
from itc_guard.engine import run
from itc_guard.normalise import ZERO, aggregate_precision, money
from itc_guard.report import Item, Report
from itc_guard.validate import ParsedRow

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS datasets (
    dataset_id TEXT PRIMARY KEY,
    register_file TEXT NOT NULL,
    gstr2b_file TEXT NOT NULL,
    register_bytes BLOB NOT NULL,
    gstr2b_bytes BLOB NOT NULL,
    register_source_path TEXT NOT NULL DEFAULT '',
    gstr2b_source_path TEXT NOT NULL DEFAULT '',
    register_sha256 TEXT NOT NULL DEFAULT '',
    gstr2b_sha256 TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dataset_confirmations (
    dataset_id TEXT PRIMARY KEY,
    confirmations_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS action_executions (
    action_id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    result_ref TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_id TEXT UNIQUE NOT NULL,
    dataset_id TEXT NOT NULL,
    gstin TEXT NOT NULL,
    recipient TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    item_ids_json TEXT NOT NULL,
    amount_at_risk TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_id TEXT UNIQUE NOT NULL,
    dataset_id TEXT NOT NULL,
    entry_type TEXT NOT NULL,
    item_ids_json TEXT NOT NULL,
    amount TEXT NOT NULL,
    narration TEXT NOT NULL,
    debit_account TEXT NOT NULL DEFAULT '',
    credits_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
"""


def dataset_id_for_bytes(
    register_bytes: bytes,
    gstr2b_bytes: bytes,
    register_file: str = "purchase_register.csv",
    gstr2b_file: str = "gstr2b.csv",
) -> str:
    """Framed SHA-256 over source filenames and file bytes (first 16 hex).

    Incorporating source filenames prevents file:row evidence drift when identical bytes are
    loaded under different filenames, while keeping identical filenames content-addressed.
    """
    h = hashlib.sha256()
    for part in (register_file.encode("utf-8"), gstr2b_file.encode("utf-8"), register_bytes, gstr2b_bytes):
        h.update(len(part).to_bytes(8, "big"))
        h.update(part)
    return h.hexdigest()[:16]


def action_id_for(dataset_id: str, kind: str, gstin: str, item_ids: list[str]) -> str:
    """Deterministic action_id: first 12 hex of sha256(dataset_id|kind|gstin|sorted item_ids)."""
    key = f"{dataset_id}|{kind}|{gstin}|{','.join(sorted(item_ids))}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


REVERSAL_DEBIT_ACCOUNT = "ITC Reversal A/c"
REVERSAL_CREDIT_ACCOUNTS = (
    ("igst", "Input IGST A/c"),
    ("cgst", "Input CGST A/c"),
    ("sgst", "Input SGST A/c"),
    ("cess", "Input Cess A/c"),
)


def build_reversal_preview(
    it: Item,
    books_row: ParsedRow,
    *,
    books_itc: Decimal | None = None,
) -> dict[str, Any]:
    """Generate reversal journal preview strictly from normalised fields and refs (E18)."""
    amount = f"{it.at_risk:.2f}"
    credits = [
        {"account": account, "amount": f"{getattr(books_row, head):.2f}"}
        for head, account in REVERSAL_CREDIT_ACCOUNTS
        if getattr(books_row, head) > ZERO
    ]
    credit_total = sum(
        (getattr(books_row, head) for head, _ in REVERSAL_CREDIT_ACCOUNTS if getattr(books_row, head) > ZERO),
        ZERO,
    )
    preview: dict[str, Any] = {
        "narration": build_journal_narration(it),
        "debit": {"account": REVERSAL_DEBIT_ACCOUNT, "amount": amount},
        "credits": credits,
        "amount": amount,
        "debit_total": amount,
        "credit_total": f"{credit_total:.2f}",
        "balance": f"Dr ₹{amount} == Cr ₹{credit_total:.2f}",
    }
    if books_itc is not None:
        after = books_itc - it.at_risk
        preview["itc_effect"] = f"Books ITC: before ₹{books_itc:.2f} → after ₹{after:.2f}"
    return preview


@aggregate_precision()
def compute_proposed_actions(dataset_id: str, report: Report) -> list[dict[str, Any]]:
    """Compute the exact proposed actions (with E18-safe previews) for a reconciled report.

    - One `vendor_email` per GSTIN covering all open vendor-email items for that GSTIN.
    - One `reversal_entry` per `DUPLICATE_IN_BOOKS` item.
    - Confirmed items drop out automatically because their action is None.
    """
    actions: list[dict[str, Any]] = []

    by_gstin: dict[str, list[Item]] = {}
    duplicates: list[Item] = []
    books_rows = {row.ref: row for row in report.register_rows}
    gstr2b_rows = {row.ref: row for row in report.gstr2b_rows}
    books_itc = report.totals.books_itc.amount if report.totals is not None else ZERO
    for it in report.items:
        if it.action == "vendor_email":
            by_gstin.setdefault(it.gstin, []).append(it)
        elif it.action == "reversal_entry":
            duplicates.append(it)

    for gstin in sorted(by_gstin):
        items = sorted(by_gstin[gstin], key=lambda x: x.id)
        item_ids = [it.id for it in items]
        refs = [it.books_ref for it in items if it.books_ref]
        total_risk = sum((it.at_risk for it in items), ZERO)
        aid = action_id_for(dataset_id, "vendor_email", gstin, item_ids)
        subject, body = build_vendor_email_text(gstin, items, books_rows, gstr2b_rows)
        actions.append(
            {
                "action_id": aid,
                "kind": "vendor_email",
                "gstin": gstin,
                "item_ids": item_ids,
                "refs": refs,
                "amount_at_risk": f"{total_risk:.2f}",
                "summary": f"Vendor email to {gstin} for {len(item_ids)} item(s), Rs {total_risk:.2f} at risk",
                "preview": {
                    "subject": subject,
                    "body": body,
                    "itc_effect": f"Books ITC: before ₹{books_itc:.2f} → after ₹{books_itc:.2f}",
                },
            }
        )

    for it in sorted(duplicates, key=lambda x: x.id):
        item_ids = [it.id]
        refs = [it.books_ref] if it.books_ref else []
        aid = action_id_for(dataset_id, "reversal_entry", it.gstin, item_ids)
        actions.append(
            {
                "action_id": aid,
                "kind": "reversal_entry",
                "gstin": it.gstin,
                "item_ids": item_ids,
                "refs": refs,
                "amount_at_risk": f"{it.at_risk:.2f}",
                "summary": f"Reversal entry for duplicate {it.id} ({it.invoice_no}), Rs {it.at_risk:.2f}",
                "preview": build_reversal_preview(it, books_rows[it.books_ref], books_itc=books_itc),
            }
        )

    return actions


@aggregate_precision()
def build_vendor_email_text(
    gstin: str, items: list[Item], books_rows: dict[str, ParsedRow], gstr2b_rows: dict[str, ParsedRow]
) -> tuple[str, str]:
    """Generate vendor-ready wording from normalized identifiers and parsed amounts only (E18)."""
    subject = f"Action needed: GSTR-1 corrections for {len(items)} invoice(s) — GSTIN {gstin}"
    lines = ["Please review these invoices and make the indicated corrections in your GSTR-1:"]
    for it in items:
        row = books_rows[it.books_ref]
        tax_heads = ", ".join(
            f"{head.upper()} INR {getattr(row, head):.2f}" for head, _ in REVERSAL_CREDIT_ACCOUNTS if head != "cess"
        )
        if row.cess > ZERO:
            tax_heads += f", CESS INR {row.cess:.2f}"
        instruction = {
            "MISSING_IN_2B": "not found in our GSTR-2B; please report it in your GSTR-1",
            "TAX_HEAD_MISMATCH": "tax type differs (IGST vs CGST+SGST); please amend place of supply",
        }.get(it.category)
        if it.category == "VALUE_MISMATCH":
            matching_row = gstr2b_rows[it.gstr2b_ref]
            tax_fields = ("igst", "cgst", "sgst", "cess")
            difference = max(
                abs(row.taxable_value - matching_row.taxable_value),
                sum((abs(getattr(row, f) - getattr(matching_row, f)) for f in tax_fields), ZERO),
            )
            instruction = f"amount differs from our books by INR {difference:.2f}; please verify and amend"
        if instruction is None:
            raise ValueError(f"vendor email does not support category {it.category!r}")
        lines.append(
            f"- Invoice {it.invoice_no}; date {row.invoice_date.isoformat()}; "
            f"taxable value INR {row.taxable_value:.2f}; "
            f"tax as booked: {tax_heads} (total INR {row.tax:.2f}); {instruction}."
        )
    return subject, "\n".join(lines)


def build_journal_narration(it: Item) -> str:
    """Generate reversal narration strictly from the normalized invoice and source ref (E18)."""
    return f"ITC reversal — duplicate entry {it.invoice_no} ({it.books_ref}), INR {it.at_risk:.2f}"


@aggregate_precision()
def _parse_money_str(raw: str) -> Decimal | None:
    try:
        return money(Decimal(str(raw).strip()))
    except (InvalidOperation, ValueError):
        return None


@aggregate_precision()
def check_balanced_entry(preview: dict[str, Any]) -> tuple[bool, str]:
    """Verify double-entry balance: debit amount > 0, equals entry amount and sum(credits)."""
    debit = preview.get("debit") or {}
    credits = preview.get("credits") or []
    entry_amt = _parse_money_str(str(preview.get("amount", "")))
    debit_amt = _parse_money_str(str(debit.get("amount", "")))
    if entry_amt is None or debit_amt is None or debit_amt <= ZERO or entry_amt != debit_amt:
        return (
            False,
            f"invalid or mismatched debit/entry amount ({debit.get('amount')!r} vs {preview.get('amount')!r})",
        )
    if not credits:
        return False, "journal entry has no credit lines"
    credit_total = ZERO
    for line in credits:
        camt = _parse_money_str(str((line or {}).get("amount", "")))
        if camt is None or camt <= ZERO:
            return False, f"invalid credit line amount: {line!r}"
        credit_total += camt
    if credit_total != debit_amt:
        return False, f"unbalanced journal entry: Dr {debit_amt:.2f} != Cr {credit_total:.2f}"
    return True, f"balanced Dr {debit_amt:.2f} == Cr {credit_total:.2f}"


@aggregate_precision()
def compute_itc_effect(
    report: Report,
    ledger_rows: list[dict[str, Any]],
    outbox_rows: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    """Compute the deterministic GSTR-3B ITC effect of reconciliation and posted actions."""
    assert report.totals is not None
    t = report.totals
    reversals_posted = sum((_parse_money_str(str(r.get("amount", "0"))) or ZERO for r in ledger_rows), ZERO)
    emails_sent = sum(
        (_parse_money_str(str(r.get("amount_at_risk", "0"))) or ZERO for r in (outbox_rows or [])),
        ZERO,
    )
    dups_total = sum((it.at_risk for it in report.items if it.category == "DUPLICATE_IN_BOOKS"), ZERO)
    vendor_total = sum((it.at_risk for it in report.items if it.action == "vendor_email"), ZERO)
    net_books_itc = t.books_itc.amount - reversals_posted
    remaining_at_risk = max(ZERO, t.at_risk.amount - reversals_posted)
    return {
        "books_itc": f"{t.books_itc.amount:.2f}",
        "gstr2b_itc": f"{t.gstr2b_itc.amount:.2f}",
        "itc_supported_by_2b": f"{t.itc_supported_by_2b.amount:.2f}",
        "at_risk": f"{t.at_risk.amount:.2f}",
        "reversals_posted": f"{reversals_posted:.2f}",
        "reversals_pending": f"{max(ZERO, dups_total - reversals_posted):.2f}",
        "net_books_itc_after_reversals": f"{net_books_itc:.2f}",
        "remaining_at_risk": f"{remaining_at_risk:.2f}",
        "vendor_followup_at_risk": f"{vendor_total:.2f}",
        "vendor_emails_sent_at_risk": f"{emails_sent:.2f}",
        "held_pending_confirmation": f"{t.held_pending_confirmation.amount:.2f}",
    }


def _verify_written_tx(
    conn: sqlite3.Connection,
    *,
    kind: str,
    dataset_id: str,
    action_id: str,
    result_ref: str,
    audit_id: int,
    audit_hash: str,
) -> None:
    """Post-write verification inside the active transaction before COMMIT."""
    ae = conn.execute(
        "SELECT dataset_id, kind, status, result_ref FROM action_executions WHERE action_id = ?",
        (action_id,),
    ).fetchone()
    if ae is None or ae["dataset_id"] != dataset_id or ae["kind"] != kind or ae["result_ref"] != result_ref:
        raise RuntimeError(f"post-write verification failed: action_executions mismatch for {action_id}")
    if ae["status"] != "executed":
        raise RuntimeError(f"post-write verification failed: unexpected status {ae['status']!r} for {action_id}")

    aud = conn.execute("SELECT row_hash, outcome, dataset_id FROM audit WHERE id = ?", (audit_id,)).fetchone()
    if aud is None or aud["row_hash"] != audit_hash or aud["outcome"] != "executed" or aud["dataset_id"] != dataset_id:
        raise RuntimeError(f"post-write verification failed: audit row mismatch for {action_id}")

    if ":" not in result_ref:
        raise RuntimeError(f"post-write verification failed: invalid result_ref {result_ref!r}")
    table, row_id_raw = result_ref.split(":", 1)
    row_id = int(row_id_raw)
    if kind == "reversal_entry" and table == "ledger":
        row = conn.execute(
            "SELECT action_id, dataset_id, amount, debit_account, credits_json FROM ledger WHERE id = ?",
            (row_id,),
        ).fetchone()
        if row is None or row["action_id"] != action_id or row["dataset_id"] != dataset_id:
            raise RuntimeError(f"post-write verification failed: ledger row missing for {result_ref}")
        ok, msg = check_balanced_entry(
            {
                "amount": row["amount"],
                "debit": {"account": row["debit_account"], "amount": row["amount"]},
                "credits": json.loads(row["credits_json"]),
            }
        )
        if not ok:
            raise RuntimeError(f"post-write verification failed: {msg}")
    elif kind == "vendor_email" and table == "outbox":
        row = conn.execute(
            "SELECT action_id, dataset_id, recipient, amount_at_risk FROM outbox WHERE id = ?",
            (row_id,),
        ).fetchone()
        if (
            row is None
            or row["action_id"] != action_id
            or row["dataset_id"] != dataset_id
            or not row["recipient"]
            or _parse_money_str(row["amount_at_risk"]) is None
        ):
            raise RuntimeError(f"post-write verification failed: outbox row invalid for {result_ref}")
    else:
        raise RuntimeError(f"post-write verification failed: unexpected kind/table {kind!r}/{table!r}")


@dataclass
class ExecutionCheck:
    """Post-write check of one executed gated action (shared by verify_post_write and verify_outcome)."""

    action_id: str
    kind: str
    result_ref: str
    row_problem: str | None = None  # first row-level failure, worded as verify_post_write reports it
    audit_missing: bool = False  # no 'executed' audit entry names this action_id
    duplicate_rows: int = 1  # outbox rows for this GSTIN / ledger rows for these item ids (must be 1)
    gstin: str | None = None
    debit: Decimal | None = None
    credit: Decimal | None = None

    @property
    def ok(self) -> bool:
        return self.row_problem is None and not self.audit_missing and self.duplicate_rows == 1


@dataclass
class PostWriteFindings:
    chain_ok: bool
    chain_msg: str
    checks: list[ExecutionCheck] = field(default_factory=list)
    orphan_refs: list[str] = field(default_factory=list)  # outbox/ledger rows no executed action points at


@aggregate_precision()
def post_write_findings(db_path: str | Path, dataset_id: str) -> PostWriteFindings:
    """Read-only post-write checks of every executed action of a dataset (opens the DB with mode=ro).

    Per executed action: execution status, result_ref, its outbox/ledger row, Dr == Cr for a reversal,
    one 'executed' audit entry, and exactly one outbox row per vendor GSTIN / one ledger row per
    reversed item set. Dataset-wide: the audit hash chain and outbox/ledger rows with no execution.
    """
    db_p = Path(db_path)
    ok_chain, _cnt, chain_msg = verify_chain(db_p)
    findings = PostWriteFindings(chain_ok=ok_chain, chain_msg=chain_msg)
    if not db_p.exists():
        return findings
    uri = f"{db_p.resolve().as_uri()}?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if not {"action_executions", "outbox", "ledger"} <= tables:
            return findings
        execs = conn.execute(
            "SELECT action_id, kind, status, result_ref FROM action_executions WHERE dataset_id = ? ORDER BY rowid",
            (dataset_id,),
        ).fetchall()
        audited_aids: set[str | None] = set()
        if "audit" in tables:
            aud_rows = conn.execute(
                "SELECT args_json FROM audit WHERE dataset_id = ? AND outcome = 'executed' AND tool IN (?, ?)",
                (dataset_id, "send_vendor_email", "post_journal_entry"),
            ).fetchall()
            audited_aids = {json.loads(r["args_json"]).get("action_id") for r in aud_rows}
        referenced: set[str] = set()
        for ex in execs:
            ref = str(ex["result_ref"])
            chk = ExecutionCheck(action_id=str(ex["action_id"]), kind=str(ex["kind"]), result_ref=ref)
            chk.audit_missing = chk.action_id not in audited_aids
            findings.checks.append(chk)
            if ex["status"] != "executed":
                chk.row_problem = f"unexpected execution status {ex['status']!r} for {ex['action_id']}"
                continue
            table, _, rid_s = ref.partition(":")
            if not rid_s.isdigit():
                chk.row_problem = f"malformed result_ref {ref!r} for {ex['action_id']}"
                continue
            rid = int(rid_s)
            referenced.add(f"{table}:{rid}")
            if ex["kind"] == "reversal_entry" and table == "ledger":
                row = conn.execute(
                    "SELECT action_id, dataset_id, amount, debit_account, credits_json, item_ids_json "
                    "FROM ledger WHERE id = ?",
                    (rid,),
                ).fetchone()
                if row is None or row["action_id"] != ex["action_id"] or row["dataset_id"] != dataset_id:
                    chk.row_problem = f"missing or mismatched ledger row {ref}"
                    continue
                credits = json.loads(row["credits_json"])
                chk.debit = _parse_money_str(row["amount"])
                chk.credit = sum(
                    (_parse_money_str(str((c or {}).get("amount", ""))) or ZERO for c in credits),
                    ZERO,
                )
                ok_bal, bal_msg = check_balanced_entry(
                    {
                        "amount": row["amount"],
                        "debit": {"account": row["debit_account"], "amount": row["amount"]},
                        "credits": credits,
                    }
                )
                if not ok_bal:
                    chk.row_problem = f"ledger row {ref} {bal_msg}"
                (chk.duplicate_rows,) = conn.execute(
                    "SELECT COUNT(*) FROM ledger WHERE dataset_id = ? AND item_ids_json = ?",
                    (dataset_id, row["item_ids_json"]),
                ).fetchone()
            elif ex["kind"] == "vendor_email" and table == "outbox":
                row = conn.execute(
                    "SELECT action_id, dataset_id, gstin, recipient, amount_at_risk FROM outbox WHERE id = ?",
                    (rid,),
                ).fetchone()
                if row is None or row["action_id"] != ex["action_id"] or row["dataset_id"] != dataset_id:
                    chk.row_problem = f"missing or mismatched outbox row {ref}"
                    continue
                chk.gstin = str(row["gstin"])
                if not row["recipient"] or _parse_money_str(row["amount_at_risk"]) is None:
                    chk.row_problem = f"invalid outbox row {ref}"
                (chk.duplicate_rows,) = conn.execute(
                    "SELECT COUNT(*) FROM outbox WHERE dataset_id = ? AND gstin = ?",
                    (dataset_id, row["gstin"]),
                ).fetchone()
            else:
                chk.row_problem = f"unsupported execution target {ex['kind']!r} -> {ref!r}"
        for table in ("outbox", "ledger"):
            for r in conn.execute(f"SELECT id FROM {table} WHERE dataset_id = ? ORDER BY id", (dataset_id,)):
                if f"{table}:{r['id']}" not in referenced:
                    findings.orphan_refs.append(f"{table}:{r['id']}")
    return findings


def verify_post_write(db_path: str | Path, dataset_id: str) -> tuple[bool, str]:
    """Read-only post-write verification of executions, outbox/ledger balance, and audit chain."""
    f = post_write_findings(db_path, dataset_id)
    if not f.chain_ok:
        return False, f"audit chain verification failed: {f.chain_msg}"
    for chk in f.checks:
        if chk.row_problem is not None:
            return False, chk.row_problem
    missing_aud = [chk.action_id for chk in f.checks if chk.audit_missing]
    if missing_aud:
        return False, f"executed action(s) missing executed audit entry: {missing_aud}"
    for chk in f.checks:
        if chk.duplicate_rows != 1:
            table = "outbox" if chk.kind == "vendor_email" else "ledger"
            return False, f"{chk.duplicate_rows} {table} rows for executed action {chk.action_id} (expected 1)"
    if f.orphan_refs:
        return False, f"write row(s) with no executed action: {f.orphan_refs}"
    return True, f"OK: {len(f.checks)} executed write(s) verified (outbox/ledger, Dr==Cr, audit chain)"


class ITCStore:
    """SQLite-backed state store for the ITC Guard MCP server."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.checkpoint_path = default_checkpoint_path(self.db_path)
        self._lock = get_db_lock(self.db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(self._connect()) as conn:
            conn.executescript(SCHEMA_SQL)
            self._ensure_dataset_columns(conn)
            self._ensure_ledger_columns(conn)
            ensure_audit_table(conn)

    @staticmethod
    def _ensure_dataset_columns(conn: sqlite3.Connection) -> None:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(datasets)")}
        for col in ("register_source_path", "gstr2b_source_path", "register_sha256", "gstr2b_sha256"):
            if col not in columns:
                conn.execute(f"ALTER TABLE datasets ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")

    @staticmethod
    def _ensure_ledger_columns(conn: sqlite3.Connection) -> None:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(ledger)")}
        if "debit_account" not in columns:
            conn.execute("ALTER TABLE ledger ADD COLUMN debit_account TEXT NOT NULL DEFAULT ''")
        if "credits_json" not in columns:
            conn.execute("ALTER TABLE ledger ADD COLUMN credits_json TEXT NOT NULL DEFAULT '[]'")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    def _write_checkpoint(self, last_seq: int, last_hash: str, dataset_id: str | None, ts: str) -> None:
        write_checkpoint_atomic(
            self.checkpoint_path,
            last_seq=last_seq,
            last_hash=last_hash,
            dataset_id=dataset_id,
            ts=ts,
        )

    def log_audit(
        self,
        tool: str,
        args: dict[str, Any],
        outcome: str,
        dataset_id: str | None = None,
        *,
        _before_checkpoint_write: Callable[[], None] | None = None,
    ) -> int:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row_id, row_hash, ts = append_audit_with_meta(conn, tool, args, outcome, dataset_id)
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
            if _before_checkpoint_write is not None:
                _before_checkpoint_write()
            self._write_checkpoint(row_id, row_hash, dataset_id, ts)
            return row_id

    def save_dataset(
        self,
        dataset_id: str,
        register_file: str,
        gstr2b_file: str,
        register_bytes: bytes,
        gstr2b_bytes: bytes,
        *,
        register_source_path: str | Path | None = None,
        gstr2b_source_path: str | Path | None = None,
        audit_args: dict[str, Any] | None = None,
        audit_outcome: str | None = None,
    ) -> None:
        now = datetime.now(UTC).isoformat()
        reg_src = str(register_source_path) if register_source_path is not None else ""
        g2b_src = str(gstr2b_source_path) if gstr2b_source_path is not None else ""
        reg_sha = hashlib.sha256(register_bytes).hexdigest()
        g2b_sha = hashlib.sha256(gstr2b_bytes).hexdigest()
        with self._lock:
            conn = self._connect()
            audit_meta: tuple[int, str, str] | None = None
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO datasets (
                        dataset_id, register_file, gstr2b_file, register_bytes, gstr2b_bytes,
                        register_source_path, gstr2b_source_path, register_sha256, gstr2b_sha256, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(dataset_id) DO UPDATE SET
                        register_source_path = CASE
                            WHEN excluded.register_source_path != '' THEN excluded.register_source_path
                            ELSE datasets.register_source_path
                        END,
                        gstr2b_source_path = CASE
                            WHEN excluded.gstr2b_source_path != '' THEN excluded.gstr2b_source_path
                            ELSE datasets.gstr2b_source_path
                        END,
                        register_sha256 = excluded.register_sha256,
                        gstr2b_sha256 = excluded.gstr2b_sha256
                    """,
                    (
                        dataset_id,
                        register_file,
                        gstr2b_file,
                        register_bytes,
                        gstr2b_bytes,
                        reg_src,
                        g2b_src,
                        reg_sha,
                        g2b_sha,
                        now,
                    ),
                )
                if audit_args is not None and audit_outcome is not None:
                    audit_meta = append_audit_with_meta(conn, "load_month", audit_args, audit_outcome, dataset_id)
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
            if audit_meta is not None:
                self._write_checkpoint(audit_meta[0], audit_meta[1], dataset_id, audit_meta[2])

    def save_confirmations(
        self,
        dataset_id: str,
        confirmations: list[dict[str, str]],
        *,
        audit_args: dict[str, Any] | None = None,
        audit_outcome: str | None = None,
    ) -> None:
        """Persist non-empty confirmation decisions. Never accepts empty list (use clear_confirmations)."""
        if not confirmations:
            raise ValueError("save_confirmations requires non-empty confirmations; use clear_confirmations to reset")
        now = datetime.now(UTC).isoformat()
        payload = json.dumps(confirmations, sort_keys=True)
        with self._lock:
            conn = self._connect()
            audit_meta: tuple[int, str, str] | None = None
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO dataset_confirmations (dataset_id, confirmations_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(dataset_id) DO UPDATE SET confirmations_json = excluded.confirmations_json,
                                                          updated_at = excluded.updated_at
                    """,
                    (dataset_id, payload, now),
                )
                if audit_args is not None and audit_outcome is not None:
                    audit_meta = append_audit_with_meta(conn, "reconcile", audit_args, audit_outcome, dataset_id)
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
            if audit_meta is not None:
                self._write_checkpoint(audit_meta[0], audit_meta[1], dataset_id, audit_meta[2])

    def clear_confirmations(
        self,
        dataset_id: str,
        *,
        confirm_reset: bool = False,
        audit_args: dict[str, Any] | None = None,
    ) -> None:
        """Explicitly clear saved confirmations when confirm_reset=True and no gated actions executed."""
        if not confirm_reset:
            raise ValueError("explicit confirm_reset=True is required to clear saved confirmations")
        if self.get_dataset(dataset_id) is None:
            raise ValueError(f"unknown dataset_id {dataset_id!r}")
        if self.list_executions(dataset_id):
            raise ValueError("cannot reset confirmations after gated actions have been executed")
        with self._lock:
            conn = self._connect()
            audit_meta: tuple[int, str, str] | None = None
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM dataset_confirmations WHERE dataset_id = ?", (dataset_id,))
                if audit_args is not None:
                    audit_meta = append_audit_with_meta(
                        conn, "reconcile", audit_args, "ok:reset_confirmations", dataset_id
                    )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
            if audit_meta is not None:
                self._write_checkpoint(audit_meta[0], audit_meta[1], dataset_id, audit_meta[2])

    def get_confirmations(self, dataset_id: str) -> list[dict[str, str]]:
        with contextlib.closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT confirmations_json FROM dataset_confirmations WHERE dataset_id = ?", (dataset_id,)
            ).fetchone()
        return json.loads(row["confirmations_json"]) if row else []

    def get_dataset(self, dataset_id: str) -> dict[str, Any] | None:
        with contextlib.closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM datasets WHERE dataset_id = ?", (dataset_id,)).fetchone()
        return dict(row) if row else None

    def run_engine_for_dataset(
        self,
        dataset_id: str,
        confirmations: list[dict[str, str]] | dict[str, str] | None = None,
    ) -> Report | None:
        ds = self.get_dataset(dataset_id)
        if ds is None:
            return None
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            reg_path = tmp_dir / ds["register_file"]
            # Separate directories preserve both byte streams even with identical basenames.
            (tmp_dir / "2b").mkdir()
            g2b_path = tmp_dir / "2b" / ds["gstr2b_file"]
            reg_path.write_bytes(ds["register_bytes"])
            g2b_path.write_bytes(ds["gstr2b_bytes"])
            return run(reg_path, g2b_path, confirmations=confirmations)

    @staticmethod
    def _source_is_stale(conn: sqlite3.Connection, dataset_id: str) -> bool:
        """Rule 6: re-hash both stored input files before any write; stale if missing or SHA-256 differs."""
        row = conn.execute(
            """
            SELECT register_source_path, gstr2b_source_path, register_sha256, gstr2b_sha256,
                   register_bytes, gstr2b_bytes
            FROM datasets WHERE dataset_id = ?
            """,
            (dataset_id,),
        ).fetchone()
        if row is None:
            return True
        reg_src = str(row["register_source_path"] or "")
        g2b_src = str(row["gstr2b_source_path"] or "")
        # Direct in-DB unit tests that call save_dataset() without disk paths have no files to re-hash.
        if not reg_src and not g2b_src:
            return False
        if not reg_src or not g2b_src:
            return True
        reg_p = Path(reg_src)
        g2b_p = Path(g2b_src)
        if not reg_p.is_file() or not g2b_p.is_file():
            return True
        try:
            actual_reg = hashlib.sha256(reg_p.read_bytes()).hexdigest()
            actual_g2b = hashlib.sha256(g2b_p.read_bytes()).hexdigest()
        except OSError:
            return True
        expected_reg = str(row["register_sha256"] or "") or hashlib.sha256(bytes(row["register_bytes"])).hexdigest()
        expected_g2b = str(row["gstr2b_sha256"] or "") or hashlib.sha256(bytes(row["gstr2b_bytes"])).hexdigest()
        return actual_reg != expected_reg or actual_g2b != expected_g2b

    def _execute_gated_tx(
        self,
        *,
        tool_name: str,
        kind: str,
        dataset_id: str,
        action_id: str,
        proposed_count: int,
        audit_args: dict[str, Any],
        insert_fn: Callable[[sqlite3.Connection, str], str],
        success_extra: dict[str, Any],
        _before_second_insert: Callable[[], None] | None = None,
        _before_checkpoint_write: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Check source freshness, idempotency/cap, target table write, action_executions, and audit atomically."""
        now = datetime.now(UTC).isoformat()
        with self._lock:
            conn = self._connect()
            audit_meta: tuple[int, str, str]
            result: dict[str, Any]
            try:
                conn.execute("BEGIN IMMEDIATE")
                if self._source_is_stale(conn, dataset_id):
                    audit_meta = append_audit_with_meta(
                        conn, tool_name, audit_args, "rejected_stale_source", dataset_id
                    )
                    conn.execute("COMMIT")
                    result = {
                        "status": "rejected_stale_source",
                        "action_id": action_id,
                        "note": (
                            "Input files changed since this action was proposed. Retype the instruction to re-verify."
                        ),
                    }
                else:
                    existing = conn.execute(
                        "SELECT result_ref FROM action_executions WHERE action_id = ?", (action_id,)
                    ).fetchone()
                    if existing is not None:
                        audit_meta = append_audit_with_meta(conn, tool_name, audit_args, "already_executed", dataset_id)
                        conn.execute("COMMIT")
                        result = {
                            "status": "already_executed",
                            "action_id": action_id,
                            "result_ref": existing["result_ref"],
                            "note": "Completed earlier. Do not call again.",
                        }
                    else:
                        (exec_count,) = conn.execute(
                            "SELECT COUNT(*) FROM action_executions WHERE dataset_id = ?", (dataset_id,)
                        ).fetchone()
                        if exec_count >= proposed_count:
                            audit_meta = append_audit_with_meta(conn, tool_name, audit_args, "rejected_cap", dataset_id)
                            conn.execute("COMMIT")
                            result = {
                                "status": "rejected_cap",
                                "action_id": action_id,
                                "reason": f"execution cap reached ({exec_count}/{proposed_count} actions for dataset)",
                            }
                        else:
                            result_ref = insert_fn(conn, now)
                            if _before_second_insert is not None:
                                _before_second_insert()
                            conn.execute(
                                """
                                INSERT INTO action_executions (
                                    action_id, dataset_id, kind, status, created_at, result_ref
                                ) VALUES (?, ?, ?, ?, ?, ?)
                                """,
                                (action_id, dataset_id, kind, "executed", now, result_ref),
                            )
                            audit_meta = append_audit_with_meta(conn, tool_name, audit_args, "executed", dataset_id)
                            _verify_written_tx(
                                conn,
                                kind=kind,
                                dataset_id=dataset_id,
                                action_id=action_id,
                                result_ref=result_ref,
                                audit_id=audit_meta[0],
                                audit_hash=audit_meta[1],
                            )
                            conn.execute("COMMIT")
                            result = {
                                "status": "executed",
                                "action_id": action_id,
                                "result_ref": result_ref,
                                "post_write_verified": True,
                                **success_extra,
                            }
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

            if _before_checkpoint_write is not None:
                _before_checkpoint_write()
            self._write_checkpoint(audit_meta[0], audit_meta[1], dataset_id, audit_meta[2])
            return result

    def execute_vendor_email(
        self,
        dataset_id: str,
        action_id: str,
        gstin: str,
        item_ids: list[str],
        amount_at_risk: str,
        *,
        audit_args: dict[str, Any] | None = None,
        _before_second_insert: Callable[[], None] | None = None,
        _before_checkpoint_write: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Execute send_vendor_email enforcing server-side rules 1-5 and audit logging atomically."""
        eff_audit = audit_args or {
            "dataset_id": dataset_id,
            "action_id": action_id,
            "gstin": gstin,
            "item_ids": item_ids,
            "amount_at_risk": amount_at_risk,
        }
        confirmations = self.get_confirmations(dataset_id)
        report = self.run_engine_for_dataset(dataset_id, confirmations=confirmations)
        if report is None:
            res = {"status": "rejected_not_proposed", "reason": f"unknown dataset_id {dataset_id!r}"}
            self.log_audit("send_vendor_email", eff_audit, res["status"], dataset_id)
            return res

        proposed = compute_proposed_actions(dataset_id, report)
        match = next((a for a in proposed if a["action_id"] == action_id), None)
        parsed_amount = _parse_money_str(amount_at_risk)
        if (
            match is None
            or match["kind"] != "vendor_email"
            or match["gstin"] != gstin.strip().upper()
            or sorted(match["item_ids"]) != sorted(item_ids)
            or parsed_amount is None
            or parsed_amount != Decimal(match["amount_at_risk"])
        ):
            res = {
                "status": "rejected_not_proposed",
                "reason": "arguments do not exactly match any proposed vendor_email action for this dataset",
            }
            self.log_audit("send_vendor_email", eff_audit, res["status"], dataset_id)
            return res

        item_by_id = {it.id: it for it in report.items}
        items = [item_by_id[iid] for iid in match["item_ids"]]
        books_rows = {row.ref: row for row in report.register_rows}
        gstr2b_rows = {row.ref: row for row in report.gstr2b_rows}
        subject, body = build_vendor_email_text(match["gstin"], items, books_rows, gstr2b_rows)
        recipient = f"accounts+{match['gstin']}@vendor.example"

        def _insert_outbox(conn: sqlite3.Connection, now: str) -> str:
            cur = conn.execute(
                """
                INSERT INTO outbox (
                    action_id, dataset_id, gstin, recipient, subject, body, item_ids_json, amount_at_risk, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action_id,
                    dataset_id,
                    match["gstin"],
                    recipient,
                    subject,
                    body,
                    json.dumps(match["item_ids"]),
                    match["amount_at_risk"],
                    now,
                ),
            )
            return f"outbox:{cur.lastrowid}"

        return self._execute_gated_tx(
            tool_name="send_vendor_email",
            kind="vendor_email",
            dataset_id=dataset_id,
            action_id=action_id,
            proposed_count=len(proposed),
            audit_args=eff_audit,
            insert_fn=_insert_outbox,
            success_extra={
                "recipient": recipient,
                "subject": subject,
                "item_ids": match["item_ids"],
                "amount_at_risk": match["amount_at_risk"],
            },
            _before_second_insert=_before_second_insert,
            _before_checkpoint_write=_before_checkpoint_write,
        )

    def execute_journal_entry(
        self,
        dataset_id: str,
        action_id: str,
        item_ids: list[str],
        amount: str,
        *,
        audit_args: dict[str, Any] | None = None,
        _before_second_insert: Callable[[], None] | None = None,
        _before_checkpoint_write: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Execute post_journal_entry enforcing server-side rules 1-5 and audit logging atomically."""
        eff_audit = audit_args or {
            "dataset_id": dataset_id,
            "action_id": action_id,
            "item_ids": item_ids,
            "amount": amount,
        }
        confirmations = self.get_confirmations(dataset_id)
        report = self.run_engine_for_dataset(dataset_id, confirmations=confirmations)
        if report is None:
            res = {"status": "rejected_not_proposed", "reason": f"unknown dataset_id {dataset_id!r}"}
            self.log_audit("post_journal_entry", eff_audit, res["status"], dataset_id)
            return res

        proposed = compute_proposed_actions(dataset_id, report)
        match = next((a for a in proposed if a["action_id"] == action_id), None)
        parsed_amount = _parse_money_str(amount)
        if (
            match is None
            or match["kind"] != "reversal_entry"
            or sorted(match["item_ids"]) != sorted(item_ids)
            or parsed_amount is None
            or parsed_amount != Decimal(match["amount_at_risk"])
        ):
            res = {
                "status": "rejected_not_proposed",
                "reason": "arguments do not exactly match any proposed reversal_entry action for this dataset",
            }
            self.log_audit("post_journal_entry", eff_audit, res["status"], dataset_id)
            return res

        item_by_id = {it.id: it for it in report.items}
        it = item_by_id[match["item_ids"][0]]
        books_row = next(row for row in report.register_rows if row.ref == it.books_ref)
        preview = build_reversal_preview(it, books_row)
        balanced_ok, balance_msg = check_balanced_entry(preview)
        if not balanced_ok:
            res = {"status": "rejected_unbalanced", "action_id": action_id, "reason": balance_msg}
            self.log_audit("post_journal_entry", eff_audit, res["status"], dataset_id)
            return res
        narration = build_journal_narration(it)

        def _insert_ledger(conn: sqlite3.Connection, now: str) -> str:
            cur = conn.execute(
                """
                INSERT INTO ledger (
                    action_id, dataset_id, entry_type, item_ids_json, amount, narration,
                    debit_account, credits_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action_id,
                    dataset_id,
                    "reversal_entry",
                    json.dumps(match["item_ids"]),
                    match["amount_at_risk"],
                    narration,
                    preview["debit"]["account"],
                    json.dumps(preview["credits"]),
                    now,
                ),
            )
            return f"ledger:{cur.lastrowid}"

        res = self._execute_gated_tx(
            tool_name="post_journal_entry",
            kind="reversal_entry",
            dataset_id=dataset_id,
            action_id=action_id,
            proposed_count=len(proposed),
            audit_args=eff_audit,
            insert_fn=_insert_ledger,
            success_extra={
                "entry_type": "reversal_entry",
                "item_ids": match["item_ids"],
                "amount": match["amount_at_risk"],
                "narration": narration,
                "debit": preview["debit"],
                "credits": preview["credits"],
                "balanced": True,
                "balance_check": balance_msg,
            },
            _before_second_insert=_before_second_insert,
            _before_checkpoint_write=_before_checkpoint_write,
        )
        if res.get("status") == "executed":
            res["itc_effect"] = compute_itc_effect(report, self.list_ledger(dataset_id), self.list_outbox(dataset_id))
        return res

    def count_rows(self, table: str, dataset_id: str | None = None) -> int:
        if table not in ("datasets", "action_executions", "outbox", "ledger", "audit"):
            raise ValueError(f"unknown table {table!r}")
        with contextlib.closing(self._connect()) as conn:
            if dataset_id is None:
                (cnt,) = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
            else:
                (cnt,) = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE dataset_id = ?", (dataset_id,)).fetchone()
        return int(cnt)

    def list_outbox(self, dataset_id: str | None = None) -> list[dict[str, Any]]:
        with contextlib.closing(self._connect()) as conn:
            if dataset_id is None:
                rows = conn.execute("SELECT * FROM outbox ORDER BY id ASC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM outbox WHERE dataset_id = ? ORDER BY id ASC", (dataset_id,)
                ).fetchall()
        return [dict(r) for r in rows]

    def list_ledger(self, dataset_id: str | None = None) -> list[dict[str, Any]]:
        with contextlib.closing(self._connect()) as conn:
            if dataset_id is None:
                rows = conn.execute("SELECT * FROM ledger ORDER BY id ASC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM ledger WHERE dataset_id = ? ORDER BY id ASC", (dataset_id,)
                ).fetchall()
        result = []
        for row in rows:
            entry = dict(row)
            entry["credits"] = json.loads(entry.pop("credits_json"))
            entry["debit"] = {"account": entry["debit_account"], "amount": entry["amount"]}
            result.append(entry)
        return result

    def list_executions(self, dataset_id: str) -> dict[str, dict[str, Any]]:
        """Map executed action_id -> {status, result_ref, kind, created_at} for a dataset."""
        with contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT action_id, kind, status, result_ref, created_at FROM action_executions WHERE dataset_id = ?",
                (dataset_id,),
            ).fetchall()
        return {
            row["action_id"]: {
                "status": row["status"],
                "result_ref": row["result_ref"],
                "kind": row["kind"],
                "created_at": row["created_at"],
            }
            for row in rows
        }

    def list_rejected_action_ids(self, dataset_id: str) -> set[str]:
        """Action IDs for this dataset whose gated call reached the server and was rejected."""
        with contextlib.closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT args_json FROM audit WHERE dataset_id = ? AND tool IN (?, ?) AND outcome LIKE 'rejected_%'",
                (dataset_id, "send_vendor_email", "post_journal_entry"),
            ).fetchall()
        rejected: set[str] = set()
        for row in rows:
            try:
                args = json.loads(row["args_json"])
                aid = args.get("action_id")
                if aid:
                    rejected.add(str(aid))
            except (TypeError, ValueError, AttributeError):
                continue
        return rejected
