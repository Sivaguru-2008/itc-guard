"""Phase 6: MCP Server Integration Tests (isolated ephemeral server, no LLM)."""

from __future__ import annotations

import asyncio
import shutil
import socket
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from helpers import CASES
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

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
    raise RuntimeError(f"server on 127.0.0.1:{port} did not start")


@pytest.fixture
def isolated_mcp(tmp_path: Path):
    inputs_dir = tmp_path / "inputs"
    outputs_dir = tmp_path / "outputs"
    db_path = outputs_dir / "itc.db"
    mcp, store = create_server(inputs_dir=inputs_dir, outputs_dir=outputs_dir, db_path=db_path)
    app = mcp.streamable_http_app(streamable_http_path="/mcp", host="127.0.0.1")
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    _wait_for_port(port)
    yield {
        "url": f"http://127.0.0.1:{port}/mcp",
        "inputs": inputs_dir,
        "outputs": outputs_dir,
        "db": db_path,
        "store": store,
    }
    server.should_exit = True
    thread.join(timeout=5)


async def _call(url: str, name: str, args: dict[str, Any]):
    async with streamable_http_client(url) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool(name, args)
            return res.structured_content, bool(res.is_error), res


def _copy_case(name: str, dest: Path) -> None:
    src = CASES / name
    shutil.copy2(src / "purchase_register.csv", dest / "purchase_register.csv")
    shutil.copy2(src / "gstr2b.csv", dest / "gstr2b.csv")


def test_tool_error_handling_unknown_dataset_bad_page_bad_category(isolated_mcp):
    url = isolated_mcp["url"]
    r1, err1, _ = asyncio.run(_call(url, "reconcile", {"dataset_id": "nonexistent1234"}))
    assert not err1 and r1["status"] == "error" and r1["error"]["code"] == "unknown_dataset"

    _copy_case("c00_rubric_example", isolated_mcp["inputs"])
    ds_id = asyncio.run(
        _call(url, "load_month", {"register_file": "purchase_register.csv", "gstr2b_file": "gstr2b.csv"})
    )[0]["dataset_id"]

    r2, err2, _ = asyncio.run(_call(url, "list_items", {"dataset_id": ds_id, "category": "NON_MATCHED", "page": 0}))
    assert not err2 and r2["status"] == "error" and r2["error"]["code"] == "invalid_page"

    r3, err3, _ = asyncio.run(_call(url, "list_items", {"dataset_id": ds_id, "category": "BOGUS", "page": 1}))
    assert not err3 and r3["status"] == "error" and r3["error"]["code"] == "invalid_category"

    r4, err4, _ = asyncio.run(_call(url, "list_actions", {"dataset_id": ds_id, "page": 0}))
    assert not err4 and r4["status"] == "error" and r4["error"]["code"] == "invalid_page"

    r5, err5, _ = asyncio.run(_call(url, "explain_item", {"dataset_id": ds_id, "item_id": "PR-999"}))
    assert not err5 and r5["status"] == "error" and r5["error"]["code"] == "unknown_item"


def test_p1_1_explain_item_uses_saved_confirmations(isolated_mcp):
    """P1-1 fix: explain_item applies saved confirmations from dataset_confirmations."""
    _copy_case("c00_rubric_example", isolated_mcp["inputs"])
    url = isolated_mcp["url"]
    ds_id = asyncio.run(
        _call(url, "load_month", {"register_file": "purchase_register.csv", "gstr2b_file": "gstr2b.csv"})
    )[0]["dataset_id"]

    # Confirm PR-6 -> should have at_risk = 0.00, action = None
    rec, _, _ = asyncio.run(
        _call(url, "reconcile", {"dataset_id": ds_id, "confirmations": [{"item_id": "PR-6", "choice": "gstr2b.csv:4"}]})
    )
    assert rec["totals"]["itc_supported_by_2b"]["amount"] == "6640.00"

    exp, _, _ = asyncio.run(_call(url, "explain_item", {"dataset_id": ds_id, "item_id": "PR-6"}))
    assert exp["status"] == "ok"
    assert exp["at_risk"] == "0.00"
    assert exp["itc_supported_by_2b"] == "1440.00"
    assert exp["action"] is None


def test_p1_2_malformed_confirmation_dict_missing_keys_returns_error(isolated_mcp):
    """P1-2 fix: confirmations=[{'bad': 'x'}] returns invalid_confirmation error and logs audit."""
    _copy_case("c00_rubric_example", isolated_mcp["inputs"])
    url = isolated_mcp["url"]
    ds_id = asyncio.run(
        _call(url, "load_month", {"register_file": "purchase_register.csv", "gstr2b_file": "gstr2b.csv"})
    )[0]["dataset_id"]

    data, is_err, _res = asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id, "confirmations": [{"bad": "x"}]}))
    assert not is_err
    assert isinstance(data, dict)
    assert data["status"] == "error"
    assert data["error"]["code"] == "invalid_confirmation"


def test_agent_instructions_match_mcp_tool_contracts(isolated_mcp):
    """Verify every tool name and parameter referenced in agent/instructions.md exists in the live MCP schema."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async def _get_tools():
        async with streamable_http_client(isolated_mcp["url"]) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return (await s.list_tools()).tools

    tools = {t.name: t for t in asyncio.run(_get_tools())}
    instructions = (Path(__file__).resolve().parent.parent / "agent" / "instructions.md").read_text(encoding="utf-8")

    expected_calls = {
        "load_month": {"register_file", "gstr2b_file"},
        "reconcile": {"dataset_id", "confirmations"},
        "list_actions": {"dataset_id", "page", "confirmations"},
        "rank_suppliers": {"dataset_id"},
        "verify_audit": {"dataset_id"},
        "send_vendor_email": {"dataset_id", "action_id", "gstin", "item_ids", "amount_at_risk"},
        "post_journal_entry": {"dataset_id", "action_id", "item_ids", "amount"},
        "export_report": {"dataset_id", "confirmations"},
        "list_items": {"dataset_id", "category", "page"},
    }
    for tname, params in expected_calls.items():
        assert tname in instructions, f"{tname} missing from instructions.md"
        assert tname in tools, f"{tname} missing from MCP server"
        schema_props = set(tools[tname].input_schema.get("properties", {}).keys())
        assert params <= schema_props, f"{tname} param mismatch: {params - schema_props}"


def test_dry_run_end_to_end_unseen_case_via_mcp(isolated_mcp):
    """Verify full MCP tool chain on unseen Phase 3 dataset g02_5rows_all_mismatch."""
    g02 = Path(__file__).resolve().parent.parent / "tests" / "generated" / "g02_5rows_all_mismatch"
    shutil.copy2(g02 / "purchase_register.csv", isolated_mcp["inputs"] / "purchase_register.csv")
    shutil.copy2(g02 / "gstr2b.csv", isolated_mcp["inputs"] / "gstr2b.csv")
    url = isolated_mcp["url"]

    loaded, _, _ = asyncio.run(
        _call(url, "load_month", {"register_file": "purchase_register.csv", "gstr2b_file": "gstr2b.csv"})
    )
    assert loaded["status"] == "ok"
    ds_id = loaded["dataset_id"]

    rec, _, _ = asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id}))
    assert rec["status"] == "ok"
    for act in rec["proposed_actions"]:
        if act["kind"] == "vendor_email":
            r, _, _ = asyncio.run(
                _call(
                    url,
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
            r, _, _ = asyncio.run(
                _call(
                    url,
                    "post_journal_entry",
                    {
                        "dataset_id": ds_id,
                        "action_id": act["action_id"],
                        "item_ids": act["item_ids"],
                        "amount": act["amount_at_risk"],
                    },
                )
            )
        assert r["status"] == "executed"

    exp, _, _ = asyncio.run(_call(url, "export_report", {"dataset_id": ds_id}))
    assert exp["status"] == "exported"
    assert Path(exp["paths"]["json"]).exists()
    assert Path(exp["paths"]["md"]).exists()
    assert Path(exp["paths"]["csv"]).exists()


def test_phase4_mcp_tool_annotations_match_runtime_behavior(isolated_mcp):
    """Verify every tool's declared MCP annotations match actual DB/filesystem side effects and idempotency."""
    import sqlite3

    _copy_case("c00_rubric_example", isolated_mcp["inputs"])
    url = isolated_mcp["url"]
    db_path: Path = isolated_mcp["db"]

    async def _list_tools():
        async with streamable_http_client(url) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return (await s.list_tools()).tools

    tools = {t.name: t for t in asyncio.run(_list_tools())}
    expected = {
        "load_month": (False, False, True),
        "reconcile": (False, False, True),
        "list_actions": (True, False, True),
        "list_items": (True, False, True),
        "explain_item": (True, False, True),
        "rank_suppliers": (True, False, True),
        "verify_outcome": (True, False, True),
        "verify_audit": (True, False, True),
        "export_report": (False, False, True),
        "send_vendor_email": (False, True, True),
        "post_journal_entry": (False, True, True),
    }
    assert set(tools) == set(expected)
    for name, (ro, dest, idem) in expected.items():
        ann = tools[name].annotations
        assert ann is not None, f"missing annotations on {name}"
        assert ann.read_only_hint is ro, f"{name}.read_only_hint={ann.read_only_hint}, expected {ro}"
        assert ann.destructive_hint is dest, f"{name}.destructive_hint={ann.destructive_hint}, expected {dest}"
        assert ann.idempotent_hint is idem, f"{name}.idempotent_hint={ann.idempotent_hint}, expected {idem}"

    def _business_snapshot() -> dict[str, int]:
        with sqlite3.connect(db_path) as conn:
            return {
                tbl: conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                for tbl in ("datasets", "dataset_confirmations", "action_executions", "outbox", "ledger")
            }

    # load_month mutates datasets, and repeating it is idempotent on business state
    l1, _, _ = asyncio.run(
        _call(url, "load_month", {"register_file": "purchase_register.csv", "gstr2b_file": "gstr2b.csv"})
    )
    ds_id = l1["dataset_id"]
    snap_after_load = _business_snapshot()
    assert snap_after_load["datasets"] == 1
    l2, _, _ = asyncio.run(
        _call(url, "load_month", {"register_file": "purchase_register.csv", "gstr2b_file": "gstr2b.csv"})
    )
    assert l2["dataset_id"] == ds_id
    assert _business_snapshot() == snap_after_load

    # reconcile with confirmations mutates dataset_confirmations and is idempotent on repeat
    conf = [{"item_id": "PR-6", "choice": "gstr2b.csv:4"}]
    r1, _, _ = asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id, "confirmations": conf}))
    snap_after_rec = _business_snapshot()
    assert snap_after_rec["dataset_confirmations"] == 1
    r2, _, _ = asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id, "confirmations": conf}))
    assert r2["totals"] == r1["totals"]
    assert _business_snapshot() == snap_after_rec

    # Read-only tools (list_actions, list_items, explain_item, rank_suppliers, verify_outcome, verify_audit)
    # never mutate business tables or export files
    out_before = list((isolated_mcp["outputs"] / ds_id).glob("*"))
    la, _, _ = asyncio.run(_call(url, "list_actions", {"dataset_id": ds_id}))
    li, _, _ = asyncio.run(_call(url, "list_items", {"dataset_id": ds_id, "category": "ALL"}))
    ei, _, _ = asyncio.run(_call(url, "explain_item", {"dataset_id": ds_id, "item_id": "PR-6"}))
    rs, _, _ = asyncio.run(_call(url, "rank_suppliers", {"dataset_id": ds_id}))
    vo, _, _ = asyncio.run(_call(url, "verify_outcome", {"dataset_id": ds_id}))
    va, _, _ = asyncio.run(_call(url, "verify_audit", {"dataset_id": ds_id}))
    assert la["status"] == "ok" and li["status"] == "ok" and ei["status"] == "ok"
    assert rs["status"] == "ok" and vo["status"] == "verified" and va["status"] == "intact"
    assert _business_snapshot() == snap_after_rec
    assert list((isolated_mcp["outputs"] / ds_id).glob("*")) == out_before

    # export_report writes output files deterministically (idempotent repeat)
    e1, _, _ = asyncio.run(_call(url, "export_report", {"dataset_id": ds_id}))
    md1 = Path(e1["paths"]["md"]).read_bytes()
    e2, _, _ = asyncio.run(_call(url, "export_report", {"dataset_id": ds_id}))
    assert Path(e2["paths"]["md"]).read_bytes() == md1

    # Gated destructive writes mutate outbox/ledger + action_executions once and repeat idempotently
    email_act = next(a for a in la["proposed_actions"] if a["kind"] == "vendor_email")
    email_args = {
        "dataset_id": ds_id,
        "action_id": email_act["action_id"],
        "gstin": email_act["gstin"],
        "item_ids": email_act["item_ids"],
        "amount_at_risk": email_act["amount_at_risk"],
    }
    w1, _, _ = asyncio.run(_call(url, "send_vendor_email", email_args))
    snap_after_email = _business_snapshot()
    w2, _, _ = asyncio.run(_call(url, "send_vendor_email", email_args))
    assert w1["status"] == "executed" and w2["status"] == "already_executed"
    assert _business_snapshot() == snap_after_email
    assert snap_after_email["outbox"] == 1 and snap_after_email["action_executions"] == 1


def test_double_assignment_same_2b_row_rejected_via_mcp(isolated_mcp):
    """Phase 10b: two held items over ONE 2B row (c13: PR-12 and PR-41 both have sole candidate
    gstr2b.csv:15). Assigning that row to BOTH must never count it twice: the whole confirmation set is
    rejected with a reason naming the row, nothing is saved, and totals / proposed_actions are unchanged."""
    _copy_case("c13_ambiguous", isolated_mcp["inputs"])
    url = isolated_mcp["url"]
    ds_id = asyncio.run(
        _call(url, "load_month", {"register_file": "purchase_register.csv", "gstr2b_file": "gstr2b.csv"})
    )[0]["dataset_id"]

    base, _, _ = asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id}))
    held = {n["item_id"]: n["candidate_options"] for n in base["needs_user"]}
    assert held["PR-12"][:-1] == ["gstr2b.csv:15"] and held["PR-41"][:-1] == ["gstr2b.csv:15"]
    base_supported = Decimal(base["totals"]["itc_supported_by_2b"]["amount"])

    # 1. Same 2B row to BOTH items in one call -> rejected, clear reason, nothing saved.
    both = [{"item_id": "PR-12", "choice": "gstr2b.csv:15"}, {"item_id": "PR-41", "choice": "gstr2b.csv:15"}]
    rej, is_err, _ = asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id, "confirmations": both}))
    assert not is_err and rej["status"] == "error" and rej["error"]["code"] == "invalid_confirmation"
    assert "gstr2b.csv:15" in rej["error"]["message"] and "already matched" in rej["error"]["message"]
    after, _, _ = asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id}))
    assert after["saved_confirmations"] == []
    assert after["totals"] == base["totals"] and after["proposed_actions"] == base["proposed_actions"]
    assert after["needs_user_total"] == base["needs_user_total"]
    # Every downstream read tool refuses the same double claim (no path counts the row twice).
    for tool, extra in (("list_items", {"category": "AMBIGUOUS_MATCH", "page": 1}), ("export_report", {})):
        r, _, _ = asyncio.run(_call(url, tool, {"dataset_id": ds_id, "confirmations": both, **extra}))
        assert r["status"] == "error" and r["error"]["code"] == "invalid_confirmation", tool

    # 2. Valid resolution: one item takes the row, the other "none" -> row counted exactly once.
    ok_confs = [{"item_id": "PR-12", "choice": "gstr2b.csv:15"}, {"item_id": "PR-41", "choice": "none"}]
    ok, _, _ = asyncio.run(_call(url, "reconcile", {"dataset_id": ds_id, "confirmations": ok_confs}))
    assert ok["status"] == "ok"
    assert Decimal(ok["totals"]["itc_supported_by_2b"]["amount"]) == base_supported + Decimal("7294.23")
    assert ok["category_counts"].get("MISSING_IN_2B", 0) == base["category_counts"].get("MISSING_IN_2B", 0) + 1
    pr41_actions = [a for a in ok["proposed_actions"] if "PR-41" in a.get("item_ids", [])]
    assert pr41_actions and all(a["kind"] == "vendor_email" for a in pr41_actions)

    # 3. Sequential claims: a later call REPLACES saved confirmations (never merges), so the row is still
    #    counted once: PR-41 takes it, PR-12 goes back to held.
    seq, _, _ = asyncio.run(
        _call(
            url, "reconcile", {"dataset_id": ds_id, "confirmations": [{"item_id": "PR-41", "choice": "gstr2b.csv:15"}]}
        )
    )
    assert seq["status"] == "ok"
    assert seq["saved_confirmations"] == [{"item_id": "PR-41", "choice": "gstr2b.csv:15"}]
    assert Decimal(seq["totals"]["itc_supported_by_2b"]["amount"]) == base_supported + Decimal("7294.23")
    assert [n["item_id"] for n in seq["needs_user"] if n["item_id"] in ("PR-12", "PR-41")] == ["PR-12"]
