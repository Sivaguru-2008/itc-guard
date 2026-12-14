"""Phase 3: Audit Chain + External Checkpoint Integrity & Crash Tests (P1-6)."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import pytest
from helpers import CASES

from itc_guard.audit import (
    GENESIS_HASH,
    compute_row_hash,
    default_checkpoint_path,
    verify_chain,
)
from itc_guard.store import ITCStore, compute_proposed_actions, dataset_id_for_bytes


def _seeded_store(tmp_path: Path) -> tuple[ITCStore, Path, Path, str]:
    db_path = tmp_path / "audit_test.db"
    store = ITCStore(db_path)
    reg_b = (CASES / "c00_rubric_example" / "purchase_register.csv").read_bytes()
    g2b_b = (CASES / "c00_rubric_example" / "gstr2b.csv").read_bytes()
    ds_id = dataset_id_for_bytes(reg_b, g2b_b)
    store.save_dataset(
        ds_id,
        "purchase_register.csv",
        "gstr2b.csv",
        reg_b,
        g2b_b,
        audit_args={"register_file": "purchase_register.csv", "gstr2b_file": "gstr2b.csv"},
        audit_outcome="ok",
    )
    store.log_audit("reconcile", {"dataset_id": ds_id}, "ok", ds_id)
    rep = store.run_engine_for_dataset(ds_id)
    email_act = next(a for a in compute_proposed_actions(ds_id, rep) if a["kind"] == "vendor_email")
    res = store.execute_vendor_email(
        ds_id,
        email_act["action_id"],
        email_act["gstin"],
        email_act["item_ids"],
        email_act["amount_at_risk"],
    )
    assert res["status"] == "executed"
    return store, db_path, default_checkpoint_path(db_path), ds_id


def test_audit_happy_path_with_external_checkpoint(tmp_path: Path):
    _store, db_path, cp_path, _ds = _seeded_store(tmp_path)
    assert cp_path.exists()
    ok, cnt, msg = verify_chain(db_path)
    assert ok and cnt == 3 and "checkpoint seq=3" in msg


def test_audit_last_row_deletion_detected(tmp_path: Path):
    store, db_path, cp_path, ds_id = _seeded_store(tmp_path)
    # Deleting tail action audit row fails cross-check against action_executions
    db_action = tmp_path / "tail_action.db"
    shutil.copy2(db_path, db_action)
    shutil.copy2(cp_path, default_checkpoint_path(db_action))
    with sqlite3.connect(db_action) as conn:
        conn.execute("DELETE FROM audit WHERE id = 3")
    ok, cnt, msg = verify_chain(db_action)
    assert not ok and cnt == 2
    assert "executed action(s) in action_executions" in msg

    # Deleting a non-action tail audit row specifically triggers external checkpoint mismatch
    store.log_audit("reconcile", {"dataset_id": ds_id}, "ok", ds_id)
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM audit WHERE id = 4")
    ok2, cnt2, msg2 = verify_chain(db_path)
    assert not ok2 and cnt2 == 3
    assert "checkpoint mismatch" in msg2
    assert cp_path.exists()


def test_audit_full_table_deletion_detected(tmp_path: Path):
    _store, db_path, _cp_path, _ds = _seeded_store(tmp_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM audit")
    ok, cnt, msg = verify_chain(db_path)
    assert not ok and cnt == 0
    assert "BROKEN" in msg


def test_audit_middle_and_tail_row_modification_detected(tmp_path: Path):
    _store, db_path, _cp_path, _ds = _seeded_store(tmp_path)

    # Middle-row modification
    db_mid = tmp_path / "mid.db"
    shutil.copy2(db_path, db_mid)
    shutil.copy2(default_checkpoint_path(db_path), default_checkpoint_path(db_mid))
    with sqlite3.connect(db_mid) as conn:
        conn.execute("UPDATE audit SET outcome = 'tampered' WHERE id = 2")
    ok_mid, _, msg_mid = verify_chain(db_mid)
    assert not ok_mid and "BROKEN at row 2" in msg_mid

    # Tail-row modification
    db_tail = tmp_path / "tail.db"
    shutil.copy2(db_path, db_tail)
    shutil.copy2(default_checkpoint_path(db_path), default_checkpoint_path(db_tail))
    with sqlite3.connect(db_tail) as conn:
        conn.execute("UPDATE audit SET outcome = 'tampered' WHERE id = 3")
    ok_tail, _, msg_tail = verify_chain(db_tail)
    assert not ok_tail and "BROKEN at row 3" in msg_tail


def test_audit_sequence_gap_even_with_recomputed_hashes_detected(tmp_path: Path):
    _store, db_path, cp_path, _ds = _seeded_store(tmp_path)
    # Delete row 1 AND rewrite row 2 & row 3 hashes to forge a clean chain starting at id=2
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM audit WHERE id = 1")
        rows = conn.execute("SELECT id, ts, tool, args_json, outcome, dataset_id FROM audit ORDER BY id ASC").fetchall()
        prev = GENESIS_HASH
        for rid, ts, tool, args_json, outcome, ds_id in rows:
            rh = compute_row_hash(prev, ts, tool, args_json, outcome, ds_id)
            conn.execute("UPDATE audit SET prev_hash = ?, row_hash = ? WHERE id = ?", (prev, rh, rid))
            prev = rh
    assert cp_path.exists()
    ok, _, msg = verify_chain(db_path)
    assert not ok and "sequence gap" in msg


def test_checkpoint_deletion_and_mismatch_detected(tmp_path: Path):
    _store, db_path, cp_path, _ds = _seeded_store(tmp_path)

    # Checkpoint tampering -> digest mismatch
    cp_bad = tmp_path / "cp_bad.json"
    data = json.loads(cp_path.read_text(encoding="utf-8"))
    data["last_seq"] = 99
    cp_bad.write_text(json.dumps(data), encoding="utf-8")
    ok_tamper, _, msg_tamper = verify_chain(db_path, cp_bad)
    assert not ok_tamper and "digest mismatch" in msg_tamper

    # Checkpoint rollback (valid older checkpoint against newer DB) -> mismatch
    cp_old = tmp_path / "cp_old.json"
    with sqlite3.connect(db_path) as conn:
        r2 = conn.execute("SELECT id, ts, dataset_id, row_hash FROM audit WHERE id = 2").fetchone()
    from itc_guard.audit import write_checkpoint_atomic

    write_checkpoint_atomic(cp_old, last_seq=r2[0], last_hash=r2[3], dataset_id=r2[2], ts=r2[1])
    ok_old, _, msg_old = verify_chain(db_path, cp_old)
    assert not ok_old and "checkpoint mismatch" in msg_old

    # Checkpoint deletion -> detected
    cp_path.unlink()
    ok_del, _, msg_del = verify_chain(db_path)
    assert not ok_del and "checkpoint missing" in msg_del


def test_crash_during_checkpoint_update_and_db_rollback_consistency(tmp_path: Path):
    store, db_path, cp_path, ds_id = _seeded_store(tmp_path)
    rep = store.run_engine_for_dataset(ds_id)
    rev_act = next(a for a in compute_proposed_actions(ds_id, rep) if a["kind"] == "reversal_entry")

    # 1. Crash mid-transaction BEFORE commit -> SQLite rolls back cleanly; checkpoint still matches seq=3
    with pytest.raises(RuntimeError, match="boom"):
        store.execute_journal_entry(
            ds_id,
            rev_act["action_id"],
            rev_act["item_ids"],
            rev_act["amount_at_risk"],
            _before_second_insert=lambda: (_ for _ in ()).throw(RuntimeError("boom")),
        )
    assert store.count_rows("ledger", ds_id) == 0
    assert store.count_rows("audit") == 3
    ok1, cnt1, _ = verify_chain(db_path)
    assert ok1 and cnt1 == 3

    # 2. Crash AFTER SQLite commit and BEFORE external checkpoint update -> mismatch detected!
    with pytest.raises(RuntimeError, match="cp crash"):
        store.execute_journal_entry(
            ds_id,
            rev_act["action_id"],
            rev_act["item_ids"],
            rev_act["amount_at_risk"],
            _before_checkpoint_write=lambda: (_ for _ in ()).throw(RuntimeError("cp crash")),
        )
    assert store.count_rows("ledger", ds_id) == 1
    assert store.count_rows("audit") == 4
    cp_data = json.loads(cp_path.read_text(encoding="utf-8"))
    assert cp_data["last_seq"] == 3
    ok2, cnt2, msg2 = verify_chain(db_path)
    assert not ok2 and cnt2 == 4 and "checkpoint mismatch" in msg2


def test_concurrent_verify_chain_waits_for_checkpoint_update(tmp_path: Path):
    import threading

    store, db_path, _cp_path, ds_id = _seeded_store(tmp_path)
    entered = threading.Event()
    release = threading.Event()

    def pause_before_cp():
        entered.set()
        assert release.wait(timeout=5)

    t_log = threading.Thread(
        target=lambda: store.log_audit(
            "rank_suppliers", {"dataset_id": ds_id}, "ok", ds_id, _before_checkpoint_write=pause_before_cp
        )
    )
    t_log.start()
    assert entered.wait(timeout=5)

    result: list[tuple[bool, int, str]] = []
    t_ver = threading.Thread(target=lambda: result.append(verify_chain(db_path)))
    t_ver.start()
    # Give t_ver a brief moment to block on get_db_lock(db_path), then release log_audit to write checkpoint.
    t_ver.join(timeout=0.05)
    assert t_ver.is_alive()
    release.set()
    t_log.join(timeout=5)
    t_ver.join(timeout=5)
    assert len(result) == 1
    ok, cnt, msg = result[0]
    assert ok and cnt == 4, msg


def test_write_checkpoint_atomic_retries_transient_permission_error(tmp_path: Path, monkeypatch):
    from itc_guard import audit as audit_mod

    cp = tmp_path / "itc.db.audit_checkpoint.json"
    real_replace = audit_mod.os.replace
    calls = 0

    def flaky_replace(src, dst):
        nonlocal calls
        calls += 1
        if calls <= 2:
            raise PermissionError(5, "Access is denied")
        return real_replace(src, dst)

    monkeypatch.setattr(audit_mod.os, "replace", flaky_replace)
    monkeypatch.setattr(audit_mod.time, "sleep", lambda _s: None)
    audit_mod.write_checkpoint_atomic(cp, last_seq=1, last_hash="a" * 64, dataset_id=None, ts="2026-12-14T00:00:00Z")
    assert calls == 3
    assert json.loads(cp.read_text(encoding="utf-8"))["last_seq"] == 1
