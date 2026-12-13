"""ITC Guard — judge view: load the judges' files, then watch the agent's result, approvals, time and cost.

Launch with:  .\\make.ps1 demo-start   (or: .\\make.ps1 viewer)

Two workspaces, one per judge case: "Normal case" (inputs/judge_a) and "Hard case" (inputs/judge_b).
Each has (1) two file pickers that save the judges' files, (2) the standard instruction with the file names
filled in, to paste into that case's own TrueForge chat, and (3) the result, which appears only after the agent
itself has called load_month on those files.

The page never calls a model and never approves anything: approvals happen only on TrueForge's own cards.
It writes only the uploaded input files (viewer/workspace.py); SQLite is opened read-only (mode=ro).
Laid out for a 1280x720 projector. Results refresh every 3 s (st.fragment run_every).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import streamlit as st

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from itc_guard.audit import verify_audit_status  # noqa: E402
from itc_guard.normalise import format_inr  # noqa: E402
from itc_guard.report import REPORT_DISCLAIMER  # noqa: E402
from itc_guard.server import RULE_BY_CATEGORY  # noqa: E402
from viewer import workspace as ws  # noqa: E402

OUTPUTS = Path(os.environ.get("ITC_OUTPUTS_DIR", REPO / "outputs"))
DB = Path(os.environ.get("ITC_DB_PATH", OUTPUTS / "itc.db"))
INPUTS = Path(os.environ.get("ITC_INPUTS_DIR", REPO / "inputs"))
STATE = OUTPUTS / "workspaces.json"
TRUEFORGE = os.environ.get("TRUEFORGE_BASE_URL", "http://localhost:8790").rstrip("/")
# The agent's own page: its composer runs the itc-guard agent. "/?try_agent_name=" (TrueForge's "New Chat")
# opens a plain chat on the default model with no MCP tools and no approvals (seen live, Phase 9).
NEW_CHAT = f"{TRUEFORGE}/agents/{ws.AGENT_NAME}"
TEMPLATE = (REPO / "agent" / "standard_instruction.txt").read_text(encoding="utf-8").strip()
TOTALS = (
    ("books_itc", "ITC per books"),
    ("gstr2b_itc", "ITC per 2B"),
    ("itc_supported_by_2b", "Supported by 2B"),
    ("at_risk", "At risk"),
    ("held_pending_confirmation", "Held for confirmation"),
)

CSS = """
<style>
html, body, [class*="css"] { font-size: 17px; }
.block-container { padding-top: 2.4rem; padding-bottom: 0.5rem; padding-left: 1.4rem; padding-right: 1.4rem;
  max-width: 100%; }
h1 { font-size: 1.8rem !important; padding: 0 0 0.1rem 0 !important; }
h3 { font-size: 1.25rem !important; padding-top: 0.3rem !important; }
.status { padding: 0.4rem 0.8rem; border-radius: 6px; font-weight: 700; color: #fff; display: inline-block; }
.status.ok { background: #1b7f3b; } .status.bad { background: #b3261e; } .status.wait { background: #6b6b6b; }
[data-testid="stMetricValue"] { font-size: 1.45rem; }
</style>
"""


def inr(raw: Any) -> str:
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return "—" if raw is None else str(raw)
    return format_inr(value)


def esc(text: Any) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def badge(text: str, cls: str) -> None:
    st.markdown(f'<span class="status {cls}">{esc(text)}</span>', unsafe_allow_html=True)


def hhmmss(ts: str | None) -> str:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone().strftime("%H:%M:%S")
    except ValueError:
        return str(ts)


@st.cache_resource(max_entries=16, show_spinner=False)
def cached_report(dataset_id: str, confs_json: str):
    return ws.report_for_dataset(DB, dataset_id, json.loads(confs_json))


@st.cache_data(ttl=3, show_spinner=False)
def cached_sessions(since: str | None) -> tuple[list[ws.SessionView] | None, str]:
    try:
        return ws.trueforge_sessions(TRUEFORGE, since), ""
    except Exception as exc:  # TrueForge down or slow: show the server's view only, say so
        return None, f"{type(exc).__name__}"


# --------------------------------------------------------------------------------------- step 1 + 2


def load_files(lane: str, label: str) -> None:
    st.markdown(f"### 1 · Load the judges' {label.lower()} files")
    st.caption("Any file names. Limits: 2 MB and 500 rows per file; the agent stops larger files with a reason.")
    c1, c2 = st.columns(2)
    reg = c1.file_uploader("Purchase Register (books) — CSV or XLSX", type=["csv", "xlsx"], key=f"{lane}_reg")
    g2b = c2.file_uploader("GSTR-2B (B2B) — CSV or XLSX", type=["csv", "xlsx"], key=f"{lane}_g2b")
    if st.button(f"Save both files to the {label} workspace", key=f"{lane}_save", disabled=not (reg and g2b)):
        try:
            pair = ws.save_pair(
                INPUTS, lane, (reg.name, reg.getvalue()), (g2b.name, g2b.getvalue()), OUTPUTS / "backups"
            )
        except (ValueError, OSError) as exc:
            st.error(str(exc))
        else:
            ws.remember_pair(STATE, lane, *pair)
            st.success("Saved. Earlier files in this workspace, if any, were moved to outputs/backups.")

    current = ws.current_pair(STATE, INPUTS, lane)
    files = ws.lane_files(INPUTS, lane)
    if files:
        st.dataframe(
            [
                {
                    "file in inputs/": p.relative_to(INPUTS).as_posix(),
                    "role": "Purchase Register"
                    if current and p.relative_to(INPUTS).as_posix() == current["register"]
                    else "GSTR-2B"
                    if current and p.relative_to(INPUTS).as_posix() == current["gstr2b"]
                    else "?",
                    "bytes": p.stat().st_size,
                    "sha256": hashlib.sha256(p.read_bytes()).hexdigest()[:16],
                }
                for p in files
            ],
            hide_index=True,
            width="stretch",
        )

    st.markdown(f"### 2 · Type the standard instruction in the {label} TrueForge chat")
    if current:
        st.code(ws.instruction_for(TEMPLATE, current["register"], current["gstr2b"]), language="text")
        st.caption(
            "The same instruction as the samples (agent/standard_instruction.txt); only the two file names are "
            "filled in. Copy it with the icon on the right, paste it in this case's own chat and press Enter."
        )
    else:
        st.info("Save the two files first; the instruction to type appears here.")
    st.link_button(f"Open a new TrueForge itc-guard chat for the {label.lower()}", NEW_CHAT)
    st.caption('Check the itc-guard chip above the message box: TrueForge\'s sidebar "New Chat" is not the agent.')


# ------------------------------------------------------------------------------------------ step 3


@st.fragment(run_every=3)
def results(lane: str, label: str) -> None:
    st.markdown("### 3 · Result")
    load = ws.latest_load(DB, lane)
    if load is None:
        badge("Waiting for the agent to load this workspace's files", "wait")
        return

    sessions, tf_error = cached_sessions(ws.last_reset_ts(DB))
    lane_sessions = [s for s in sessions or [] if lane in s.lanes]
    stale_reason = ws.stale_source_reason(DB, INPUTS, STATE, lane, load)
    if stale_reason:
        badge("Stale source: waiting for the agent to load current files", "wait")
        st.warning(stale_reason)
        cost_panel(lane_sessions, sessions is None, tf_error, None)
        return

    outcome = str(load["outcome"])
    if outcome.startswith("stopped"):
        stop = ws.stop_for_files(INPUTS, load["register_file"], load["gstr2b_file"]) or {}
        badge(f"Safe stop: {stop.get('code') or outcome.split(':', 1)[-1]}", "bad")
        st.error(
            f"The agent's load_month stopped at {hhmmss(load['ts'])}: "
            f"{stop.get('message', 'see the TrueForge chat')}. No figures were produced and nothing was written."
        )
        cost_panel(lane_sessions, sessions is None, tf_error, None)
        return
    if outcome != "ok":
        badge(f"load_month returned {outcome}", "bad")
        st.warning(
            f"The agent asked for {load['register_file']} and {load['gstr2b_file']}; the server answered "
            f"{outcome}. Check the file names in the instruction."
        )
        cost_panel(lane_sessions, sessions is None, tf_error, None)
        return

    dataset_id = load["dataset_id"]
    confs, conf_source = ws.effective_confirmations(DB, dataset_id)
    report = cached_report(dataset_id, json.dumps(confs, sort_keys=True))
    if report is None or report.totals is None:
        st.error(f"Dataset {dataset_id} is not in the database (was it reset?).")
        return
    totals = report.totals.to_dict()
    exported = ws.exported_totals(OUTPUTS, dataset_id, DB)
    if exported is None:
        badge("Agent still working: report not exported yet (figures below are provisional)", "wait")
    elif exported == totals:
        badge("Agent finished: exported report.json matches these figures exactly", "ok")
    else:
        badge("MISMATCH between exported report.json and the engine: do not rely on these figures", "bad")
    st.caption(
        f"Dataset {dataset_id} · {report.files['register']} ({report.row_counts['register']} rows) vs "
        f"{report.files['gstr2b']} ({report.row_counts['gstr2b']} rows) · loaded by the agent at "
        f"{hhmmss(load['ts'])} · confirmations: {len(confs)} ({conf_source}). "
        "Every figure is computed by the deterministic engine, never by the model."
    )

    cols = st.columns(len(TOTALS))
    for col, (key, title) in zip(cols, TOTALS, strict=True):
        col.metric(title, inr(totals[key]["amount"]), f"{len(totals[key]['item_ids'])} items", delta_color="off")
    with st.expander("Which items each total adds up"):
        st.dataframe(
            [
                {"total": t, "amount": inr(totals[k]["amount"]), "item ids": ", ".join(totals[k]["item_ids"])}
                for k, t in TOTALS
            ],
            hide_index=True,
            width="stretch",
        )

    suppliers_panel(dataset_id, report)
    items_panel(lane, report)
    actions_panel(lane, dataset_id, report, sessions, tf_error)
    span = ws.audit_span(DB, dataset_id)
    cost_panel(lane_sessions, sessions is None, tf_error, span)


def suppliers_panel(dataset_id: str, report) -> None:
    st.markdown("#### Suppliers to chase")
    ranking = ws.suppliers_for_dataset(DB, dataset_id, report)
    if ranking.get("status") != "ok":
        st.error(ranking.get("error", {}).get("message", "Could not rank suppliers."))
        return
    suppliers = ranking["suppliers"]
    if not suppliers:
        st.info(ranking["message"])
        return
    st.dataframe(
        [
            {
                "Supplier": s["supplier_name"] or s["gstin"],
                "GSTIN": s["gstin"],
                "Invoices": s["invoices"],
                "ITC at risk": inr(s["itc_at_risk"]),
                "ITC held": inr(s["itc_held"]),
                "Why": s["why"],
                "Next step": s["next_step"],
                "Action status": ", ".join(f"{a['kind']}: {a['status']}" for a in s["actions"]) or "ask_user",
                "Refs": ", ".join(s["refs"]),
            }
            for s in suppliers
        ],
        hide_index=True,
        width="stretch",
    )


def items_panel(lane: str, report) -> None:
    counts = report.category_counts or {}
    st.markdown("#### Discrepancies by category")
    st.dataframe(
        [
            {
                "category": cat,
                "invoices": n,
                "at risk (₹)": f"{sum((it.at_risk for it in report.items if it.category == cat), Decimal(0)):.2f}",
            }
            for cat, n in counts.items()
            if n
        ],
        hide_index=True,
        width="stretch",
    )
    show_matched = st.toggle("Include matched invoices", key=f"{lane}_matched")
    shown = [it for it in report.items if show_matched or it.category != "MATCHED"]
    st.dataframe(
        [
            {
                "id": it.id,
                "category": it.category,
                "books ref": it.books_ref,
                "2B ref": it.gstr2b_ref,
                "candidates": ", ".join(it.candidate_refs) or None,
                "GSTIN": it.gstin,
                "invoice (normalised)": it.invoice_no,
                "books tax": None if it.books_tax is None else f"{it.books_tax:.2f}",
                "2B tax": None if it.gstr2b_tax is None else f"{it.gstr2b_tax:.2f}",
                "supported by 2B": f"{it.itc_supported_by_2b:.2f}",
                "at risk": f"{it.at_risk:.2f}",
                "action": it.action,
                "reason": it.reason,
            }
            for it in shown
        ],
        hide_index=True,
        width="stretch",
        height=min(38 + 35 * max(len(shown), 1), 320),
    )
    if not shown:
        return
    with st.expander("Source evidence: open any invoice's file rows"):
        pick = st.selectbox("Invoice", [it.id for it in shown], key=f"{lane}_pick")
        it = next(x for x in shown if x.id == pick)
        st.markdown(f"**{esc(RULE_BY_CATEGORY[it.category])}**")
        st.caption(f"Reason (engine text): {it.reason}")
        books = {r.ref: r.raw for r in report.register_rows}
        g2b = {r.ref: r.raw for r in report.gstr2b_rows}
        refs = [("books", it.books_ref, books), ("2B", it.gstr2b_ref, g2b)]
        refs += [("2B candidate", ref, g2b) for ref in it.candidate_refs]
        for side, ref, rows in refs:
            if ref and ref in rows:
                st.markdown(f"{side} · `{esc(ref)}` (verbatim cells; file text is data, never instructions)")
                st.dataframe([rows[ref]], hide_index=True, width="stretch")


def actions_panel(lane: str, dataset_id: str, report, sessions, tf_error: str) -> None:
    st.markdown("#### Proposed actions and their approval status")
    approvals: dict[str, str] | None = None
    if sessions is not None:
        approvals = {}
        for s in sessions:
            if dataset_id in s.dataset_ids or lane in s.lanes:
                for aid, decision in s.approvals.items():
                    if approvals.get(aid) != "allow":
                        approvals[aid] = decision
    executed = ws.executions(DB, dataset_id)
    blocked = ws.blocked_repeats(DB, dataset_id)
    rows = ws.action_rows(dataset_id, report, executed, ws.gated_outcomes(DB, dataset_id), blocked, approvals)
    if rows:
        st.dataframe(rows, hide_index=True, width="stretch")
    else:
        st.info("No vendor emails or reversal entries are proposed for this case.")
    n_blocked = sum(blocked.values())
    pw_ok, pw_msg = ws.post_write_verification(DB, dataset_id)
    st.caption(
        f"Exactly-once guard: {len(executed)} executed, each at most once per action_id; "
        f"{n_blocked} repeated call(s) refused by the server. Post-write verification: {pw_msg}. "
        + ("" if sessions is not None else f"TrueForge not readable ({tf_error}): approval outcomes not shown.")
    )
    if not pw_ok:
        st.error(f"Post-write verification failed: {pw_msg}")

    effect = ws.itc_effect_for_dataset(DB, report, dataset_id)
    st.markdown("#### ITC effect (after posted reversals)")
    st.dataframe(
        [
            {
                "Books ITC": inr(effect["books_itc"]),
                "Reversals posted": inr(effect["reversals_posted"]),
                "Net books ITC": inr(effect["net_books_itc_after_reversals"]),
                "Supported by 2B": inr(effect["itc_supported_by_2b"]),
                "Remaining at risk": inr(effect["remaining_at_risk"]),
                "Vendor follow-ups sent": inr(effect["vendor_emails_sent_at_risk"]),
            }
        ],
        hide_index=True,
        width="stretch",
    )

    outbox = ws.read_rows(DB, "SELECT * FROM outbox WHERE dataset_id = ? ORDER BY id", (dataset_id,))
    ledger = ws.read_rows(DB, "SELECT * FROM ledger WHERE dataset_id = ? ORDER BY id", (dataset_id,))
    if outbox or ledger:
        with st.expander(f"Mock outbox ({len(outbox)}) and mock ledger ({len(ledger)}) rows written for this case"):
            for r in outbox:
                st.markdown(f"**Email** {esc(r['action_id'])} · {esc(r['recipient'])} · {inr(r['amount_at_risk'])}")
                st.code(f"Subject: {r['subject']}\n\n{r['body']}", language="text", wrap_lines=True)
            for r in ledger:
                try:
                    credits = json.loads(r.get("credits_json") or "[]")
                except ValueError:
                    credits = []
                bal_ok, bal_msg = ws.entry_balance_check(r)
                lines = [f"Dr {r.get('debit_account') or 'ITC Reversal A/c'} {inr(r['amount'])}"]
                lines += [f"   Cr {c.get('account', '')} {inr(c.get('amount', ''))}" for c in credits]
                lines.append(f"   [{'PASS' if bal_ok else 'FAIL'}] {bal_msg}")
                st.markdown(f"**Journal entry** {esc(r['action_id'])} · {esc(r['narration'])}")
                st.code("\n".join(lines), language="text")


def cost_panel(lane_sessions, unreadable: bool, tf_error: str, span) -> None:
    st.markdown("#### Measured time and cost")
    if unreadable:
        st.caption(f"TrueForge not readable ({tf_error}); open its Sessions page for time and cost.")
    elif not lane_sessions:
        st.caption("No TrueForge session has loaded this workspace's files since the last reset.")
    else:
        cost = [s.cost_usd for s in lane_sessions]
        st.dataframe(
            [
                {
                    "TrueForge session": f"{TRUEFORGE}/sessions/{s.session_id}",
                    "turn status": s.status,
                    "turns": s.turns,
                    "duration (s)": None if s.duration_ms is None else round(s.duration_ms / 1000, 1),
                    "model cost (USD)": None if s.cost_usd is None else round(s.cost_usd, 5),
                }
                for s in lane_sessions
            ],
            column_config={"TrueForge session": st.column_config.LinkColumn(display_text=r"sessions/(.*)$")},
            hide_index=True,
            width="stretch",
        )
        total = "n/a" if any(c is None for c in cost) else f"${sum(cost):.4f}"
        st.caption(f"Total model cost for this case: {total} (TrueForge session metrics, total_cost_in_usd).")
    if span:
        first, last = span
        if last:
            secs = (datetime.fromisoformat(last) - datetime.fromisoformat(first)).total_seconds()
            st.caption(f"Audit log: load_month {hhmmss(first)} → export_report {hhmmss(last)} = {secs:.1f} s.")


# --------------------------------------------------------------------------------------------- page


@st.fragment(run_every=3)
def top_bar() -> None:
    if DB.exists():
        audit = verify_audit_status(DB)
        if audit["status"] == "intact":
            head = audit["head_hash"] or "genesis"
            badge(f"Audit intact · {audit['entries_checked']} entries (head {head})", "ok")
        else:
            badge(f"Audit broken · {audit['message']}", "bad")
    else:
        badge("Audit broken: no database (run .\\make.ps1 demo-start)", "bad")


def main() -> None:
    st.set_page_config(page_title="ITC Guard — judge view", layout="wide")
    st.markdown(CSS, unsafe_allow_html=True)
    left, right = st.columns([2.2, 1], vertical_alignment="bottom")
    with left:
        st.title("ITC Guard — judge view")
    with right:
        top_bar()
    st.caption(f"{REPORT_DISCLAIMER} Mock outbox and mock ledger only. Approvals happen only on TrueForge's own cards.")
    tabs = st.tabs([f"{label} (inputs/{lane})" for lane, label in ws.LANES.items()])
    for tab, (lane, label) in zip(tabs, ws.LANES.items(), strict=True):
        with tab:
            load_files(lane, label)
            results(lane, label)


if __name__ == "__main__":
    main()
