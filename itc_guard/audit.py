"""Append-only hash-chained SQLite audit log and CLI verifier (`python -m itc_guard.audit verify`)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64
REPO = Path(__file__).resolve().parent.parent


def default_db_path() -> Path:
    return Path(os.environ.get("ITC_DB_PATH", REPO / "outputs" / "itc.db"))


def ensure_audit_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            tool TEXT NOT NULL,
            args_json TEXT NOT NULL,
            outcome TEXT NOT NULL,
            dataset_id TEXT,
            prev_hash TEXT NOT NULL,
            row_hash TEXT NOT NULL
        )
        """
    )


def compute_row_hash(
    prev_hash: str,
    ts: str,
    tool: str,
    args_json: str,
    outcome: str,
    dataset_id: str | None,
) -> str:
    payload = f"{prev_hash}|{ts}|{tool}|{args_json}|{outcome}|{dataset_id or ''}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def append_audit(
    conn: sqlite3.Connection,
    tool: str,
    args: dict[str, Any],
    outcome: str,
    dataset_id: str | None = None,
) -> tuple[int, str]:
    """Append one hash-chained audit row inside the caller's connection/transaction."""
    ensure_audit_table(conn)
    row = conn.execute("SELECT row_hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
    prev_hash = row[0] if row else GENESIS_HASH
    ts = datetime.now(UTC).isoformat()
    args_json = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    row_hash = compute_row_hash(prev_hash, ts, tool, args_json, outcome, dataset_id)
    cur = conn.execute(
        """
        INSERT INTO audit (ts, tool, args_json, outcome, dataset_id, prev_hash, row_hash)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (ts, tool, args_json, outcome, dataset_id, prev_hash, row_hash),
    )
    return int(cur.lastrowid), row_hash


def verify_chain(db_path: str | Path) -> tuple[bool, int, str]:
    """Verify the entire audit hash chain.

    Returns (ok, row_count, message). On failure, reports the first broken row id.
    """
    db_path = Path(db_path)
    if not db_path.exists():
        return False, 0, f"FAIL: database not found at {db_path}"
    with sqlite3.connect(db_path) as conn:
        ensure_audit_table(conn)
        rows = conn.execute(
            "SELECT id, ts, tool, args_json, outcome, dataset_id, prev_hash, row_hash FROM audit ORDER BY id ASC"
        ).fetchall()

    expected_prev = GENESIS_HASH
    for row_id, ts, tool, args_json, outcome, dataset_id, prev_hash, row_hash in rows:
        if prev_hash != expected_prev:
            msg = (
                f"BROKEN at row {row_id}: prev_hash mismatch "
                f"(expected {expected_prev[:12]}..., got {prev_hash[:12]}...)"
            )
            return False, len(rows), msg
        recomputed = compute_row_hash(prev_hash, ts, tool, args_json, outcome, dataset_id)
        if row_hash != recomputed:
            return (
                False,
                len(rows),
                f"BROKEN at row {row_id}: row_hash mismatch (expected {recomputed[:12]}..., got {row_hash[:12]}...)",
            )
        expected_prev = row_hash

    return True, len(rows), f"OK: {len(rows)} audit row(s) verified"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ITC Guard audit log verifier")
    sub = parser.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify", help="verify the hash-chained audit table")
    v.add_argument("--db", type=Path, default=default_db_path(), help="SQLite DB path (default: outputs/itc.db)")
    args = parser.parse_args(argv)

    if args.cmd == "verify":
        ok, _count, msg = verify_chain(args.db)
        print(msg)
        return 0 if ok else 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
