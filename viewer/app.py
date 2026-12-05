"""Read-only Streamlit viewer for ITC Guard outbox, ledger, action_executions, and audit chain.

Launch with:  .\\make.ps1 viewer   (or: streamlit run viewer/app.py)
Auto-refreshes every 2 seconds using Streamlit's built-in fragment polling.
"""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

import streamlit as st

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from itc_guard.audit import verify_chain  # noqa: E402
from itc_guard.report import REPORT_DISCLAIMER  # noqa: E402

DEFAULT_DB = Path(os.environ.get("ITC_DB_PATH", REPO / "outputs" / "itc.db"))


def _read_table(db_path: Path, query: str) -> list[dict[str, Any]]:
    """Open SQLite in strict read-only URI mode and return rows as dicts."""
    if not db_path.exists():
        return []
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    try:
        with sqlite3.connect(uri, uri=True) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(query).fetchall()]
    except sqlite3.Error:
        return []


def render_dashboard(db_path: Path) -> None:
    st.caption(REPORT_DISCLAIMER)
    st.caption(f"Database (read-only): `{db_path}` · auto-refreshes every 2 s")

    if not db_path.exists():
        st.warning(f"Database not found at `{db_path}`. Run a case or `make test` first.")
        return

    ok, audit_count, audit_msg = verify_chain(db_path)
    if ok:
        st.success(f"Audit chain: {audit_msg}")
    else:
        st.error(f"Audit chain: {audit_msg}")

    outbox = _read_table(db_path, "SELECT * FROM outbox ORDER BY id DESC")
    ledger = _read_table(db_path, "SELECT * FROM ledger ORDER BY id DESC")
    executions = _read_table(db_path, "SELECT * FROM action_executions ORDER BY created_at DESC")
    audit_rows = _read_table(
        db_path,
        "SELECT id, ts, tool, outcome, dataset_id, substr(row_hash, 1, 12) AS hash_prefix "
        "FROM audit ORDER BY id DESC LIMIT 100",
    )

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Outbox emails", len(outbox))
    c2.metric("Ledger entries", len(ledger))
    c3.metric("Action executions", len(executions))
    c4.metric("Audit rows", audit_count)

    tab_outbox, tab_ledger, tab_exec, tab_audit = st.tabs(
        ["Outbox (Emails)", "Ledger (Reversals)", "Action Executions", "Audit Log"]
    )

    with tab_outbox:
        if not outbox:
            st.info("No vendor emails in outbox.")
        else:
            summary_rows = [
                {
                    "id": r["id"],
                    "dataset_id": r["dataset_id"],
                    "action_id": r["action_id"],
                    "gstin": r["gstin"],
                    "recipient": r["recipient"],
                    "amount_at_risk": r["amount_at_risk"],
                    "subject": r["subject"],
                    "created_at": r["created_at"],
                }
                for r in outbox
            ]
            st.dataframe(summary_rows, use_container_width=True)
            for r in outbox:
                with st.expander(f"#{r['id']} · {r['recipient']} · {r['subject']}"):
                    st.code(r["body"], language="text")

    with tab_ledger:
        if not ledger:
            st.info("No reversal journal entries in ledger.")
        else:
            st.dataframe(ledger, use_container_width=True)

    with tab_exec:
        if not executions:
            st.info("No action_executions recorded.")
        else:
            st.dataframe(executions, use_container_width=True)

    with tab_audit:
        if not audit_rows:
            st.info("No audit rows recorded.")
        else:
            st.dataframe(audit_rows, use_container_width=True)


def main() -> None:
    st.set_page_config(page_title="ITC Guard — Read-Only Viewer", layout="wide")
    st.title("ITC Guard — Outbox, Ledger & Audit Viewer")
    db_text = st.sidebar.text_input("SQLite DB path", value=str(DEFAULT_DB))
    db_path = Path(db_text)

    if hasattr(st, "fragment"):

        @st.fragment(run_every=2)
        def _live() -> None:
            render_dashboard(db_path)

        _live()
    else:
        render_dashboard(db_path)


if __name__ == "__main__":
    main()
