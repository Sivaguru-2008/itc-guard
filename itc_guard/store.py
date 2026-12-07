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

from itc_guard.audit import append_audit, ensure_audit_table
from itc_guard.engine import run
from itc_guard.normalise import ZERO, money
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


def dataset_id_for_bytes(register_bytes: bytes, gstr2b_bytes: bytes) -> str:
    """Content-addressed dataset id: first 16 hex of sha256(register_bytes + gstr2b_bytes)."""
    return hashlib.sha256(register_bytes + gstr2b_bytes).hexdigest()[:16]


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


def _parse_money_str(raw: str) -> Decimal | None:
    try:
        return money(Decimal(str(raw).strip()))
    except (InvalidOperation, ValueError):
        return None


class ITCStore:
    """SQLite-backed state store for the ITC Guard MCP server."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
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

    def log_audit(self, tool: str, args: dict[str, Any], outcome: str, dataset_id: str | None = None) -> int:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row_id, _ = append_audit(conn, tool, args, outcome, dataset_id)
            conn.execute("COMMIT")
            return row_id

    def save_dataset(
        self,
        dataset_id: str,
        register_file: str,
        gstr2b_file: str,
        register_bytes: bytes,
        gstr2b_bytes: bytes,
    ) -> None:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT OR IGNORE INTO datasets (
                    dataset_id, register_file, gstr2b_file, register_bytes, gstr2b_bytes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (dataset_id, register_file, gstr2b_file, register_bytes, gstr2b_bytes, now),
            )
            conn.execute("COMMIT")

    def save_confirmations(self, dataset_id: str, confirmations: list[dict[str, str]] | None) -> None:
        now = datetime.now(UTC).isoformat()
        payload = json.dumps(confirmations or [], sort_keys=True)
        with self._connect() as conn:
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
            conn.execute("COMMIT")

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
            g2b_path = tmp_dir / ds["gstr2b_file"]
            reg_path.write_bytes(ds["register_bytes"])
            g2b_path.write_bytes(ds["gstr2b_bytes"])
            return run(reg_path, g2b_path, confirmations=confirmations)

    def execute_vendor_email(
        self,
        dataset_id: str,
        action_id: str,
        gstin: str,
        item_ids: list[str],
        amount_at_risk: str,
        *,
        _before_second_insert: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Execute send_vendor_email enforcing server-side rules 1-5 atomically."""
        confirmations = self.get_confirmations(dataset_id)
        report = self.run_engine_for_dataset(dataset_id, confirmations=confirmations)
        if report is None:
            return {"status": "rejected_not_proposed", "reason": f"unknown dataset_id {dataset_id!r}"}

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
            return {
                "status": "rejected_not_proposed",
                "reason": "arguments do not exactly match any proposed vendor_email action for this dataset",
            }

        item_by_id = {it.id: it for it in report.items}
        items = [item_by_id[iid] for iid in match["item_ids"]]
        books_rows = {row.ref: row for row in report.register_rows}
        gstr2b_rows = {row.ref: row for row in report.gstr2b_rows}
        subject, body = build_vendor_email_text(match["gstin"], items, books_rows, gstr2b_rows)
        recipient = f"accounts+{match['gstin']}@vendor.example"
        now = datetime.now(UTC).isoformat()

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT result_ref FROM action_executions WHERE action_id = ?", (action_id,)
            ).fetchone()
            if existing is not None:
                conn.execute("ROLLBACK")
                return {
                    "status": "already_executed",
                    "action_id": action_id,
                    "result_ref": existing["result_ref"],
                    "note": "Completed earlier. Do not call again.",
                }

            (exec_count,) = conn.execute(
                "SELECT COUNT(*) FROM action_executions WHERE dataset_id = ?", (dataset_id,)
            ).fetchone()
            if exec_count >= len(proposed):
                conn.execute("ROLLBACK")
                return {
                    "status": "rejected_cap",
                    "action_id": action_id,
                    "reason": f"execution cap reached ({exec_count}/{len(proposed)} actions for dataset)",
                }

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
            result_ref = f"outbox:{cur.lastrowid}"

            if _before_second_insert is not None:
                _before_second_insert()

            conn.execute(
                """
                INSERT INTO action_executions (action_id, dataset_id, kind, status, created_at, result_ref)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (action_id, dataset_id, "vendor_email", "executed", now, result_ref),
            )
            conn.execute("COMMIT")
            return {
                "status": "executed",
                "action_id": action_id,
                "result_ref": result_ref,
                "recipient": recipient,
                "subject": subject,
                "item_ids": match["item_ids"],
                "amount_at_risk": match["amount_at_risk"],
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def execute_journal_entry(
        self,
        dataset_id: str,
        action_id: str,
        item_ids: list[str],
        amount: str,
        *,
        _before_second_insert: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Execute post_journal_entry enforcing server-side rules 1-5 atomically."""
        confirmations = self.get_confirmations(dataset_id)
        report = self.run_engine_for_dataset(dataset_id, confirmations=confirmations)
        if report is None:
            return {"status": "rejected_not_proposed", "reason": f"unknown dataset_id {dataset_id!r}"}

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
            return {
                "status": "rejected_not_proposed",
                "reason": "arguments do not exactly match any proposed reversal_entry action for this dataset",
            }

        item_by_id = {it.id: it for it in report.items}
        it = item_by_id[match["item_ids"][0]]
        books_row = next(row for row in report.register_rows if row.ref == it.books_ref)
        preview = build_reversal_preview(it, books_row)
        narration = build_journal_narration(it)
        now = datetime.now(UTC).isoformat()

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT result_ref FROM action_executions WHERE action_id = ?", (action_id,)
            ).fetchone()
            if existing is not None:
                conn.execute("ROLLBACK")
                return {
                    "status": "already_executed",
                    "action_id": action_id,
                    "result_ref": existing["result_ref"],
                    "note": "Completed earlier. Do not call again.",
                }

            (exec_count,) = conn.execute(
                "SELECT COUNT(*) FROM action_executions WHERE dataset_id = ?", (dataset_id,)
            ).fetchone()
            if exec_count >= len(proposed):
                conn.execute("ROLLBACK")
                return {
                    "status": "rejected_cap",
                    "action_id": action_id,
                    "reason": f"execution cap reached ({exec_count}/{len(proposed)} actions for dataset)",
                }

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
            result_ref = f"ledger:{cur.lastrowid}"

            if _before_second_insert is not None:
                _before_second_insert()

            conn.execute(
                """
                INSERT INTO action_executions (action_id, dataset_id, kind, status, created_at, result_ref)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (action_id, dataset_id, "reversal_entry", "executed", now, result_ref),
            )
            conn.execute("COMMIT")
            return {
                "status": "executed",
                "action_id": action_id,
                "result_ref": result_ref,
                "entry_type": "reversal_entry",
                "item_ids": match["item_ids"],
                "amount": match["amount_at_risk"],
                "narration": narration,
                "debit": preview["debit"],
                "credits": preview["credits"],
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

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
