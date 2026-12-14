"""Append-only hash-chained SQLite audit log + external crash-safe checkpoint verifier.

Implements:
- SHA-256 hash chain over `(prev_hash, ts, tool, args_json, outcome, dataset_id)`.
- Monotonic contiguous sequence-number verification (`id == 1..N`).
- External atomic checkpoint (`<db_path>.audit_checkpoint.json`) detecting tail-row deletion,
  full audit-table deletion, DB rollback, and checkpoint tampering/loss.
- Cross-table consistency check against `action_executions(status='executed')`.

Residual limitation: without an external HSM/remote WORM sink, a local attacker with write access
to both the SQLite file and the sidecar checkpoint file could truncate both consistently; any
mismatch between the two or any missing/corrupted checkpoint is detected and reported.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64
CHECKPOINT_SCHEMA_VERSION = 1
REPO = Path(__file__).resolve().parent.parent

_LOCK_GUARD = threading.Lock()
_DB_LOCKS: dict[str, threading.RLock] = {}


def get_db_lock(db_path: str | Path) -> threading.RLock:
    """Return a process-wide reentrant lock keyed by canonical database path."""
    key = os.path.realpath(str(db_path))
    with _LOCK_GUARD:
        lock = _DB_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _DB_LOCKS[key] = lock
        return lock


def default_db_path() -> Path:
    return Path(os.environ.get("ITC_DB_PATH", REPO / "outputs" / "itc.db"))


def default_checkpoint_path(db_path: str | Path) -> Path:
    p = Path(db_path)
    return p.with_name(f"{p.name}.audit_checkpoint.json")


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


def compute_checkpoint_digest(
    schema_version: int,
    last_seq: int,
    last_hash: str,
    dataset_id: str | None,
    ts: str,
) -> str:
    payload = f"{schema_version}|{last_seq}|{last_hash}|{dataset_id or ''}|{ts}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def write_checkpoint_atomic(
    checkpoint_path: str | Path,
    *,
    last_seq: int,
    last_hash: str,
    dataset_id: str | None,
    ts: str,
) -> None:
    """Persist the external audit checkpoint atomically via temp file + fsync + os.replace."""
    cp = Path(checkpoint_path)
    cp.parent.mkdir(parents=True, exist_ok=True)
    digest = compute_checkpoint_digest(CHECKPOINT_SCHEMA_VERSION, last_seq, last_hash, dataset_id, ts)
    body = {
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "last_seq": last_seq,
        "last_hash": last_hash,
        "dataset_id": dataset_id,
        "ts": ts,
        "checkpoint_digest": digest,
    }
    tmp = cp.with_name(f".{cp.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(body, sort_keys=True, indent=2) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    # Windows raises PermissionError (WinError 5/32) when another reader (e.g. the Streamlit viewer or AV)
    # holds cp open during the replace; retry briefly before failing.
    for attempt in range(15):
        try:
            os.replace(tmp, cp)
            return
        except PermissionError:
            if attempt == 14:
                with contextlib.suppress(OSError):
                    tmp.unlink()
                raise
            time.sleep(0.02 * (attempt + 1))


def append_audit_with_meta(
    conn: sqlite3.Connection,
    tool: str,
    args: dict[str, Any],
    outcome: str,
    dataset_id: str | None = None,
) -> tuple[int, str, str]:
    """Append one hash-chained audit row inside the caller's transaction, returning (id, row_hash, ts)."""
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
    return int(cur.lastrowid), row_hash, ts


def append_audit(
    conn: sqlite3.Connection,
    tool: str,
    args: dict[str, Any],
    outcome: str,
    dataset_id: str | None = None,
) -> tuple[int, str]:
    """Append one hash-chained audit row inside the caller's connection/transaction."""
    row_id, row_hash, _ts = append_audit_with_meta(conn, tool, args, outcome, dataset_id)
    return row_id, row_hash


def verify_chain(
    db_path: str | Path,
    checkpoint_path: str | Path | None = None,
) -> tuple[bool, int, str]:
    """Verify the entire audit hash chain, sequence contiguity, cross-table executions, and external checkpoint.

    Returns (ok, row_count, message). On failure, reports the first broken check.
    """
    db_path = Path(db_path)
    cp_path = Path(checkpoint_path) if checkpoint_path is not None else default_checkpoint_path(db_path)

    with get_db_lock(db_path):
        return _verify_chain_locked(db_path, cp_path)


def _verify_chain_locked(db_path: Path, cp_path: Path) -> tuple[bool, int, str]:
    if not db_path.exists():
        if cp_path.exists():
            return False, 0, f"FAIL: database missing at {db_path} while external checkpoint exists"
        return False, 0, f"FAIL: database not found at {db_path}"

    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "audit" not in tables:
            if cp_path.exists():
                return False, 0, "BROKEN: audit table missing while external checkpoint exists"
            return True, 0, "OK: 0 audit row(s) verified"
        rows = conn.execute(
            "SELECT id, ts, tool, args_json, outcome, dataset_id, prev_hash, row_hash FROM audit ORDER BY id ASC"
        ).fetchall()

        exec_count = 0
        if "action_executions" in tables:
            (exec_count,) = conn.execute("SELECT COUNT(*) FROM action_executions WHERE status = 'executed'").fetchone()

    expected_prev = GENESIS_HASH
    expected_seq = 1
    audited_exec_count = 0
    for row_id, ts, tool, args_json, outcome, dataset_id, prev_hash, row_hash in rows:
        if row_id != expected_seq:
            return (
                False,
                len(rows),
                f"BROKEN at row {row_id}: sequence gap (expected id {expected_seq}, got {row_id})",
            )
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
        if tool in ("send_vendor_email", "post_journal_entry") and outcome == "executed":
            audited_exec_count += 1
        expected_prev = row_hash
        expected_seq += 1

    if exec_count > audited_exec_count:
        return (
            False,
            len(rows),
            (
                f"BROKEN: {exec_count} executed action(s) in action_executions "
                f"vs {audited_exec_count} audited execution(s)"
            ),
        )

    if len(rows) == 0:
        if cp_path.exists():
            return False, 0, f"BROKEN: audit table is empty while checkpoint exists at {cp_path.name}"
        return True, 0, "OK: 0 audit row(s) verified"

    if not cp_path.exists():
        return False, len(rows), f"BROKEN: external audit checkpoint missing at {cp_path.name}"

    try:
        cp = json.loads(cp_path.read_text(encoding="utf-8"))
        cp_schema = int(cp["schema_version"])
        cp_seq = int(cp["last_seq"])
        cp_hash = str(cp["last_hash"])
        cp_ds = cp.get("dataset_id")
        cp_ts = str(cp["ts"])
        cp_digest = str(cp["checkpoint_digest"])
    except Exception as exc:
        return False, len(rows), f"BROKEN: unreadable or malformed audit checkpoint ({type(exc).__name__})"

    if cp_schema != CHECKPOINT_SCHEMA_VERSION:
        return False, len(rows), f"BROKEN: unsupported checkpoint schema_version {cp_schema}"

    expected_digest = compute_checkpoint_digest(cp_schema, cp_seq, cp_hash, cp_ds, cp_ts)
    if cp_digest != expected_digest:
        return False, len(rows), "BROKEN: audit checkpoint digest mismatch (checkpoint tampered or corrupted)"

    last_id, last_ts, _t, _a, _o, last_ds, _p, last_hash = rows[-1]
    if cp_seq != last_id or cp_hash != last_hash or cp_ts != last_ts or cp_ds != last_ds:
        return (
            False,
            len(rows),
            f"BROKEN: checkpoint mismatch (checkpoint seq={cp_seq} hash={cp_hash[:12]}..., "
            f"audit tail seq={last_id} hash={last_hash[:12]}...)",
        )

    return True, len(rows), f"OK: {len(rows)} audit row(s) verified (checkpoint seq={cp_seq})"


def _format_broken_message(raw_msg: str) -> str:
    """Convert verify_chain's diagnostic string into a templated sentence stating where it broke."""
    m = re.match(r"^BROKEN at row (\d+): row_hash mismatch", raw_msg)
    if m:
        return f"Audit log BROKEN at entry {m.group(1)}: hash does not match."
    m = re.match(r"^BROKEN at row (\d+): prev_hash mismatch", raw_msg)
    if m:
        return f"Audit log BROKEN at entry {m.group(1)}: previous hash does not match."
    m = re.match(r"^BROKEN at row (\d+): sequence gap \(expected id (\d+), got (\d+)\)", raw_msg)
    if m:
        return f"Audit log BROKEN at entry {m.group(1)}: sequence gap (expected {m.group(2)}, got {m.group(3)})."
    if raw_msg.startswith("BROKEN: external audit checkpoint missing"):
        return "Audit log BROKEN at checkpoint: external checkpoint missing."
    if raw_msg.startswith("BROKEN: audit checkpoint digest mismatch"):
        return "Audit log BROKEN at checkpoint: checkpoint digest does not match."
    m = re.match(r"^BROKEN: checkpoint mismatch \((.+)\)$", raw_msg)
    if m:
        return f"Audit log BROKEN at checkpoint: {m.group(1)}."
    if raw_msg.startswith("BROKEN: unreadable or malformed audit checkpoint"):
        return "Audit log BROKEN at checkpoint: checkpoint is unreadable or malformed."
    if raw_msg.startswith("BROKEN: unsupported checkpoint schema_version"):
        return f"Audit log BROKEN at checkpoint: {raw_msg.removeprefix('BROKEN: ')}."
    m = re.match(r"^BROKEN: (\d+) executed action\(s\) in action_executions vs (\d+) audited execution\(s\)", raw_msg)
    if m:
        return f"Audit log BROKEN at action_executions: {m.group(1)} executed vs {m.group(2)} audited."
    if raw_msg.startswith("BROKEN: audit table is empty while checkpoint exists"):
        return "Audit log BROKEN at entry 1: audit table is empty while checkpoint exists."
    if raw_msg.startswith("BROKEN: audit table missing while external checkpoint exists"):
        return "Audit log BROKEN at audit table: table missing while checkpoint exists."
    if raw_msg.startswith("FAIL: database missing") or raw_msg.startswith("FAIL: database not found"):
        return "Audit log BROKEN: database file not found."
    return f"Audit log BROKEN: {raw_msg}"


def verify_audit_status(
    db_path: str | Path,
    checkpoint_path: str | Path | None = None,
    *,
    dataset_id: str | None = None,
) -> dict[str, Any]:
    """Read-only wrapper around verify_chain + checkpoint check. Writes nothing."""
    db_p = Path(db_path)
    cp_p = Path(checkpoint_path) if checkpoint_path is not None else default_checkpoint_path(db_p)
    ok, row_count, raw_msg = verify_chain(db_p, cp_p)

    first_seq: int | None = None
    last_seq: int | None = None
    head_hash: str | None = None
    executed_actions = 0

    if db_p.exists():
        uri = f"{db_p.resolve().as_uri()}?mode=ro"
        try:
            with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "audit" in tables:
                    bounds = conn.execute("SELECT MIN(id), MAX(id) FROM audit").fetchone()
                    if bounds and bounds[0] is not None:
                        first_seq = int(bounds[0])
                        last_seq = int(bounds[1])
                        tail = conn.execute("SELECT row_hash FROM audit WHERE id = ?", (last_seq,)).fetchone()
                        if tail and tail[0]:
                            head_hash = str(tail[0])[:12]
                if "action_executions" in tables:
                    if dataset_id:
                        (executed_actions,) = conn.execute(
                            "SELECT COUNT(*) FROM action_executions WHERE status = 'executed' AND dataset_id = ?",
                            (dataset_id,),
                        ).fetchone()
                    else:
                        (executed_actions,) = conn.execute(
                            "SELECT COUNT(*) FROM action_executions WHERE status = 'executed'"
                        ).fetchone()
                    executed_actions = int(executed_actions)
        except sqlite3.Error:
            pass

    if ok:
        entries_phrase = f"{row_count} {'entry' if row_count == 1 else 'entries'}"
        if executed_actions == 0:
            actions_phrase = "0 actions executed"
        elif executed_actions == 1:
            actions_phrase = "1 action executed once"
        else:
            actions_phrase = f"{executed_actions} actions each executed once"
        message = f"Audit log intact: {entries_phrase}, hash chain unbroken, {actions_phrase}."
        status = "intact"
    else:
        message = _format_broken_message(raw_msg)
        status = "broken"

    return {
        "status": status,
        "entries_checked": row_count,
        "first_seq": first_seq,
        "last_seq": last_seq,
        "head_hash": head_hash,
        "executed_actions": executed_actions,
        "message": message,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ITC Guard audit log verifier")
    sub = parser.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify", help="verify the hash-chained audit table and external checkpoint")
    v.add_argument("--db", type=Path, default=default_db_path(), help="SQLite DB path (default: outputs/itc.db)")
    v.add_argument("--checkpoint", type=Path, default=None, help="Optional external checkpoint JSON path")
    args = parser.parse_args(argv)

    if args.cmd == "verify":
        ok, _count, msg = verify_chain(args.db, args.checkpoint)
        print(msg)
        return 0 if ok else 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
