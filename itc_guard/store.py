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

import hashlib
import json
import sqlite3
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from itc_guard.audit import (
    append_audit_with_meta,
    default_checkpoint_path,
    ensure_audit_table,
    get_db_lock,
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


def build_reversal_preview(it: Item, books_row: ParsedRow) -> dict[str, Any]:
    """Generate reversal journal preview strictly from normalised fields and refs (E18)."""
    amount = f"{it.at_risk:.2f}"
    credits = [
        {"account": account, "amount": f"{getattr(books_row, head):.2f}"}
        for head, account in REVERSAL_CREDIT_ACCOUNTS
        if getattr(books_row, head) > ZERO
    ]
    return {
        "narration": build_journal_narration(it),
        "debit": {"account": REVERSAL_DEBIT_ACCOUNT, "amount": amount},
        "credits": credits,
        "amount": amount,
    }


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
                "preview": {"subject": subject, "body": body},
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
                "preview": build_reversal_preview(it, books_rows[it.books_ref]),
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


class ITCStore:
    """SQLite-backed state store for the ITC Guard MCP server."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.checkpoint_path = default_checkpoint_path(self.db_path)
        self._lock = get_db_lock(self.db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            self._ensure_ledger_columns(conn)
            ensure_audit_table(conn)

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
        audit_args: dict[str, Any] | None = None,
        audit_outcome: str | None = None,
    ) -> None:
        now = datetime.now(UTC).isoformat()
        with self._lock:
            conn = self._connect()
            audit_meta: tuple[int, str, str] | None = None
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT OR IGNORE INTO datasets (
                        dataset_id, register_file, gstr2b_file, register_bytes, gstr2b_bytes, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (dataset_id, register_file, gstr2b_file, register_bytes, gstr2b_bytes, now),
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
        with self._connect() as conn:
            row = conn.execute(
                "SELECT confirmations_json FROM dataset_confirmations WHERE dataset_id = ?", (dataset_id,)
            ).fetchone()
        return json.loads(row["confirmations_json"]) if row else []

    def get_dataset(self, dataset_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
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
        """Run idempotency/cap check, target table write, action_executions insert, and audit log atomically."""
        now = datetime.now(UTC).isoformat()
        with self._lock:
            conn = self._connect()
            audit_meta: tuple[int, str, str]
            result: dict[str, Any]
            try:
                conn.execute("BEGIN IMMEDIATE")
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
                            INSERT INTO action_executions (action_id, dataset_id, kind, status, created_at, result_ref)
                            VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (action_id, dataset_id, kind, "executed", now, result_ref),
                        )
                        audit_meta = append_audit_with_meta(conn, tool_name, audit_args, "executed", dataset_id)
                        conn.execute("COMMIT")
                        result = {
                            "status": "executed",
                            "action_id": action_id,
                            "result_ref": result_ref,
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

        return self._execute_gated_tx(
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
            },
            _before_second_insert=_before_second_insert,
            _before_checkpoint_write=_before_checkpoint_write,
        )

    def count_rows(self, table: str, dataset_id: str | None = None) -> int:
        if table not in ("datasets", "action_executions", "outbox", "ledger", "audit"):
            raise ValueError(f"unknown table {table!r}")
        with self._connect() as conn:
            if dataset_id is None:
                (cnt,) = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
            else:
                (cnt,) = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE dataset_id = ?", (dataset_id,)).fetchone()
        return int(cnt)

    def list_outbox(self, dataset_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if dataset_id is None:
                rows = conn.execute("SELECT * FROM outbox ORDER BY id ASC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM outbox WHERE dataset_id = ? ORDER BY id ASC", (dataset_id,)
                ).fetchall()
        return [dict(r) for r in rows]

    def list_ledger(self, dataset_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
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
        with self._connect() as conn:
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
