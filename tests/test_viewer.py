"""Judge view (viewer/workspace.py + viewer/app.py): file loading, instruction, read-only results, statuses."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
from helpers import REPO

from itc_guard.audit import verify_chain
from itc_guard.server import create_server
from viewer import workspace as ws

C00 = REPO / "cases" / "c00_rubric_example"
TEMPLATE = (REPO / "agent" / "standard_instruction.txt").read_text(encoding="utf-8")


def _pair(name: str) -> tuple[str, bytes]:
    return name, (C00 / name).read_bytes()


@pytest.fixture
def env(tmp_path):
    inputs, outputs = tmp_path / "inputs", tmp_path / "outputs"
    db = outputs / "itc.db"
    server, store = create_server(inputs_dir=inputs, outputs_dir=outputs, db_path=db)

    def call(name, **arguments):
        # mcp 2.3.0, mcp/server/mcpserver/tools/tool_manager.py: get_tool(name).fn is the registered callback.
        return server._tool_manager.get_tool(name).fn(**arguments)

    store.log_audit("demo_reset", {"backup": "test"}, "ok")
    return inputs, outputs, db, call


# ------------------------------------------------------------------------------------------ files


@pytest.mark.parametrize("name", ["purchase_register.csv", "Purchases Sept.csv", "2B.XLSX", r"C:\Users\x\gstr2b.csv"])
def test_safe_name_keeps_the_judges_basename(name):
    assert ws.safe_name(name) == Path(name.replace("\\", "/")).name


@pytest.mark.parametrize("name", ["", "..", "notes.txt", "a:b.csv", ".hidden.csv", "x\x00.csv", "x.csv.exe"])
def test_safe_name_rejects_unusable_names(name):
    with pytest.raises(ValueError):
        ws.safe_name(name)


def test_save_pair_different_names_and_backup(tmp_path):
    inputs, backups = tmp_path / "inputs", tmp_path / "backups"
    pair = ws.save_pair(inputs, "judge_a", _pair("purchase_register.csv"), _pair("gstr2b.csv"), backups)
    assert pair == ("judge_a/purchase_register.csv", "judge_a/gstr2b.csv")
    assert (inputs / pair[1]).read_bytes() == (C00 / "gstr2b.csv").read_bytes()
    # saving again moves the earlier files to a backup; nothing is deleted
    ws.save_pair(inputs, "judge_a", ("books.csv", b"x"), ("twob.csv", b"y"), backups)
    assert sorted(p.name for p in ws.lane_files(inputs, "judge_a")) == ["books.csv", "twob.csv"]
    saved = sorted(p.name for p in backups.rglob("*") if p.is_file())
    assert saved == ["gstr2b.csv", "purchase_register.csv"]
    assert ws.lane_files(inputs, "judge_b") == []


def test_save_pair_same_name_different_bytes_uses_subfolders(tmp_path):
    reg = ("data.csv", (C00 / "purchase_register.csv").read_bytes())
    g2b = ("DATA.csv", (C00 / "gstr2b.csv").read_bytes())
    pair = ws.save_pair(tmp_path, "judge_b", reg, g2b, tmp_path / "bk")
    assert pair == ("judge_b/books/data.csv", "judge_b/gstr2b/DATA.csv")


def test_one_file_picked_twice_reaches_the_engines_same_file_stop(env):
    inputs, outputs, db, call = env
    one = _pair("purchase_register.csv")
    reg, g2b = ws.save_pair(inputs, "judge_b", one, one, outputs / "backups")
    assert reg == g2b == "judge_b/purchase_register.csv"
    res = call("load_month", register_file=reg, gstr2b_file=g2b)
    assert res["status"] == "stopped" and res["stop"]["code"] == "same_file"
    load = ws.latest_load(db, "judge_b")
    assert load["outcome"] == "stopped:same_file"
    assert ws.stop_for_files(inputs, reg, g2b)["code"] == "same_file"


def test_unknown_lane_is_refused(tmp_path):
    with pytest.raises(ValueError):
        ws.save_pair(tmp_path, "judge_c", _pair("gstr2b.csv"), _pair("purchase_register.csv"), tmp_path)


def test_instruction_is_the_standard_one_with_only_file_names_filled_in():
    text = ws.instruction_for(TEMPLATE, "judge_a/Purchases Sept.csv", "judge_a/Supplier statement.csv")
    assert text == "Reconcile judge_a/Purchases Sept.csv against judge_a/Supplier statement.csv for this month."
    # one pass: a register literally called gstr2b.csv is not rewritten a second time
    text = ws.instruction_for(TEMPLATE, "judge_a/books/gstr2b.csv", "judge_a/gstr2b/gstr2b.csv")
    assert text == "Reconcile judge_a/books/gstr2b.csv against judge_a/gstr2b/gstr2b.csv for this month."
    assert ws.instruction_for(TEMPLATE, "purchase_register.csv", "gstr2b.csv") == TEMPLATE.strip()


def test_current_pair_forgets_files_removed_by_a_reset(tmp_path):
    inputs, state = tmp_path / "inputs", tmp_path / "workspaces.json"
    pair = ws.save_pair(inputs, "judge_a", _pair("purchase_register.csv"), _pair("gstr2b.csv"), tmp_path / "bk")
    ws.remember_pair(state, "judge_a", *pair)
    assert ws.current_pair(state, inputs, "judge_a")["register"] == pair[0]
    assert ws.current_pair(state, inputs, "judge_b") is None
    (inputs / pair[0]).unlink()
    assert ws.current_pair(state, inputs, "judge_a") is None


# ------------------------------------------------------------------------------- results (read-only)


def test_results_match_the_agents_export_and_lanes_stay_separate(env):
    inputs, outputs, db, call = env
    reg, g2b = ws.save_pair(inputs, "judge_a", _pair("purchase_register.csv"), _pair("gstr2b.csv"), outputs / "bk")
    assert ws.latest_load(db, "judge_a") is None  # nothing shown before the agent loads the files
    ds = call("load_month", register_file=reg, gstr2b_file=g2b)["dataset_id"]
    confirmations = json.loads((C00 / "answers.json").read_text(encoding="utf-8"))["confirmations"]
    call("reconcile", dataset_id=ds, confirmations=confirmations)

    load = ws.latest_load(db, "judge_a")
    assert load["outcome"] == "ok" and load["dataset_id"] == ds
    assert ws.latest_load(db, "judge_b") is None
    assert ws.dataset_ids_for_lane(db, "judge_a") == {ds} and ws.dataset_ids_for_lane(db, "judge_b") == set()

    confs, source = ws.effective_confirmations(db, ds)
    assert source == "saved" and confs == confirmations
    assert ws.exported_totals(outputs, ds, db) is None  # agent not finished yet
    call("export_report", dataset_id=ds)
    confs, source = ws.effective_confirmations(db, ds)
    assert source == "export_report" and confs == confirmations

    report = ws.report_for_dataset(db, ds, confs)
    expected = json.loads((C00 / "answers.json").read_text(encoding="utf-8"))["expected_post_confirmation_totals"]
    assert report.totals.to_dict() == expected
    assert ws.exported_totals(outputs, ds, db) == report.totals.to_dict()
    exported = json.loads((outputs / ds / "report.json").read_text(encoding="utf-8"))
    assert [it.to_dict() for it in report.items] == exported["items"]
    first, last = ws.audit_span(db, ds)
    assert first <= last


def test_action_statuses_server_state_first_then_trueforge_decision(env):
    inputs, outputs, db, call = env
    reg, g2b = ws.save_pair(inputs, "judge_a", _pair("purchase_register.csv"), _pair("gstr2b.csv"), outputs / "bk")
    ds = call("load_month", register_file=reg, gstr2b_file=g2b)["dataset_id"]
    actions = call("reconcile", dataset_id=ds)["proposed_actions"]
    email = next(a for a in actions if a["kind"] == "vendor_email")
    args = dict(
        dataset_id=ds,
        action_id=email["action_id"],
        gstin=email["gstin"],
        item_ids=email["item_ids"],
        amount_at_risk=email["amount_at_risk"],
    )
    assert call("send_vendor_email", **args)["status"] == "executed"
    assert call("send_vendor_email", **args)["status"] == "already_executed"

    report = ws.report_for_dataset(db, ds, [])
    others = [a["action_id"] for a in actions if a["action_id"] != email["action_id"]]
    assert len(others) >= 2
    approvals = {email["action_id"]: "allow", others[0]: "deny", others[1]: "requested"}
    blocked = ws.blocked_repeats(db, ds)
    assert blocked == Counter({email["action_id"]: 1})
    rows = {
        r["action_id"]: r
        for r in ws.action_rows(ds, report, ws.executions(db, ds), ws.gated_outcomes(db, ds), blocked, approvals)
    }
    assert set(rows) == {a["action_id"] for a in actions}
    assert rows[email["action_id"]]["status"].startswith("EXECUTED")
    assert rows[email["action_id"]]["repeats blocked"] == 1
    assert rows[others[0]]["status"].startswith("DENIED")
    assert rows[others[1]]["status"].startswith("PENDING: approval card")
    # TrueForge unreadable: never claims an approval outcome it cannot see
    unknown = ws.action_rows(ds, report, ws.executions(db, ds), {}, blocked, None)
    assert sum(r["status"].startswith("EXECUTED") for r in unknown) == 1
    assert all(r["status"].startswith(("EXECUTED", "NOT EXECUTED")) for r in unknown)


def test_viewer_reads_never_write_the_database(env):
    inputs, outputs, db, call = env
    reg, g2b = ws.save_pair(inputs, "judge_a", _pair("purchase_register.csv"), _pair("gstr2b.csv"), outputs / "bk")
    ds = call("load_month", register_file=reg, gstr2b_file=g2b)["dataset_id"]
    before = db.read_bytes()
    ws.latest_load(db, "judge_a")
    ws.effective_confirmations(db, ds)
    report = ws.report_for_dataset(db, ds, [])
    ws.action_rows(ds, report, ws.executions(db, ds), ws.gated_outcomes(db, ds), ws.blocked_repeats(db, ds), {})
    ws.audit_span(db, ds)
    assert db.read_bytes() == before
    assert verify_chain(db)[0]


# ------------------------------------------------------------------------------ TrueForge events


def _msg(call_id, name, args):
    return {
        "event": {
            "type": "model.message",
            "tool_calls": [{"id": call_id, "function": {"name": name, "arguments": json.dumps(args)}}],
        }
    }


def test_parse_events_reads_lane_dataset_and_each_approval_outcome():
    events = [
        _msg("c1", "load_month", {"register_file": "judge_b/x.csv", "gstr2b_file": "judge_b/y.csv"}),
        {"event": {"type": "tool.response", "tool_call_id": "c1", "content": '{"status":"ok","dataset_id":"abc"}'}},
        _msg("c2", "send_vendor_email", {"action_id": "a1"}),
        {"event": {"type": "tool.approval_required", "tool_calls": [{"id": "c2"}]}},
        {"event": {"type": "user.tool_approval", "tool_call_id": "c2", "approval": {"status": "allow"}}},
        _msg("c3", "post_journal_entry", {"action_id": "a2"}),
        {"event": {"type": "tool.approval_required", "tool_calls": [{"id": "c3"}]}},
        {"event": {"type": "user.tool_approval", "tool_call_id": "c3", "approval": {"status": "deny"}}},
        _msg("c4", "send_vendor_email", {"action_id": "a3"}),
        {"event": {"type": "tool.approval_required", "tool_calls": [{"id": "c4"}]}},
        # a later denied repeat of an allowed action never hides that it was allowed
        _msg("c5", "send_vendor_email", {"action_id": "a1"}),
        {"event": {"type": "user.tool_approval", "tool_call_id": "c5", "approval": {"status": "deny"}}},
        {"event": {"type": "tool.response", "tool_call_id": "zz", "content": "not json"}},
    ]
    lanes, datasets, approvals = ws.parse_events(list(reversed(events)))
    assert lanes == {"judge_b"} and datasets == {"abc"}
    assert approvals == {"a1": "allow", "a2": "deny", "a3": "requested"}


def test_lane_of_only_accepts_the_two_workspaces():
    assert ws.lane_of("judge_a/x.csv") == "judge_a"
    assert ws.lane_of("judge_b\\pair1\\x.csv") == "judge_b"
    assert ws.lane_of("x.csv") is None and ws.lane_of("judge_c/x.csv") is None


# ------------------------------------------------------------------------------------ page smoke


def test_page_renders_both_workspaces_without_errors(env, monkeypatch):
    from streamlit.testing.v1 import AppTest

    inputs, outputs, db, call = env
    reg, g2b = ws.save_pair(inputs, "judge_a", _pair("purchase_register.csv"), _pair("gstr2b.csv"), outputs / "bk")
    ws.remember_pair(outputs / "workspaces.json", "judge_a", reg, g2b)
    ds = call("load_month", register_file=reg, gstr2b_file=g2b)["dataset_id"]
    call("reconcile", dataset_id=ds)
    call("export_report", dataset_id=ds)
    monkeypatch.setenv("ITC_OUTPUTS_DIR", str(outputs))
    monkeypatch.setenv("ITC_DB_PATH", str(db))
    monkeypatch.setenv("ITC_INPUTS_DIR", str(inputs))
    monkeypatch.setenv("TRUEFORGE_BASE_URL", "http://127.0.0.1:9")  # unreachable: page must still render
    at = AppTest.from_file(str(REPO / "viewer" / "app.py"), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert [t.label for t in at.tabs] == ["Normal case (inputs/judge_a)", "Hard case (inputs/judge_b)"]
    page = " ".join(str(m.value) for m in at.markdown) + " ".join(str(c.value) for c in at.code)
    assert "Reconcile judge_a/purchase_register.csv against judge_a/gstr2b.csv for this month." in page
    assert "exported report.json matches" in page
    assert "Waiting for the agent" in page  # hard case: nothing loaded yet
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["At risk"].startswith("₹")


def test_stale_report_json_from_an_earlier_rehearsal_is_not_taken_as_finished(env):
    inputs, outputs, db, call = env
    reg, g2b = ws.save_pair(inputs, "judge_a", _pair("purchase_register.csv"), _pair("gstr2b.csv"), outputs / "bk")
    ds = call("load_month", register_file=reg, gstr2b_file=g2b)["dataset_id"]
    # same content-addressed dataset exported before a demo reset: outputs/<ds>/report.json survives the reset
    (outputs / ds).mkdir(parents=True, exist_ok=True)
    (outputs / ds / "report.json").write_text('{"totals": {"stale": true}}', encoding="utf-8")
    assert ws.exported_totals(outputs, ds, db) is None
    call("reconcile", dataset_id=ds)
    call("export_report", dataset_id=ds)
    assert ws.exported_totals(outputs, ds, db) == ws.report_for_dataset(db, ds, []).totals.to_dict()


def test_stale_source_guard_catches_new_upload_disk_edit_and_removal(env, monkeypatch):
    from streamlit.testing.v1 import AppTest

    inputs, outputs, db, call = env
    state = outputs / "workspaces.json"
    reg, g2b = ws.save_pair(inputs, "judge_a", _pair("purchase_register.csv"), _pair("gstr2b.csv"), outputs / "bk")
    ws.remember_pair(state, "judge_a", reg, g2b)
    ds = call("load_month", register_file=reg, gstr2b_file=g2b)["dataset_id"]
    call("reconcile", dataset_id=ds)
    call("export_report", dataset_id=ds)
    load = ws.latest_load(db, "judge_a")
    assert ws.stale_source_reason(db, inputs, state, "judge_a", load) is None

    # 1. Saving a new pair after load_month triggers stale-source guard and hides old totals in the UI
    reg2, g2b2 = ws.save_pair(
        inputs,
        "judge_a",
        ("new_reg.csv", (C00 / "purchase_register.csv").read_bytes()),
        ("new_2b.csv", (C00 / "gstr2b.csv").read_bytes()),
        outputs / "bk",
    )
    ws.remember_pair(state, "judge_a", reg2, g2b2)
    reason = ws.stale_source_reason(db, inputs, state, "judge_a", load)
    assert reason is not None and "New files were saved" in reason

    monkeypatch.setenv("ITC_OUTPUTS_DIR", str(outputs))
    monkeypatch.setenv("ITC_DB_PATH", str(db))
    monkeypatch.setenv("ITC_INPUTS_DIR", str(inputs))
    monkeypatch.setenv("TRUEFORGE_BASE_URL", "http://127.0.0.1:9")
    at = AppTest.from_file(str(REPO / "viewer" / "app.py"), default_timeout=60).run()
    assert not at.exception
    page = " ".join(str(m.value) for m in at.markdown)
    assert "Stale source" in page
    assert "exported report.json matches" not in page

    # 2. Direct disk edit without remember_pair (even restoring saved_at < load.ts) is still caught by byte hash
    reg3, g2b3 = ws.save_pair(inputs, "judge_a", _pair("purchase_register.csv"), _pair("gstr2b.csv"), outputs / "bk")
    ds3 = call("load_month", register_file=reg3, gstr2b_file=g2b3)["dataset_id"]
    load3 = ws.latest_load(db, "judge_a")
    assert load3["dataset_id"] == ds3
    assert ws.stale_source_reason(db, inputs, state, "judge_a", load3) is None
    (inputs / reg3).write_bytes((inputs / reg3).read_bytes() + b"\n")
    assert "contents on disk changed" in (ws.stale_source_reason(db, inputs, state, "judge_a", load3) or "")

    # 3. Missing source file on disk triggers stale-source guard
    (inputs / reg3).unlink()
    assert "no longer in this workspace" in (ws.stale_source_reason(db, inputs, state, "judge_a", load3) or "")


# ------------------------------------------------------------------------ Phase 17 polish + bugfix


def test_denied_action_shows_denied_in_both_tables(env, monkeypatch):
    import random

    from streamlit.testing.v1 import AppTest

    from itc_guard.gstin import make_gstin

    inputs, outputs, db, call = env
    # Build a small synthetic pair where one GSTIN has BOTH a duplicate (reversal_entry) and a missing-2B (vendor_email)
    gstin = make_gstin(random.Random(1), "27")
    reg_csv = (
        "gstin,supplier_name,invoice_no,invoice_date,taxable_value,igst,cgst,sgst\n"
        f"{gstin},Alpha Traders,INV-001,2026-10-05,10000,1800,0,0\n"
        f"{gstin},Alpha Traders,INV-001,2026-10-05,10000,1800,0,0\n"
        f"{gstin},Alpha Traders,INV-002,2026-10-06,5000,900,0,0\n"
    ).encode()
    g2b_csv = (
        "gstin,supplier_name,invoice_no,invoice_date,taxable_value,igst,cgst,sgst\n"
        f"{gstin},Alpha Traders,INV-001,2026-10-05,10000,1800,0,0\n"
    ).encode()

    reg, g2b = ws.save_pair(
        inputs, "judge_a", ("purchase_register.csv", reg_csv), ("gstr2b.csv", g2b_csv), outputs / "bk"
    )
    ws.remember_pair(outputs / "workspaces.json", "judge_a", reg, g2b)
    ds = call("load_month", register_file=reg, gstr2b_file=g2b)["dataset_id"]
    actions = call("reconcile", dataset_id=ds)["proposed_actions"]
    email = next(a for a in actions if a["kind"] == "vendor_email")
    rev = next(a for a in actions if a["kind"] == "reversal_entry")

    # Execute reversal, deny vendor email in TrueForge (no server call for denied email)
    assert (
        call(
            "post_journal_entry",
            dataset_id=ds,
            action_id=rev["action_id"],
            item_ids=rev["item_ids"],
            amount=rev["amount_at_risk"],
        )["status"]
        == "executed"
    )
    approvals = {email["action_id"]: "deny", rev["action_id"]: "allow"}
    report = ws.report_for_dataset(db, ds, [])

    ranking = ws.suppliers_for_dataset(db, ds, report, approvals=approvals)
    sup_rows = ws.supplier_rows(ranking)
    assert len(sup_rows) == 1
    assert sup_rows[0]["Action status"] == "Email: denied · Reversal: executed"
    assert "proposed" not in sup_rows[0]["Action status"].lower()

    act_rows = {
        r["action_id"]: r
        for r in ws.action_rows(ds, report, ws.executions(db, ds), ws.gated_outcomes(db, ds), Counter(), approvals)
    }
    assert "DENIED" in act_rows[email["action_id"]]["status"]
    assert "EXECUTED" in act_rows[rev["action_id"]]["status"]
    assert act_rows[email["action_id"]]["amount"] == "₹900.00"

    # End-to-end Streamlit AppTest: both tables show "denied"
    monkeypatch.setenv("ITC_OUTPUTS_DIR", str(outputs))
    monkeypatch.setenv("ITC_DB_PATH", str(db))
    monkeypatch.setenv("ITC_INPUTS_DIR", str(inputs))
    monkeypatch.setattr(
        ws,
        "trueforge_sessions",
        lambda base_url, since: [
            ws.SessionView(
                session_id="sess-1",
                title="Test",
                created_at="2026-12-13T10:00:00Z",
                status="idle",
                cost_usd=0.01,
                duration_ms=1200,
                turns=3,
                lanes={"judge_a"},
                dataset_ids={ds},
                approvals=approvals,
            )
        ],
    )
    at = AppTest.from_file(str(REPO / "viewer" / "app.py"), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    tables = [t.value.to_dict(orient="records") for t in at.table]
    sup_table = next(rows for rows in tables if rows and "Action status" in rows[0])
    act_table = next(rows for rows in tables if rows and "action_id" in rows[0])
    assert sup_table[0]["Action status"] == "Email: denied · Reversal: executed"
    email_row = next(r for r in act_table if r["action_id"] == email["action_id"])
    assert "denied" in email_row["status"].lower()


def test_polish_labels_formatting_order_and_chrome(env, monkeypatch):
    from decimal import Decimal

    from streamlit.testing.v1 import AppTest

    assert ws.inr(Decimal("1800.00")) == "₹1,800.00"
    assert ws.inr(Decimal("123456.78")) == "₹1,23,456.78"
    assert ws.inr(None) == "—"
    assert ws.inr(float("nan")) == "—"
    assert ws.inr(Decimal("NaN")) == "—"
    assert ws.dash(None) == "—"
    assert ws.category_label("DUPLICATE_IN_BOOKS") == "Duplicate in books"
    assert ws.category_label("TAX_HEAD_MISMATCH") == "Tax type differs"
    assert ws.category_label("VALUE_MISMATCH") == "Amount differs"
    assert ws.category_label("MISSING_IN_2B") == "Not in GSTR-2B"
    assert ws.category_label("MISSING_IN_BOOKS") == "Not in books"
    assert ws.category_label("PROBABLE_MATCH", confirmed=True) == "Probable match (confirmed by you)"
    assert ws.category_label("PROBABLE_MATCH", confirmed=False) == "Probable match (awaiting you)"
    assert ws.category_label("AMBIGUOUS_MATCH") == "Ambiguous — asked you"
    assert ws.category_label("MATCHED") == "Matched"

    cfg = (REPO / ".streamlit" / "config.toml").read_text(encoding="utf-8")
    assert 'toolbarMode = "minimal"' in cfg

    inputs, outputs, db, call = env
    reg, g2b = ws.save_pair(inputs, "judge_a", _pair("purchase_register.csv"), _pair("gstr2b.csv"), outputs / "bk")
    ws.remember_pair(outputs / "workspaces.json", "judge_a", reg, g2b)
    ds = call("load_month", register_file=reg, gstr2b_file=g2b)["dataset_id"]
    confirmations = json.loads((C00 / "answers.json").read_text(encoding="utf-8"))["confirmations"]
    call("reconcile", dataset_id=ds, confirmations=confirmations)
    call("export_report", dataset_id=ds)

    monkeypatch.setenv("ITC_OUTPUTS_DIR", str(outputs))
    monkeypatch.setenv("ITC_DB_PATH", str(db))
    monkeypatch.setenv("ITC_INPUTS_DIR", str(inputs))
    monkeypatch.setenv("TRUEFORGE_BASE_URL", "http://127.0.0.1:9")
    at = AppTest.from_file(str(REPO / "viewer" / "app.py"), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]

    md_all = "\n".join(str(m.value) for m in at.markdown)
    pos_sup = md_all.index("Suppliers to chase")
    pos_act = md_all.index("Proposed actions and their approval status")
    pos_eff = md_all.index("ITC effect (after posted reversals)")
    pos_cost = md_all.index("Measured time and cost")
    assert pos_sup < pos_act < pos_eff < pos_cost

    captions = " ".join(str(c.value) for c in at.caption)
    assert "you confirmed 1 probable match (PR-6)" in captions
    assert "from load to export, including time waiting for your approvals" in captions
    assert "6 items" in captions

    discrepancy_exp = next(e for e in at.expander if e.label == "Discrepancies by category")
    assert not discrepancy_exp.proto.expanded
    disc_rows = discrepancy_exp.table[0].value.to_dict(orient="records")
    assert all(r["code"] != "MATCHED" and r["category"] != "Matched" for r in disc_rows)
    assert all(str(r["at risk"]).startswith("₹") for r in disc_rows)
    assert any(r["category"] == "Probable match (confirmed by you)" for r in disc_rows)

    all_items_exp = next(e for e in at.expander if e.label.startswith("All items"))
    assert not all_items_exp.proto.expanded
    item_rows = all_items_exp.table[0].value.to_dict(orient="records")
    for row in item_rows:
        for val in row.values():
            assert str(val) not in ("None", "nan", "NaN")
