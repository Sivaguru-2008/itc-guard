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
import math
import os
import sqlite3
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
from itc_guard.server import RULE_BY_CATEGORY  # noqa: E402
from itc_guard.store import compute_proposed_actions  # noqa: E402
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

# Presentation only (.streamlit/config.toml [theme] sets the base palette). Light blue for structure, totals and
# table headers, pink for step labels, the chat button, the active tab and at-risk figures, white cards on a light
# blue page. Solid tints only. Cards are st.container(border=True, key="card_..."); Streamlit adds the class
# "st-key-<key>" to a keyed container, which is what the selectors below target.
CSS = """
<style>
:root {
  --sky-50: #F0F9FF; --sky-100: #E0F2FE; --sky-200: #BAE6FD; --sky-600: #0284C7; --sky-700: #0369A1;
  --sky-800: #075985; --sky-900: #0C4A6E;
  --pink-50: #FDF2F8; --pink-100: #FCE7F3; --pink-200: #FBCFE8; --pink-600: #DB2777; --pink-700: #BE185D;
  --ink: #0F172A; --text: #1E293B; --muted: #475569; --line: #D9E8F6; --card: #FFFFFF;
}
.block-container { padding: 0.8rem 2rem 2rem 2rem; max-width: 1360px; }
header[data-testid="stHeader"] { background: transparent; height: 2.2rem; }
[data-testid="stDecoration"], [data-testid="stAppDeployButton"], .stAppDeployButton { display: none !important; }
[data-testid="stHeaderActionElements"] { display: none !important; }
/* Streamlit dims every element while the 3 s auto-refresh runs (data-stale="true"): keep the page crisp. */
[data-testid="stElementContainer"][data-stale="true"], [data-stale="true"] > [data-testid="stVerticalBlock"] {
  opacity: 1 !important; filter: none !important; }
/* Streamlit draws captions at opacity 0.6 and dims expander titles to 0.33 while refreshing: use a solid colour. */
[data-testid="stCaptionContainer"] { opacity: 1 !important; }
[data-testid="stExpander"] summary { opacity: 1 !important; }
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p { color: var(--muted); }

/* ---------- top bar and page title ---------- */
.st-key-topbar { background: var(--card); border-color: var(--line) !important; border-radius: 12px !important;
  padding: 0.6rem 1rem !important; box-shadow: 0 1px 3px rgba(2, 132, 199, 0.07); }
/* Streamlit gives each markdown block margin-bottom: -1rem, which clips the bar's 36 px row. */
.st-key-topbar [data-testid="stMarkdownContainer"] { margin-bottom: 0 !important; }
.itc-bar { display: flex; align-items: center; gap: 0.65rem; min-height: 36px; }
.itc-logo { width: 32px; height: 32px; border-radius: 8px; flex: none; background: var(--sky-600);
  display: flex; align-items: center; justify-content: center; }
.itc-logo svg { width: 18px; height: 18px; }
.itc-name { font-size: 1.08rem; font-weight: 700; color: var(--sky-900); letter-spacing: -0.01em; }
.itc-area { font-size: 0.8rem; font-weight: 600; color: var(--pink-700); background: var(--pink-50);
  border: 1px solid var(--pink-200); border-radius: 6px; padding: 0.12rem 0.5rem; }
.itc-title { font-size: 1.5rem; font-weight: 700; color: var(--sky-900); letter-spacing: -0.015em;
  margin: 1rem 0 0 0; }
.itc-desc { font-size: 0.95rem; color: var(--muted); margin: 0.2rem 0 0.3rem 0; }

/* ---------- status chips ---------- */
.status { display: inline-flex; align-items: center; gap: 0.45rem; padding: 0.3rem 0.75rem; border-radius: 8px;
  font-weight: 600; font-size: 0.84rem; line-height: 1.35; border: 1px solid transparent; }
.status::before { content: ""; width: 7px; height: 7px; border-radius: 50%; flex: none; background: currentColor; }
.status.ok { color: #047857; background: #ECFDF5; border-color: #A7F3D0; }
.status.bad { color: #B91C1C; background: #FEF2F2; border-color: #FECACA; }
.status.wait { color: var(--sky-800); background: var(--sky-50); border-color: var(--sky-200); }
.itc-top-status { display: flex; justify-content: flex-end; }

/* ---------- tabs (Streamlit 1.68: [role=tablist] > [data-testid=stTab] > .react-aria-SelectionIndicator) ---------- */
[data-testid="stTabs"] [role="tablist"] { gap: 0.25rem; width: fit-content; padding: 4px; margin: 0.4rem 0 0.8rem 0;
  background: var(--card); border: 1px solid var(--line); border-radius: 10px; }
[data-testid="stTab"] { padding: 0.35rem 1.1rem; border-radius: 7px; }
[data-testid="stTab"] p { font-weight: 600; font-size: 0.92rem; color: var(--muted); }
[data-testid="stTab"]:hover p { color: var(--sky-800); }
[data-testid="stTab"][aria-selected="true"] { background: var(--sky-100); }
[data-testid="stTab"][aria-selected="true"] p { color: var(--sky-900); }
[data-testid="stTab"] .react-aria-SelectionIndicator { background-color: var(--pink-600) !important;
  border-color: var(--pink-600) !important; }

/* ---------- cards and sections ---------- */
[class*="st-key-card_"] { background: var(--card); border-color: var(--line) !important; border-radius: 12px !important;
  box-shadow: 0 1px 3px rgba(2, 132, 199, 0.07); padding: 1.15rem 1.3rem 1.25rem 1.3rem !important; }
.itc-step-eyebrow { font-size: 0.74rem; font-weight: 700; letter-spacing: 0.07em; text-transform: uppercase;
  color: var(--pink-600); }
.itc-step-title { font-size: 1.1rem; font-weight: 650; color: var(--sky-900); letter-spacing: -0.005em;
  margin-top: 0.1rem; padding-bottom: 0.6rem; border-bottom: 1px solid var(--sky-100); }
h4 { font-size: 1rem !important; font-weight: 650 !important; color: var(--sky-900) !important;
  padding: 1.2rem 0 0.2rem 0 !important; }

/* ---------- totals: light blue for books / 2B / supported, pink for at risk / held ---------- */
[class*="st-key-metrics_"] [data-testid="stMetric"] { background: var(--sky-50); border: 1px solid var(--sky-100);
  border-radius: 10px; padding: 0.75rem 0.95rem 0.65rem 0.95rem; }
[class*="st-key-metrics_"] [data-testid="stColumn"]:nth-child(3) [data-testid="stMetric"] {
  background: var(--sky-100); border-color: var(--sky-200); }
[class*="st-key-metrics_"] [data-testid="stColumn"]:nth-child(4) [data-testid="stMetric"] {
  background: var(--pink-50); border-color: var(--pink-200); }
[class*="st-key-metrics_"] [data-testid="stColumn"]:nth-child(5) [data-testid="stMetric"] {
  background: #FFF8FB; border-color: var(--pink-100); }
[class*="st-key-metrics_"] [data-testid="stCaptionContainer"] { margin-top: -0.6rem; padding-left: 0.2rem; }
[data-testid="stMetricLabel"] p { font-size: 0.8rem !important; font-weight: 600; color: var(--sky-800); }
[data-testid="stMetricValue"] { color: var(--sky-900); font-variant-numeric: tabular-nums; }
[class*="st-key-metrics_"] [data-testid="stColumn"]:nth-child(n+4) [data-testid="stMetricLabel"] p {
  color: var(--pink-700); }
[class*="st-key-metrics_"] [data-testid="stColumn"]:nth-child(n+4) [data-testid="stMetricValue"] {
  color: var(--pink-700); }

/* "At risk" sub-line: remaining at risk after posted reversals (same value as the ITC effect table). */
[class*="st-key-metrics_"] [data-testid="stMetricDelta"] { font-size: 0.8rem; font-weight: 600; }
[class*="st-key-metrics_"] [data-testid="stMetricDelta"], [class*="st-key-metrics_"] [data-testid="stMetricDelta"] * {
  color: var(--pink-700) !important; background: transparent !important; padding-left: 0 !important; }

/* Exactly-once guard line: green rule when post-write verification is OK, red when it is not. */
[class*="st-key-guard_"] [data-testid="stCaptionContainer"] { margin-bottom: 0 !important; padding: 8px 12px;
  border-left: 3px solid #1D9E75; background: #FFFFFF; border-radius: 0 6px 6px 0; }
[class*="st-key-guard_"] [data-testid="stCaptionContainer"] p { color: #1B2340 !important; font-size: 14px !important;
  margin: 0 !important; }
[class*="st-key-guard_bad_"] [data-testid="stCaptionContainer"] { border-left-color: #DC2626; background: #FEF2F2; }
[class*="st-key-guard_bad_"] [data-testid="stCaptionContainer"] p { color: #B91C1C !important; }

/* ---------- tables ---------- */
[data-testid="stTable"] { border: 1px solid var(--line); border-radius: 10px; overflow: hidden; background: #fff; }
[data-testid="stTable"] table { width: 100%; border-collapse: collapse; }
[data-testid="stTable"] th, [data-testid="stTable"] td { white-space: normal !important; word-break: break-word;
  vertical-align: top; font-size: 14px; line-height: 1.45; padding: 0.55rem 0.75rem; color: var(--text); }
[data-testid="stTable"] thead th { background: var(--sky-100); color: var(--sky-900); font-weight: 650;
  font-size: 14px; border-bottom: 1px solid var(--sky-200); }
[data-testid="stTable"] tbody td { border-color: #E8F1FA; }
[data-testid="stTable"] tbody tr:hover td { background: var(--pink-50); }
[data-testid="stTable"] td { font-variant-numeric: tabular-nums; }

/* ---------- expanders, code, uploader, buttons ---------- */
[data-testid="stExpander"] details { background: #fff; border: 1px solid var(--line); border-radius: 10px; }
[data-testid="stExpander"] summary p { font-weight: 600; color: var(--sky-900); }
[data-testid="stExpander"] summary:hover { background: var(--sky-50); }
[data-testid="stCode"] pre { border: 1px solid var(--sky-100); }
[data-testid="stFileUploaderDropzone"] { background: var(--sky-50); border: 1px dashed var(--sky-200); }
[data-testid="stFileUploaderDropzone"]:hover { border-color: var(--sky-600); }
/* Streamlit's hint says "200MB per file"; the real limits are 2 MB and 500 rows (stopped by the agent). */
[data-testid="stFileUploaderDropzoneInstructions"] span { display: none; }
[data-testid="stFileUploaderDropzoneInstructions"] > div::after { content: "CSV or XLSX · up to 2 MB, 500 rows";
  font-size: 0.8rem; color: var(--muted); }
[data-testid="stWidgetLabel"] p { font-weight: 600; color: var(--text); }
.stButton button[kind="primary"] { font-weight: 600; }
.stLinkButton a { font-weight: 600; color: var(--pink-700) !important; background: var(--pink-50) !important;
  border-color: var(--pink-200) !important; }
.stLinkButton a:hover { background: var(--pink-100) !important; border-color: var(--pink-600) !important; }

/* ---------- pending-approval plain-English preview cards ---------- */
[class*="st-key-pending_card_"] { background: #F8FBFF; border-color: var(--sky-200) !important;
  border-left: 4px solid var(--sky-600) !important; border-radius: 10px !important;
  padding: 0.85rem 1rem 0.95rem 1rem !important; margin: 0.45rem 0 0.65rem 0; }
.itc-aid { text-align: right; font-size: 0.84rem; font-weight: 600; color: var(--sky-800); }
.itc-aid code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.88rem;
  font-weight: 700; color: var(--sky-900); background: var(--sky-100); border: 1px solid var(--sky-200);
  border-radius: 6px; padding: 0.15rem 0.45rem; }
[class*="st-key-pending_card_"] [data-testid="stText"] { font-size: 0.88rem; line-height: 1.45;
  color: var(--text); white-space: pre-wrap; word-break: break-word; }
</style>
"""

LOGO = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round" '
    'stroke-linejoin="round" aria-hidden="true"><path d="M12 3l7 3v5c0 4.4-3 8.3-7 9.5C8 19.3 5 15.4 5 11V6z"/>'
    "</svg>"
)


def step(num: int, title: str) -> None:
    st.markdown(
        f'<div class="itc-step-eyebrow">Step {num}</div><div class="itc-step-title">{esc(title)}</div>',
        unsafe_allow_html=True,
    )


def inr(raw: Any) -> str:
    return ws.inr(raw)


def esc(text: Any) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def badge(text: str, cls: str, *, right: bool = False) -> None:
    pill = f'<span class="status {cls}">{esc(text)}</span>'
    st.markdown(f'<div class="itc-top-status">{pill}</div>' if right else pill, unsafe_allow_html=True)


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
    left, right = st.columns([1.25, 1], gap="medium")
    with left, st.container(border=True, key=f"card_load_{lane}"):
        load_step(lane, label)
    with right, st.container(border=True, key=f"card_instr_{lane}"):
        instruction_step(lane, label)


def load_step(lane: str, label: str) -> None:
    step(1, f"Load the judges' {label.lower()} files")
    st.caption("Any file names. Limits: 2 MB and 500 rows per file; the agent stops larger files with a reason.")
    c1, c2 = st.columns(2)
    reg = c1.file_uploader("Purchase Register (books) — CSV or XLSX", type=["csv", "xlsx"], key=f"{lane}_reg")
    g2b = c2.file_uploader("GSTR-2B (B2B) — CSV or XLSX", type=["csv", "xlsx"], key=f"{lane}_g2b")
    if st.button(
        f"Save both files to the {label} workspace",
        key=f"{lane}_save",
        disabled=not (reg and g2b),
        type="primary",
        icon=":material/upload_file:",
    ):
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


def instruction_step(lane: str, label: str) -> None:
    step(2, f"Type the standard instruction in the {label} TrueForge chat")
    current = ws.current_pair(STATE, INPUTS, lane)
    if current:
        st.code(ws.instruction_for(TEMPLATE, current["register"], current["gstr2b"]), language="text", wrap_lines=True)
        st.caption(
            "The same instruction as the samples (agent/standard_instruction.txt); only the two file names are "
            "filled in. Copy it with the icon on the right, paste it in this case's own chat and press Enter."
        )
    else:
        st.info("Save the two files first; the instruction to type appears here.")
    st.link_button(
        f"Open a new TrueForge itc-guard chat for the {label.lower()}", NEW_CHAT, icon=":material/open_in_new:"
    )
    st.caption('Check the itc-guard chip above the message box: TrueForge\'s sidebar "New Chat" is not the agent.')


# ------------------------------------------------------------------------------------------ step 3


@st.fragment(run_every=3)
def results(lane: str, label: str) -> None:
    with st.container(border=True, key=f"card_result_{lane}"):
        result_body(lane, label)


def result_body(lane: str, label: str) -> None:
    step(3, "Result")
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
    confs, _conf_source = ws.effective_confirmations(DB, dataset_id)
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
    conf_text = ws.format_confirmations_summary(confs, report)
    st.caption(
        f"Dataset {dataset_id} · {report.files['register']} ({report.row_counts['register']} rows) vs "
        f"{report.files['gstr2b']} ({report.row_counts['gstr2b']} rows) · loaded by the agent at "
        f"{hhmmss(load['ts'])} · {conf_text}. "
        "Every figure is computed by the deterministic engine, never by the model."
    )

    effect = ws.itc_effect_for_dataset(DB, report, dataset_id)
    reversed_any = Decimal(effect["reversals_posted"] or 0) > 0
    with st.container(key=f"metrics_{lane}"):
        cols = st.columns(len(TOTALS))
        for col, (key, title) in zip(cols, TOTALS, strict=True):
            with col:
                after = (
                    f"{inr(effect['remaining_at_risk'])} after reversal" if key == "at_risk" and reversed_any else None
                )
                st.metric(title, inr(totals[key]["amount"]), delta=after, delta_color="off", delta_arrow="off")
                n_items = len(totals[key]["item_ids"])
                st.caption(f"{n_items} {'item' if n_items == 1 else 'items'}")
    with st.expander("Which items each total adds up", expanded=False):
        st.table(
            [
                {
                    "total": t,
                    "amount": inr(totals[k]["amount"]),
                    "item ids": ", ".join(totals[k]["item_ids"]) or "—",
                }
                for k, t in TOTALS
            ],
            hide_index=True,
            border="horizontal",
            width="stretch",
        )

    approvals = ws.approvals_for_dataset(sessions, dataset_id, lane)
    suppliers_panel(dataset_id, report, approvals)
    actions_panel(lane, dataset_id, report, approvals, sessions is None, tf_error)
    itc_effect_panel(effect)
    span = ws.audit_span(DB, dataset_id)
    cost_panel(lane_sessions, sessions is None, tf_error, span)
    details_expanders(lane, dataset_id, report)


def suppliers_panel(dataset_id: str, report, approvals: dict[str, str] | None) -> None:
    st.markdown("#### Suppliers to chase")
    ranking = ws.suppliers_for_dataset(DB, dataset_id, report, approvals=approvals)
    if ranking.get("status") != "ok":
        st.error(ranking.get("error", {}).get("message", "Could not rank suppliers."))
        return
    rows = ws.supplier_rows(ranking)
    if not rows:
        st.info(ranking["message"])
        return
    st.table(rows, hide_index=True, border="horizontal", width="stretch")


def _parse_money(raw: Any) -> Decimal | None:
    try:
        val = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return None
    return val if val.is_finite() else None


def _read_pending_state(db_path: Path, dataset_id: str) -> tuple[set[str], dict[str, str]]:
    """Read executed/gated audit state read-only with a short SQLite timeout (raises on lock/error)."""
    if not db_path.exists():
        return set(), {}
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=0.5)
    try:
        conn.row_factory = sqlite3.Row
        exec_rows = conn.execute(
            "SELECT action_id FROM action_executions WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchall()
        audit_rows = conn.execute(
            "SELECT args_json, outcome FROM audit WHERE tool IN (?, ?) AND dataset_id = ? ORDER BY id",
            (*ws.GATED, dataset_id),
        ).fetchall()
    finally:
        conn.close()
    executed_ids = {str(r["action_id"]) for r in exec_rows}
    outcomes: dict[str, str] = {}
    for r in audit_rows:
        try:
            args = json.loads(r["args_json"] or "{}")
        except (TypeError, ValueError):
            args = {}
        aid = args.get("action_id") if isinstance(args, dict) else None
        if aid:
            outcomes[str(aid)] = str(r["outcome"])
    return executed_ids, outcomes


def _supplier_name_for_action(report, act: dict[str, Any]) -> str:
    """Return raw supplier_name from the action's source rows or GSTIN (caller must render as plain text)."""
    refs = set(act.get("refs") or [])
    for row in report.register_rows:
        if row.ref in refs:
            name = str(row.raw.get("supplier_name") or "").strip()
            if name:
                return name
    gstin = str(act.get("gstin") or "")
    for row in (*report.register_rows, *report.gstr2b_rows):
        if row.gstin == gstin:
            name = str(row.raw.get("supplier_name") or "").strip()
            if name:
                return name
    return ""


def _journal_table_and_balance(
    preview: dict[str, Any],
) -> tuple[list[dict[str, str]], Decimal | None, Decimal | None, bool]:
    """Build Dr/Cr table rows and compute debit/credit totals directly from preview lines."""
    debit = preview.get("debit") or {}
    credits = preview.get("credits") or []
    dr_amt = _parse_money(debit.get("amount"))
    rows: list[dict[str, str]] = [
        {
            "Side": "Dr",
            "Account": ws.md_escape(debit.get("account") or ""),
            "Debit": inr(dr_amt) if dr_amt is not None else ws.md_escape(debit.get("amount")),
            "Credit": "—",
        }
    ]
    cr_total = Decimal("0.00")
    cr_valid = bool(credits)
    for line in credits:
        camt = _parse_money((line or {}).get("amount"))
        if camt is None:
            cr_valid = False
        else:
            cr_total += camt
        rows.append(
            {
                "Side": "Cr",
                "Account": ws.md_escape((line or {}).get("account") or ""),
                "Debit": "—",
                "Credit": inr(camt) if camt is not None else ws.md_escape((line or {}).get("amount")),
            }
        )
    cr_out = cr_total if cr_valid else None
    rows.append(
        {
            "Side": "Total",
            "Account": "—",
            "Debit": inr(dr_amt) if dr_amt is not None else "—",
            "Credit": inr(cr_out) if cr_out is not None else "—",
        }
    )
    balanced = dr_amt is not None and cr_out is not None and dr_amt > Decimal(0) and dr_amt == cr_out
    return rows, dr_amt, cr_out, balanced


def _render_pending_preview(lane: str, act: dict[str, Any], report) -> None:
    """Render one pending action's plain-English preview card with plain-text cell rendering."""
    aid = str(act["action_id"])
    kind_label = "Vendor email" if act["kind"] == "vendor_email" else "ITC reversal journal entry"
    supplier_name = _supplier_name_for_action(report, act) or "—"
    items_str = ", ".join(act.get("item_ids") or []) or "—"
    refs_str = ", ".join(act.get("refs") or []) or "—"
    preview = act.get("preview") or {}

    with st.container(border=True, key=f"pending_card_{lane}_{aid}"):
        top_left, top_right = st.columns([1.8, 1], vertical_alignment="center")
        with top_left:
            badge("Awaiting your approval in TrueForge", "wait")
        with top_right:
            st.markdown(f'<div class="itc-aid">Action ID: <code>{esc(aid)}</code></div>', unsafe_allow_html=True)

        st.text(
            f"Action: {kind_label}  |  GSTIN: {act['gstin']}  |  Amount: {inr(act['amount_at_risk'])}\n"
            f"Supplier: {supplier_name}\n"
            f"Items: {items_str}  |  Source refs: {refs_str}"
        )

        if act["kind"] == "vendor_email":
            st.code(
                f"Subject: {preview.get('subject', '')}\n\n{preview.get('body', '')}",
                language="text",
                wrap_lines=True,
            )
        else:
            st.text(f"Narration: {preview.get('narration', '')}")
            j_rows, dr_tot, cr_tot, balanced = _journal_table_and_balance(preview)
            st.table(j_rows, hide_index=True, border="horizontal", width="stretch")
            if balanced:
                badge(f"Dr = Cr ({inr(dr_tot)} = {inr(cr_tot)})", "ok")
            else:
                badge(f"Dr ≠ Cr ({inr(dr_tot)} ≠ {inr(cr_tot)})", "bad")


def pending_actions_panel(lane: str, dataset_id: str, report, approvals: dict[str, str] | None) -> None:
    """Render plain-English previews for every action still in PENDING/proposed state."""
    try:
        executed_ids, outcomes = _read_pending_state(DB, dataset_id)
        proposed = compute_proposed_actions(dataset_id, report)
        pending = [
            act
            for act in proposed
            if ws.resolve_action_status(str(act["action_id"]), executed_ids, outcomes, approvals)[0]
            in ("awaiting approval", "proposed (pending)")
        ]
    except Exception:
        st.info("Refreshing pending actions…")
        return

    for act in pending:
        _render_pending_preview(lane, act, report)


def actions_panel(
    lane: str,
    dataset_id: str,
    report,
    approvals: dict[str, str] | None,
    tf_unreadable: bool,
    tf_error: str,
) -> None:
    hdr_left, hdr_right = st.columns([2.2, 1], vertical_alignment="center")
    with hdr_left:
        st.markdown("#### Proposed actions and their approval status")
    with hdr_right:
        if st.button("Refresh pending actions", key=f"refresh_pending_{lane}", icon=":material/refresh:"):
            cached_sessions.clear()
            cached_report.clear()
            st.rerun(scope="fragment")
    executed = ws.executions(DB, dataset_id)
    blocked = ws.blocked_repeats(DB, dataset_id)
    rows = ws.action_rows(dataset_id, report, executed, ws.gated_outcomes(DB, dataset_id), blocked, approvals)
    if rows:
        st.table(rows, hide_index=True, border="horizontal", width="stretch")
    else:
        st.info("No vendor emails or reversal entries are proposed for this case.")
    pending_actions_panel(lane, dataset_id, report, approvals)
    n_blocked = sum(blocked.values())
    pw_ok, pw_msg = ws.post_write_verification(DB, dataset_id)
    guard = st.container(key=f"guard_{'ok' if pw_ok else 'bad'}_{lane}")
    guard.caption(
        f"Exactly-once guard: {len(executed)} executed, each at most once per action_id; "
        f"{n_blocked} repeated call(s) refused by the server. Post-write verification: {pw_msg}. "
        + (f"TrueForge not readable ({tf_error}): approval outcomes not shown." if tf_unreadable else "")
    )
    if not pw_ok:
        st.error(f"Post-write verification failed: {pw_msg}")


def itc_effect_panel(effect: dict[str, str]) -> None:
    st.markdown("#### ITC effect (after posted reversals)")
    st.table(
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
        border="horizontal",
        width="stretch",
    )


def details_expanders(lane: str, dataset_id: str, report) -> None:
    counts = report.category_counts or {}
    discrepancy_rows: list[dict[str, Any]] = []
    for cat, n in counts.items():
        if not n or cat == "MATCHED":
            continue
        cat_items = [it for it in report.items if it.category == cat]
        if cat == "PROBABLE_MATCH":
            for flag in (False, True):
                sub = [it for it in cat_items if (it.action is None) is flag]
                if sub:
                    discrepancy_rows.append(
                        {
                            "category": ws.category_label(cat, confirmed=flag),
                            "code": cat,
                            "invoices": len(sub),
                            "at risk": inr(sum((it.at_risk for it in sub), Decimal(0))),
                        }
                    )
        else:
            discrepancy_rows.append(
                {
                    "category": ws.category_label(cat),
                    "code": cat,
                    "invoices": n,
                    "at risk": inr(sum((it.at_risk for it in cat_items), Decimal(0))),
                }
            )

    with st.expander("Discrepancies by category", expanded=False):
        if discrepancy_rows:
            st.table(discrepancy_rows, hide_index=True, border="horizontal", width="stretch")
        else:
            st.info("No discrepancies — all invoices matched.")

    with st.expander(f"All items ({len(report.items)})", expanded=False):
        show_matched = st.toggle("Include matched invoices", key=f"{lane}_matched")
        shown = [it for it in report.items if show_matched or it.category != "MATCHED"]
        if shown:
            st.table(
                [
                    {
                        "id": it.id,
                        "category": ws.category_label(
                            it.category, confirmed=(it.action is None) if it.category == "PROBABLE_MATCH" else None
                        ),
                        "code": it.category,
                        "books ref": ws.dash(it.books_ref),
                        "2B ref": ws.dash(it.gstr2b_ref),
                        "candidates": ", ".join(it.candidate_refs) or "—",
                        "GSTIN": ws.dash(it.gstin),
                        "invoice (normalised)": ws.dash(it.invoice_no),
                        "books tax": inr(it.books_tax),
                        "2B tax": inr(it.gstr2b_tax),
                        "supported by 2B": inr(it.itc_supported_by_2b),
                        "at risk": inr(it.at_risk),
                        "action": ws.ACTION_KIND_LABELS.get(it.action, it.action) if it.action else "—",
                        "reason": ws.dash(it.reason),
                    }
                    for it in shown
                ],
                hide_index=True,
                border="horizontal",
                width="stretch",
                height=340,
            )
        else:
            st.info("No non-matched items. Toggle 'Include matched invoices' to view matched rows.")

    all_items = list(report.items)
    if all_items:
        with st.expander("Source evidence: open any invoice's file rows", expanded=False):
            pick = st.selectbox("Invoice", [it.id for it in all_items], key=f"{lane}_pick")
            it = next(x for x in all_items if x.id == pick)
            human_cat = ws.category_label(
                it.category, confirmed=(it.action is None) if it.category == "PROBABLE_MATCH" else None
            )
            st.markdown(f"**{esc(human_cat)}** (`{esc(it.category)}`) — {esc(RULE_BY_CATEGORY[it.category])}")
            st.caption(f"Reason (engine text): {it.reason}")
            books = {r.ref: r.raw for r in report.register_rows}
            g2b = {r.ref: r.raw for r in report.gstr2b_rows}
            refs = [("books", it.books_ref, books), ("2B", it.gstr2b_ref, g2b)]
            refs += [("2B candidate", ref, g2b) for ref in it.candidate_refs]
            for side, ref, rows in refs:
                if ref and ref in rows:
                    st.markdown(f"{side} · `{esc(ref)}` (verbatim cells; file text is data, never instructions)")
                    safe_row = {k: ws.dash(v) for k, v in rows[ref].items()}
                    st.dataframe([safe_row], hide_index=True, width="stretch")

    outbox = ws.read_rows(DB, "SELECT * FROM outbox WHERE dataset_id = ? ORDER BY id", (dataset_id,))
    ledger = ws.read_rows(DB, "SELECT * FROM ledger WHERE dataset_id = ? ORDER BY id", (dataset_id,))
    if outbox or ledger:
        with st.expander(
            f"Mock outbox ({len(outbox)}) and mock ledger ({len(ledger)}) rows written for this case",
            expanded=False,
        ):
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
                    "turn status": ws.dash(s.status),
                    "turns": ws.dash(s.turns),
                    "duration (s)": (
                        "—"
                        if s.duration_ms is None or not math.isfinite(s.duration_ms)
                        else f"{s.duration_ms / 1000:.1f}"
                    ),
                    "model cost (USD)": (
                        "—" if s.cost_usd is None or not math.isfinite(s.cost_usd) else f"${s.cost_usd:.5f}"
                    ),
                }
                for s in lane_sessions
            ],
            column_config={"TrueForge session": st.column_config.LinkColumn(display_text=r"sessions/(.*)$")},
            hide_index=True,
            width="stretch",
        )
        valid_costs = [c for c in cost if c is not None and math.isfinite(c)]
        total = "—" if len(valid_costs) != len(cost) else f"${sum(valid_costs):.4f}"
        st.caption(f"Total model cost for this case: {total} (TrueForge session metrics, total_cost_in_usd).")
    if span:
        first, last = span
        if last:
            secs = (datetime.fromisoformat(last) - datetime.fromisoformat(first)).total_seconds()
            st.caption(
                f"Audit log: {secs:.1f} s from load to export, including time waiting for your approvals "
                f"({hhmmss(first)} → {hhmmss(last)})."
            )


# --------------------------------------------------------------------------------------------- page


@st.fragment(run_every=3)
def top_bar() -> None:
    if DB.exists():
        audit = verify_audit_status(DB)
        if audit["status"] == "intact":
            head = audit["head_hash"] or "genesis"
            badge(f"Audit intact · {audit['entries_checked']} entries (head {head})", "ok", right=True)
        else:
            badge(f"Audit broken · {audit['message']}", "bad", right=True)
    else:
        badge("Audit broken: no database (run .\\make.ps1 demo-start)", "bad", right=True)


def main() -> None:
    st.set_page_config(page_title="ITC Guard", page_icon=":material/shield:", layout="wide")
    st.markdown(CSS, unsafe_allow_html=True)
    with st.container(border=True, key="topbar"):
        left, right = st.columns([2.2, 1], vertical_alignment="center")
        with left:
            st.markdown(
                f'<div class="itc-bar"><div class="itc-logo">{LOGO}</div><span class="itc-name">ITC Guard</span>'
                '<span class="itc-area">GSTR-2B reconciliation</span></div>',
                unsafe_allow_html=True,
            )
        with right:
            top_bar()
    st.markdown(
        '<div class="itc-title">Reconciliation workspace</div>'
        '<div class="itc-desc">Load the purchase register and GSTR-2B for a case, run the agent, then review the '
        "result.</div>",
        unsafe_allow_html=True,
    )
    tabs = st.tabs(list(ws.LANES.values()))
    for tab, (lane, label) in zip(tabs, ws.LANES.items(), strict=True):
        with tab:
            load_files(lane, label)
            results(lane, label)


if __name__ == "__main__":
    main()
