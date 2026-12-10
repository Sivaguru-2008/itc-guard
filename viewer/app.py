"""ITC Guard — back office: read-only projector view of the mock outbox, ledger and exactly-once guard.

Launch with:  .\\make.ps1 viewer   (or: streamlit run viewer/app.py; .\\make.ps1 demo-reset restarts it)

Read-only by construction: SQLite is opened with ``mode=ro`` and the page has no write controls.
Laid out for a 1280x720 projector (wide layout, large type). Refreshes every 2 s (st.fragment run_every).
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import streamlit as st

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from itc_guard.audit import verify_chain  # noqa: E402
from itc_guard.report import REPORT_DISCLAIMER  # noqa: E402

DEFAULT_DB = Path(os.environ.get("ITC_DB_PATH", REPO / "outputs" / "itc.db"))
GATED = ("send_vendor_email", "post_journal_entry")
LANES = ("judge_a", "judge_b")
LATEST = "Latest dataset (auto)"
ALL = "All datasets"

CSS = """
<style>
html, body, [class*="css"] { font-size: 18px; }
.block-container { padding-top: 2.6rem; padding-bottom: 0.5rem;
  padding-left: 1.5rem; padding-right: 1.5rem; max-width: 100%; }
h1 { font-size: 1.9rem !important; padding: 0 0 0.2rem 0 !important; }
h3 { font-size: 1.35rem !important; padding-top: 0.2rem !important; }
.status { padding: 0.45rem 0.9rem; border-radius: 6px; font-weight: 700; font-size: 1.15rem; color: #fff; }
.status.ok { background: #1b7f3b; }
.status.bad { background: #b3261e; }
.line { font-size: 1.05rem; line-height: 1.5; padding: 0.35rem 0; border-bottom: 1px solid rgba(128,128,128,0.25); }
.mono { font-family: Consolas, "Courier New", monospace; }
.muted { opacity: 0.75; font-size: 0.95rem; }
.amount { font-weight: 700; white-space: nowrap; }
[data-testid="stExpander"] summary p { font-size: 1.02rem; }
</style>
"""


def read_rows(db_path: Path, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    """Open SQLite strictly read-only (URI mode=ro) and return rows as dicts; [] if unavailable."""
    if not db_path.exists():
        return []
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        try:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(query, params).fetchall()]
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def hhmmss(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return str(ts)


def inr(raw: Any) -> str:
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return f"₹{raw}"
    whole, frac = f"{value:.2f}".split(".")
    sign = "-" if whole.startswith("-") else ""
    whole = whole.lstrip("-")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return f"₹{sign}{','.join([*groups, tail]) if groups else tail}.{frac}"


def esc(text: Any) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def datasets(db_path: Path) -> list[dict[str, Any]]:
    """Datasets newest first, each with the input lane (judge_a / judge_b / inputs) it was loaded from."""
    rows = read_rows(db_path, "SELECT dataset_id, register_file, gstr2b_file, created_at FROM datasets")
    loads = read_rows(
        db_path, "SELECT dataset_id, args_json FROM audit WHERE tool = 'load_month' AND outcome = 'ok' ORDER BY id"
    )
    lane_of: dict[str, tuple[str, str]] = {}
    for row in loads:
        try:
            parts = Path(json.loads(row["args_json"]).get("register_file", "")).parts
        except (TypeError, ValueError):
            continue
        lane = parts[0] if len(parts) > 1 and parts[0] in LANES else "inputs"
        folder = parts[1] if lane in LANES and len(parts) > 2 else ""
        lane_of[row["dataset_id"]] = (lane, folder)
    for row in rows:
        row["lane"], row["folder"] = lane_of.get(row["dataset_id"], ("inputs", ""))
    return sorted(rows, key=lambda r: r["created_at"], reverse=True)


def dataset_label(d: dict[str, Any]) -> str:
    where = f"{d['lane']}/{d['folder']}" if d["folder"] else d["lane"]
    return f"{where} · {d['register_file']} vs {d['gstr2b_file']} · {hhmmss(d['created_at'])} · {d['dataset_id'][:8]}"


def status_bar(db_path: Path) -> None:
    ok, rows, msg = verify_chain(db_path)
    if ok:
        text, cls = f"Audit chain: OK ({rows} rows)", "ok"
    elif msg.startswith("BROKEN at row"):
        text, cls = msg.split(":", 1)[0], "bad"
    else:
        text, cls = f"Audit chain: {msg}", "bad"
    st.markdown(f'<div class="status {cls}">{esc(text)}</div>', unsafe_allow_html=True)


def emails_panel(outbox: list[dict[str, Any]]) -> None:
    st.subheader(f"Emails sent ({len(outbox)})")
    if not outbox:
        st.info("No vendor emails sent yet.")
        return
    for i, r in enumerate(outbox):
        label = f"{hhmmss(r['created_at'])} · {r['gstin']} · {r['subject']} · {inr(r['amount_at_risk'])} at risk"
        with st.expander(label, expanded=i == 0):
            st.markdown(f'<div class="muted">To: <span class="mono">{esc(r["recipient"])}</span></div>', True)
            st.code(r["body"], language="text", wrap_lines=True)


def ledger_panel(ledger: list[dict[str, Any]]) -> None:
    st.subheader(f"Ledger entries ({len(ledger)})")
    if not ledger:
        st.info("No journal entries posted yet.")
        return
    for r in ledger:
        try:
            credits = json.loads(r.get("credits_json") or "[]")
        except ValueError:
            credits = []
        lines = [f"Dr {esc(r.get('debit_account') or 'ITC Reversal A/c')} {inr(r['amount'])}"]
        lines += [f"&nbsp;&nbsp;&nbsp;Cr {esc(c.get('account', ''))} {inr(c.get('amount', ''))}" for c in credits]
        st.markdown(
            f'<div class="line"><b>{hhmmss(r["created_at"])}</b> · {esc(r["narration"])} · '
            f'<span class="amount">{inr(r["amount"])}</span><br>'
            f'<span class="mono">{"<br>".join(lines)}</span></div>',
            unsafe_allow_html=True,
        )


def guard_panel(executions: list[dict[str, Any]], blocked: Counter) -> None:
    st.subheader("Exactly-once guard")
    if not executions:
        st.info("No gated actions executed yet.")
        return
    for r in executions:
        n = blocked.get(r["action_id"], 0)
        kind = "email" if r["kind"] == "vendor_email" else "journal entry"
        st.markdown(
            f'<div class="line"><span class="mono">{esc(r["action_id"])}</span> · {kind} · '
            f"executed once ({hhmmss(r['created_at'])}), repeats blocked ×{n}</div>",
            unsafe_allow_html=True,
        )


def blocked_repeats(db_path: Path, dataset_ids: set[str] | None) -> Counter:
    """Gated calls the server refused because that action_id had already run (audit outcome already_executed)."""
    rows = read_rows(
        db_path,
        "SELECT dataset_id, args_json FROM audit WHERE tool IN (?, ?) AND outcome = 'already_executed'",
        GATED,
    )
    counts: Counter = Counter()
    for row in rows:
        if dataset_ids is not None and row["dataset_id"] not in dataset_ids:
            continue
        try:
            counts[json.loads(row["args_json"]).get("action_id")] += 1
        except (TypeError, ValueError):
            continue
    return counts


def render(db_path: Path) -> None:
    if not db_path.exists():
        st.warning(f"No database at {db_path}. Run .\\make.ps1 demo-reset.")
        return
    ds = datasets(db_path)
    options = [LATEST, *(dataset_label(d) for d in ds), ALL]
    top_left, top_right = st.columns([1, 1.25], vertical_alignment="bottom")
    with top_left:
        status_bar(db_path)
    with top_right:
        choice = st.selectbox("Dataset", options, index=0, key="dataset_choice", label_visibility="collapsed")
    if choice == ALL:
        chosen = None
    elif choice == LATEST:
        chosen = ds[0]["dataset_id"] if ds else ""
    else:
        chosen = ds[options.index(choice) - 1]["dataset_id"]
    where, params = ("WHERE dataset_id = ?", (chosen,)) if chosen is not None else ("", ())
    if choice == LATEST and ds:
        st.caption("Showing " + dataset_label(ds[0]))

    outbox = read_rows(db_path, f"SELECT * FROM outbox {where} ORDER BY id DESC", params)
    ledger = read_rows(db_path, f"SELECT * FROM ledger {where} ORDER BY id DESC", params)
    executions = read_rows(db_path, f"SELECT * FROM action_executions {where} ORDER BY created_at DESC", params)
    blocked = blocked_repeats(db_path, None if chosen is None else {chosen})

    col_mail, col_ledger, col_guard = st.columns([1.35, 1.1, 0.9])
    with col_mail:
        emails_panel(outbox)
    with col_ledger:
        ledger_panel(ledger)
    with col_guard:
        guard_panel(executions, blocked)


def main() -> None:
    st.set_page_config(page_title="ITC Guard — back office", layout="wide")
    st.markdown(CSS, unsafe_allow_html=True)
    st.title("ITC Guard — back office")
    st.caption(f"{REPORT_DISCLAIMER} Read-only · refreshes every 2 s")

    @st.fragment(run_every=2)
    def live() -> None:
        render(DEFAULT_DB)

    live()


if __name__ == "__main__":
    main()
