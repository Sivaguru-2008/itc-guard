"""Phase 8: Crash Recovery & State Consistency Tests across all lifecycle stages."""

from __future__ import annotations

import asyncio
import shutil
import socket
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from helpers import CASES
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from itc_guard.audit import verify_chain
from itc_guard.server import create_server


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_port(port: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("server did not start")


def _start_server(inputs_dir: Path, outputs_dir: Path, db_path: Path):
    mcp, store = create_server(inputs_dir=inputs_dir, outputs_dir=outputs_dir, db_path=db_path)
    app = mcp.streamable_http_app(streamable_http_path="/mcp", host="127.0.0.1")
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    _wait_for_port(port)
    return f"http://127.0.0.1:{port}/mcp", store, srv, th


async def _call(url: str, name: str, args: dict[str, Any]):
    async with streamable_http_client(url) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool(name, args)
            return res.structured_content


def _setup_c00(inputs_dir: Path) -> None:
    inputs_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(CASES / "c00_rubric_example" / "purchase_register.csv", inputs_dir / "purchase_register.csv")
    shutil.copy2(CASES / "c00_rubric_example" / "gstr2b.csv", inputs_dir / "gstr2b.csv")


def test_recovery_after_parse_reconcile_confirm_and_partial_execution(tmp_path: Path):
    """Simulate process restarts (new MCPServer + new session) at every stage without manual DB edits."""
    inputs_dir = tmp_path / "inputs"
    outputs_dir = tmp_path / "outputs"
    db_path = outputs_dir / "itc.db"
    _setup_c00(inputs_dir)

    # --- Stage 1: Crash right after load_month (parsing)
    url1, _st1, srv1, th1 = _start_server(inputs_dir, outputs_dir, db_path)
    try:
        ds_id = asyncio.run(
            _call(url1, "load_month", {"register_file": "purchase_register.csv", "gstr2b_file": "gstr2b.csv"})
        )["dataset_id"]
    finally:
        srv1.should_exit = True
        th1.join(timeout=5)

    # Restart server: reload same files -> identical dataset_id, reconcile works
    url2, _st2, srv2, th2 = _start_server(inputs_dir, outputs_dir, db_path)
    try:
        ds_id2 = asyncio.run(
            _call(url2, "load_month", {"register_file": "purchase_register.csv", "gstr2b_file": "gstr2b.csv"})
        )["dataset_id"]
        assert ds_id2 == ds_id
        rec1 = asyncio.run(_call(url2, "reconcile", {"dataset_id": ds_id}))
        assert len(rec1["needs_user"]) == 1

        # --- Stage 2: Crash right after saving confirmations (before any action)
        rec_conf = asyncio.run(
            _call(
                url2,
                "reconcile",
                {"dataset_id": ds_id, "confirmations": [{"item_id": "PR-6", "choice": "gstr2b.csv:4"}]},
            )
        )
        assert rec_conf["needs_user"] == []
    finally:
        srv2.should_exit = True
        th2.join(timeout=5)

    # Restart server: new session calls reconcile(dataset_id) -> saved_confirmations restored!
    url3, _st3, srv3, th3 = _start_server(inputs_dir, outputs_dir, db_path)
    try:
        rec_resumed = asyncio.run(_call(url3, "reconcile", {"dataset_id": ds_id}))
        assert rec_resumed["saved_confirmations"] == [{"item_id": "PR-6", "choice": "gstr2b.csv:4"}]
        assert rec_resumed["needs_user"] == []
        actions = rec_resumed["proposed_actions"]
        assert len(actions) == 3

        # Execute ONLY action 0, then crash before action 1 and action 2
        a0 = actions[0]
        r0 = asyncio.run(
            _call(
                url3,
                "send_vendor_email",
                {
                    "dataset_id": ds_id,
                    "action_id": a0["action_id"],
                    "gstin": a0["gstin"],
                    "item_ids": a0["item_ids"],
                    "amount_at_risk": a0["amount_at_risk"],
                },
            )
        )
        assert r0["status"] == "executed"
    finally:
        srv3.should_exit = True
        th3.join(timeout=5)

    # Stage 3: Restart after partial execution -> action 0 is already_executed, execute remaining 2
    url4, st4, srv4, th4 = _start_server(inputs_dir, outputs_dir, db_path)
    try:
        rec_after = asyncio.run(_call(url4, "reconcile", {"dataset_id": ds_id}))
        assert rec_after["already_executed_action_ids"] == [a0["action_id"]]
        by_id = {a["action_id"]: a for a in rec_after["proposed_actions"]}
        assert by_id[a0["action_id"]]["execution_status"] == "already_executed"

        # Calling a0 again returns already_executed and creates NO duplicate
        r0_dup = asyncio.run(
            _call(
                url4,
                "send_vendor_email",
                {
                    "dataset_id": ds_id,
                    "action_id": a0["action_id"],
                    "gstin": a0["gstin"],
                    "item_ids": a0["item_ids"],
                    "amount_at_risk": a0["amount_at_risk"],
                },
            )
        )
        assert r0_dup["status"] == "already_executed"

        # Execute remaining pending actions
        for act in rec_after["proposed_actions"]:
            if act["execution_status"] == "already_executed":
                continue
            if act["kind"] == "vendor_email":
                res = asyncio.run(
                    _call(
                        url4,
                        "send_vendor_email",
                        {
                            "dataset_id": ds_id,
                            "action_id": act["action_id"],
                            "gstin": act["gstin"],
                            "item_ids": act["item_ids"],
                            "amount_at_risk": act["amount_at_risk"],
                        },
                    )
                )
            else:
                res = asyncio.run(
                    _call(
                        url4,
                        "post_journal_entry",
                        {
                            "dataset_id": ds_id,
                            "action_id": act["action_id"],
                            "item_ids": act["item_ids"],
                            "amount": act["amount_at_risk"],
                        },
                    )
                )
            assert res["status"] == "executed"

        exp = asyncio.run(_call(url4, "export_report", {"dataset_id": ds_id}))
        assert exp["status"] == "exported"
        assert exp["totals"]["itc_supported_by_2b"]["amount"] == "6640.00"
    finally:
        srv4.should_exit = True
        th4.join(timeout=5)

    # --- Stage 4: Crash after export_report / full completion -> full replay creates 0 duplicates
    url5, st5, srv5, th5 = _start_server(inputs_dir, outputs_dir, db_path)
    try:
        rec_done = asyncio.run(_call(url5, "reconcile", {"dataset_id": ds_id}))
        assert len(rec_done["already_executed_action_ids"]) == 3
        assert all(a["execution_status"] == "already_executed" for a in rec_done["proposed_actions"])
        assert st5.count_rows("outbox", ds_id) == 2
        assert st5.count_rows("ledger", ds_id) == 1
        assert st5.count_rows("action_executions", ds_id) == 3
        ok, cnt, _ = verify_chain(db_path)
        assert ok and cnt >= 10
    finally:
        srv5.should_exit = True
        th5.join(timeout=5)


def test_crash_during_execution_rolls_back_and_allows_clean_retry(tmp_path: Path):
    inputs_dir = tmp_path / "inputs"
    outputs_dir = tmp_path / "outputs"
    db_path = outputs_dir / "itc.db"
    _setup_c00(inputs_dir)

    url, store, srv, th = _start_server(inputs_dir, outputs_dir, db_path)
    try:
        ds_id = asyncio.run(
            _call(url, "load_month", {"register_file": "purchase_register.csv", "gstr2b_file": "gstr2b.csv"})
        )["dataset_id"]
        rec = asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id}))
        email_act = next(a for a in rec["proposed_actions"] if a["kind"] == "vendor_email")

        # Simulated mid-transaction crash
        with pytest.raises(RuntimeError):
            store.execute_vendor_email(
                ds_id,
                email_act["action_id"],
                email_act["gstin"],
                email_act["item_ids"],
                email_act["amount_at_risk"],
                _before_second_insert=lambda: (_ for _ in ()).throw(RuntimeError("crash")),
            )
        assert store.count_rows("outbox", ds_id) == 0
        assert store.count_rows("action_executions", ds_id) == 0

        # Retry after crash succeeds cleanly once
        res = asyncio.run(
            _call(
                url,
                "send_vendor_email",
                {
                    "dataset_id": ds_id,
                    "action_id": email_act["action_id"],
                    "gstin": email_act["gstin"],
                    "item_ids": email_act["item_ids"],
                    "amount_at_risk": email_act["amount_at_risk"],
                },
            )
        )
        assert res["status"] == "executed"
        assert store.count_rows("outbox", ds_id) == 1
        assert store.count_rows("action_executions", ds_id) == 1
    finally:
        srv.should_exit = True
        th.join(timeout=5)


def test_p1_7_confirmations_recovery_and_explicit_reset_semantics(tmp_path: Path):
    """P1-7: None and [] preserve saved confirmations; only explicit validated reset clears them."""
    inputs_dir = tmp_path / "inputs"
    outputs_dir = tmp_path / "outputs"
    db_path = outputs_dir / "itc.db"
    _setup_c00(inputs_dir)

    url, store, srv, th = _start_server(inputs_dir, outputs_dir, db_path)
    try:
        ds_id = asyncio.run(
            _call(url, "load_month", {"register_file": "purchase_register.csv", "gstr2b_file": "gstr2b.csv"})
        )["dataset_id"]

        # Save initial confirmation
        saved = [{"item_id": "PR-6", "choice": "gstr2b.csv:4"}]
        rec_save = asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id, "confirmations": saved}))
        assert rec_save["saved_confirmations"] == saved
        assert store.get_confirmations(ds_id) == saved

        # A. confirmations omitted / None during recovery reuses saved decisions
        rec_none = asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id}))
        assert rec_none["saved_confirmations"] == saved
        assert rec_none["needs_user"] == []

        # C. confirmations=[] preserves saved decisions across reconcile/list_actions/list_items/export_report
        rec_empty = asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id, "confirmations": []}))
        assert rec_empty["saved_confirmations"] == saved
        assert rec_empty["needs_user"] == []
        assert store.get_confirmations(ds_id) == saved

        acts_empty = asyncio.run(_call(url, "list_actions", {"dataset_id": ds_id, "confirmations": []}))
        assert acts_empty["status"] == "ok"
        assert all(a["action_id"] for a in acts_empty["proposed_actions"])

        items_empty = asyncio.run(
            _call(url, "list_items", {"dataset_id": ds_id, "category": "PROBABLE_MATCH", "confirmations": []})
        )
        assert items_empty["items"][0]["action"] is None  # remains confirmed

        exp_empty = asyncio.run(_call(url, "export_report", {"dataset_id": ds_id, "confirmations": []}))
        assert exp_empty["status"] == "exported"
        assert (
            exp_empty["totals"]["itc_supported_by_2b"]["amount"] == rec_none["totals"]["itc_supported_by_2b"]["amount"]
        )
        assert Path(exp_empty["paths"]["md"]).exists()

        # Invalid confirmation preserves previously saved confirmations
        rec_invalid = asyncio.run(
            _call(
                url,
                "reconcile",
                {"dataset_id": ds_id, "confirmations": [{"item_id": "PR-6", "choice": "nonexistent:99"}]},
            )
        )
        assert rec_invalid["status"] == "error"
        assert rec_invalid["error"]["code"] == "invalid_confirmation"
        assert store.get_confirmations(ds_id) == saved

        # Non-empty replacement updates saved decisions cleanly
        replaced = [{"item_id": "PR-6", "choice": "none"}]
        rec_rep = asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id, "confirmations": replaced}))
        assert rec_rep["saved_confirmations"] == replaced
        assert rec_rep["category_counts"]["MISSING_IN_2B"] >= 2
        assert store.get_confirmations(ds_id) == replaced

        # Reset rejected when combined with non-empty confirmations or unconfirmed store flag
        rec_bad_reset = asyncio.run(
            _call(
                url,
                "reconcile",
                {"dataset_id": ds_id, "confirmations": saved, "reset_confirmations": True},
            )
        )
        assert rec_bad_reset["status"] == "error"
        assert rec_bad_reset["error"]["code"] == "invalid_confirmation"
        assert store.get_confirmations(ds_id) == replaced

        with pytest.raises(ValueError, match="confirm_reset=True"):
            store.clear_confirmations(ds_id, confirm_reset=False)

        # Explicit validated reset succeeds before gated actions execute
        rec_reset = asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id, "reset_confirmations": True}))
        assert rec_reset["status"] == "ok"
        assert rec_reset["saved_confirmations"] == []
        assert len(rec_reset["needs_user"]) == 1
        assert store.get_confirmations(ds_id) == []

        # Re-save confirmation before restart
        asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id, "confirmations": saved}))
    finally:
        srv.should_exit = True
        th.join(timeout=5)

    # D. New-session recovery after restart: saved confirmations persist and cannot reset after execution
    url2, store2, srv2, th2 = _start_server(inputs_dir, outputs_dir, db_path)
    try:
        assert store2.get_confirmations(ds_id) == saved
        rec_restarted_none = asyncio.run(_call(url2, "reconcile", {"dataset_id": ds_id}))
        assert rec_restarted_none["saved_confirmations"] == saved
        rec_restarted_empty = asyncio.run(_call(url2, "reconcile", {"dataset_id": ds_id, "confirmations": []}))
        assert rec_restarted_empty["saved_confirmations"] == saved

        # Execute one action in new session, retry same-session and ensure no duplicate execution
        email_act = next(a for a in rec_restarted_empty["proposed_actions"] if a["kind"] == "vendor_email")
        email_args = {
            "dataset_id": ds_id,
            "action_id": email_act["action_id"],
            "gstin": email_act["gstin"],
            "item_ids": email_act["item_ids"],
            "amount_at_risk": email_act["amount_at_risk"],
        }
        first_exec = asyncio.run(_call(url2, "send_vendor_email", email_args))
        assert first_exec["status"] == "executed"
        repeat_exec = asyncio.run(_call(url2, "send_vendor_email", email_args))
        assert repeat_exec["status"] == "already_executed"
        assert store2.count_rows("outbox", ds_id) == 1
        assert store2.count_rows("action_executions", ds_id) == 1

        # Explicit reset after gated write has executed must be rejected
        rec_reset_after = asyncio.run(_call(url2, "reconcile", {"dataset_id": ds_id, "reset_confirmations": True}))
        assert rec_reset_after["status"] == "error"
        assert rec_reset_after["error"]["code"] == "reset_rejected"
        assert store2.get_confirmations(ds_id) == saved

        ok_audit, _, msg_audit = verify_chain(db_path)
        assert ok_audit, msg_audit
    finally:
        srv2.should_exit = True
        th2.join(timeout=5)
