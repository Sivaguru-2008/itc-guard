"""Judge-view logic for viewer/app.py, kept free of Streamlit so tests/test_viewer.py can cover it.

What this module may do, and nothing more:
- write the two uploaded files into inputs/judge_a (normal case) or inputs/judge_b (hard case); earlier files
  in that workspace are moved to outputs/backups/<ts>/inputs/<lane> first, never deleted;
- read outputs/itc.db strictly read-only (SQLite URI mode=ro);
- re-run the deterministic engine (itc_guard.engine.run) on the bytes of a dataset **the agent already loaded**
  (a load_month audit row exists), with the confirmations the agent gave; the viewer never computes a result
  for files the agent has not loaded;
- read TrueForge sessions and events with GET requests (trueforge_sdk sessions.list / sessions.list_events,
  site-packages/trueforge_sdk/sessions/raw_client.py) to show approval outcomes, time and cost.

It never calls a model, never sends an approval, and never writes to the database.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import sqlite3
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from itc_guard.engine import run
from itc_guard.normalise import format_inr
from itc_guard.report import Report, build_supplier_ranking
from itc_guard.store import check_balanced_entry, compute_itc_effect, compute_proposed_actions, verify_post_write

LANES = {"judge_a": "Normal case", "judge_b": "Hard case"}
ALLOWED_SUFFIXES = (".csv", ".xlsx")
GATED = ("send_vendor_email", "post_journal_entry")
AGENT_NAME = "itc-guard"
_BAD_NAME = re.compile(r'[\x00-\x1f<>:"/\\|?*]')
_MD_ESCAPE = re.compile(r"([\\`*_\[\]()#+\-.!|<>])")

CATEGORY_LABELS: dict[str, str] = {
    "DUPLICATE_IN_BOOKS": "Duplicate in books",
    "TAX_HEAD_MISMATCH": "Tax type differs",
    "VALUE_MISMATCH": "Amount differs",
    "MISSING_IN_2B": "Not in GSTR-2B",
    "MISSING_IN_BOOKS": "Not in books",
    "PROBABLE_MATCH": "Probable match",
    "AMBIGUOUS_MATCH": "Ambiguous — asked you",
    "MATCHED": "Matched",
    "INVALID_ROW": "Invalid row",
}

ACTION_KIND_LABELS: dict[str, str] = {
    "vendor_email": "Email",
    "reversal_entry": "Reversal",
    "ask_user": "Ask user",
}


def inr(raw: Any) -> str:
    """Format an amount as ₹ with Indian grouping and 2 decimals using Decimal; '—' for None/NaN."""
    if raw is None or raw == "" or (isinstance(raw, float) and not math.isfinite(raw)):
        return "—"
    try:
        value = raw if isinstance(raw, Decimal) else Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return str(raw)
    if not value.is_finite():
        return "—"
    return format_inr(value)


def dash(raw: Any) -> str:
    """Display '—' for None, empty string, or NaN/Inf."""
    if raw is None or raw == "" or (isinstance(raw, float) and not math.isfinite(raw)):
        return "—"
    if isinstance(raw, Decimal) and not raw.is_finite():
        return "—"
    return str(raw)


def md_escape(raw: Any) -> str:
    """Escape Markdown metacharacters before placing untrusted file text in st.table."""
    return _MD_ESCAPE.sub(r"\\\1", dash(raw))


def category_label(category: str, *, confirmed: bool | None = None) -> str:
    """Map an internal category code to its human label via CATEGORY_LABELS."""
    if category == "PROBABLE_MATCH":
        if confirmed is True:
            return "Probable match (confirmed by you)"
        if confirmed is False:
            return "Probable match (awaiting you)"
    return CATEGORY_LABELS.get(category, category)


def format_confirmations_summary(confs: list[dict[str, str]], report: Report) -> str:
    """Human-readable confirmation status naming the confirmed/rejected item ids."""
    if not confs:
        held = report.totals.held_pending_confirmation.item_ids if report.totals else []
        if held:
            noun = "match" if len(held) == 1 else "matches"
            return f"awaiting confirmation on {len(held)} {noun} ({', '.join(held)})"
        return "no confirmations needed"
    items_by_id = {it.id: it for it in report.items}
    confirmed = [str(c.get("item_id", "")) for c in confs if str(c.get("choice", "")).lower() != "none"]
    rejected = [str(c.get("item_id", "")) for c in confs if str(c.get("choice", "")).lower() == "none"]
    parts: list[str] = []
    if confirmed:
        cats = {items_by_id[iid].category for iid in confirmed if iid in items_by_id}
        if cats == {"PROBABLE_MATCH"}:
            noun = "probable match" if len(confirmed) == 1 else "probable matches"
        elif cats == {"AMBIGUOUS_MATCH"}:
            noun = "ambiguous match" if len(confirmed) == 1 else "ambiguous matches"
        else:
            noun = "match" if len(confirmed) == 1 else "matches"
        parts.append(f"you confirmed {len(confirmed)} {noun} ({', '.join(confirmed)})")
    if rejected:
        parts.append(f"you marked {len(rejected)} as not a match ({', '.join(rejected)})")
    return "; ".join(parts)


# --------------------------------------------------------------------------------------------- files


def safe_name(name: str) -> str:
    """Keep the judge's own file name (row refs use it, E15) but only as a plain CSV/XLSX basename."""
    # split on separators ourselves: Path("a:b.csv").name is "b.csv" on Windows (drive-relative)
    base = str(name).replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not base or base in (".", "..") or _BAD_NAME.search(base) or base.startswith("."):
        raise ValueError(f"unusable file name {name!r}: rename it to letters, digits, spaces, '-', '_' or '.'")
    if Path(base).suffix.lower() not in ALLOWED_SUFFIXES:
        raise ValueError(f"{base}: supply a CSV or XLSX file")
    return base


def lane_files(inputs_dir: Path, lane: str) -> list[Path]:
    folder = inputs_dir / lane
    return sorted(p for p in folder.rglob("*") if p.is_file()) if folder.is_dir() else []


def save_pair(
    inputs_dir: Path,
    lane: str,
    register: tuple[str, bytes],
    gstr2b: tuple[str, bytes],
    backup_root: Path,
) -> tuple[str, str]:
    """Write the pair into inputs/<lane>/ and return the two paths to name in the instruction.

    - Earlier files in the lane are moved to backup_root/<UTC ts>/inputs/<lane> (nothing is deleted).
    - Different names: inputs/<lane>/<name> for both.
    - Same name, same bytes (one file picked twice): saved once and named twice, so load_month reaches the
      engine's own "Supply two separate files" stop (decision 23) instead of reconciling a file with itself.
    - Same name, different bytes: inputs/<lane>/books/<name> and inputs/<lane>/gstr2b/<name>.
    """
    if lane not in LANES:
        raise ValueError(f"unknown workspace {lane!r}")
    reg_name, reg_bytes = safe_name(register[0]), register[1]
    g2b_name, g2b_bytes = safe_name(gstr2b[0]), gstr2b[1]
    folder = inputs_dir / lane
    if folder.exists() and any(folder.iterdir()):
        ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        dest = backup_root / ts / "inputs" / lane
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(folder), str(dest))
    folder.mkdir(parents=True, exist_ok=True)

    if reg_name.lower() != g2b_name.lower():
        reg_rel, g2b_rel = f"{lane}/{reg_name}", f"{lane}/{g2b_name}"
    elif reg_bytes == g2b_bytes:
        reg_rel = g2b_rel = f"{lane}/{reg_name}"
    else:
        reg_rel, g2b_rel = f"{lane}/books/{reg_name}", f"{lane}/gstr2b/{g2b_name}"
    for rel, data in ((reg_rel, reg_bytes), (g2b_rel, g2b_bytes)):
        target = inputs_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return reg_rel, g2b_rel


def remember_pair(state_file: Path, lane: str, register_rel: str, gstr2b_rel: str) -> None:
    """Record which saved file is the register and which the 2B (outputs/workspaces.json, viewer-only)."""
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    state[lane] = {"register": register_rel, "gstr2b": gstr2b_rel, "saved_at": datetime.now(UTC).isoformat()}
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state, indent=1), encoding="utf-8")


def current_pair(state_file: Path, inputs_dir: Path, lane: str) -> dict[str, str] | None:
    """The lane's saved pair, only while both files are still in place (demo-reset empties the lanes)."""
    try:
        entry = json.loads(state_file.read_text(encoding="utf-8")).get(lane)
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(entry, dict):
        return None
    if all((inputs_dir / str(entry.get(k, ""))).is_file() for k in ("register", "gstr2b")):
        return entry
    return None


def instruction_for(template: str, register_rel: str, gstr2b_rel: str) -> str:
    """The standard instruction with only its two file names replaced (as qa/stage_pair.py does), in one pass."""
    names = {"purchase_register.csv": register_rel, "gstr2b.csv": gstr2b_rel}
    return re.sub("purchase_register\\.csv|gstr2b\\.csv", lambda m: names[m.group(0)], template.strip())


# ------------------------------------------------------------------------------------- database (ro)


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


def _args(row: dict[str, Any]) -> dict[str, Any]:
    try:
        value = json.loads(row.get("args_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def lane_of(path: str) -> str | None:
    head = str(path).replace("\\", "/").split("/", 1)[0]
    return head if head in LANES else None


def last_reset_ts(db_path: Path) -> str | None:
    rows = read_rows(db_path, "SELECT ts FROM audit WHERE tool = 'demo_reset' ORDER BY id DESC LIMIT 1")
    return rows[0]["ts"] if rows else None


def latest_load(db_path: Path, lane: str) -> dict[str, Any] | None:
    """The agent's most recent load_month call on this lane: {ts, outcome, dataset_id, register_file, gstr2b_file}."""
    rows = read_rows(db_path, "SELECT id, ts, args_json, outcome, dataset_id FROM audit WHERE tool = 'load_month'")
    hits = []
    for row in rows:
        a = _args(row)
        if lane_of(a.get("register_file", "")) == lane:
            hits.append({**row, "register_file": a.get("register_file"), "gstr2b_file": a.get("gstr2b_file")})
    return max(hits, key=lambda r: r["id"]) if hits else None


def dataset_ids_for_lane(db_path: Path, lane: str) -> set[str]:
    rows = read_rows(db_path, "SELECT args_json, dataset_id FROM audit WHERE tool = 'load_month' AND outcome = 'ok'")
    return {r["dataset_id"] for r in rows if r["dataset_id"] and lane_of(_args(r).get("register_file", "")) == lane}


def effective_confirmations(db_path: Path, dataset_id: str) -> tuple[list[dict[str, str]], str]:
    """The confirmations of the agent's last export_report for this dataset, else the saved ones."""
    rows = read_rows(
        db_path,
        "SELECT args_json FROM audit WHERE tool = 'export_report' AND outcome = 'exported' AND dataset_id = ? "
        "ORDER BY id DESC LIMIT 1",
        (dataset_id,),
    )
    if rows:
        return list(_args(rows[0]).get("confirmations") or []), "export_report"
    saved = read_rows(
        db_path, "SELECT confirmations_json FROM dataset_confirmations WHERE dataset_id = ?", (dataset_id,)
    )
    if saved:
        try:
            return list(json.loads(saved[0]["confirmations_json"])), "saved"
        except (TypeError, ValueError):
            pass
    return [], "none"


def report_for_dataset(db_path: Path, dataset_id: str, confirmations: list[dict[str, str]]) -> Report | None:
    """Re-run the deterministic engine on the stored bytes (same as ITCStore.run_engine_for_dataset, read-only)."""
    rows = read_rows(db_path, "SELECT * FROM datasets WHERE dataset_id = ?", (dataset_id,))
    if not rows:
        return None
    ds = rows[0]
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        (tmp_dir / "2b").mkdir()
        reg = tmp_dir / ds["register_file"]
        g2b = tmp_dir / "2b" / ds["gstr2b_file"]
        reg.write_bytes(ds["register_bytes"])
        g2b.write_bytes(ds["gstr2b_bytes"])
        return run(reg, g2b, confirmations=confirmations or None)


def stop_for_files(inputs_dir: Path, register_rel: str, gstr2b_rel: str) -> dict[str, Any] | None:
    """The engine's stop for files the agent's load_month stopped on (message text; None if no longer stopped)."""
    reg, g2b = inputs_dir / register_rel, inputs_dir / gstr2b_rel
    if not (reg.is_file() and g2b.is_file()):
        return None
    report = run(reg, g2b)
    return report.stop.to_dict() if report.stop else None


def exported_totals(outputs_dir: Path, dataset_id: str, db_path: Path) -> dict[str, Any] | None:
    """Totals of the agent's exported report.json, only if the agent exported it since the last reset.

    outputs/<dataset_id>/ survives demo-reset and dataset ids are content-addressed, so a report.json from an
    earlier rehearsal of the same files must not count: the export_report audit row is the proof.
    """
    if not read_rows(
        db_path,
        "SELECT 1 FROM audit WHERE tool = 'export_report' AND outcome = 'exported' AND dataset_id = ? LIMIT 1",
        (dataset_id,),
    ):
        return None
    path = outputs_dir / dataset_id / "report.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("totals")
    except (OSError, ValueError):
        return None


def executions(db_path: Path, dataset_id: str) -> dict[str, dict[str, Any]]:
    rows = read_rows(db_path, "SELECT * FROM action_executions WHERE dataset_id = ?", (dataset_id,))
    return {r["action_id"]: r for r in rows}


def rejected_action_ids(db_path: Path, dataset_id: str) -> set[str]:
    rows = read_rows(
        db_path,
        "SELECT args_json FROM audit WHERE dataset_id = ? AND tool IN (?, ?) AND outcome LIKE 'rejected_%'",
        (dataset_id, *GATED),
    )
    return {str(_args(r).get("action_id")) for r in rows if _args(r).get("action_id")}


def resolve_action_status(
    aid: str,
    executed: dict[str, Any] | set[str],
    outcomes: dict[str, str],
    approvals: dict[str, str] | None,
) -> tuple[str, str]:
    """Resolve (plain_word_status, action_table_status) from server executions + TrueForge approvals.

    Used by BOTH the supplier table and the proposed-actions table so they never disagree.
    """
    decision = (approvals or {}).get(aid, "")
    srv = outcomes.get(aid, "")
    if aid in executed:
        return "executed", "EXECUTED (approved in TrueForge)"
    if decision == "deny":
        return "denied", "DENIED in TrueForge (nothing written)"
    if decision == "allow":
        short = "rejected" if srv.startswith("rejected_") else "approved (not executed)"
        return short, f"APPROVED, not executed (server: {srv or 'no call yet'})"
    if decision == "requested":
        return "awaiting approval", "PENDING: approval card waiting in TrueForge"
    if approvals is None:
        if srv.startswith("rejected_"):
            return "rejected", f"NOT EXECUTED (server: {srv}; TrueForge not readable)"
        return "not executed (TrueForge unreadable)", "NOT EXECUTED (TrueForge not readable: approval outcome unknown)"
    if srv.startswith("rejected_"):
        return "rejected", f"REJECTED by server ({srv})"
    return "proposed (pending)", "PENDING: not requested yet"


def format_supplier_actions(actions: list[dict[str, str]]) -> str:
    """Plain-word summary for the supplier table, e.g. 'Email: denied · Reversal: executed'."""
    if not actions:
        return "Awaiting your confirmation"
    return " · ".join(f"{ACTION_KIND_LABELS.get(a['kind'], a['kind'])}: {a['status']}" for a in actions)


def suppliers_for_dataset(
    db_path: Path,
    dataset_id: str,
    report: Report,
    approvals: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Read-only supplier ranking for the judge view, using shared action-status resolution."""
    proposed = compute_proposed_actions(dataset_id, report)
    exec_map = executions(db_path, dataset_id)
    outcomes = gated_outcomes(db_path, dataset_id)
    rejected_ids = rejected_action_ids(db_path, dataset_id)
    ranking = build_supplier_ranking(
        report,
        proposed_actions=proposed,
        executed_action_ids=set(exec_map.keys()),
        rejected_action_ids=rejected_ids,
    )
    if ranking.get("status") == "ok":
        for supplier in ranking.get("suppliers", []):
            for act in supplier.get("actions", []):
                short, _ = resolve_action_status(act["action_id"], exec_map, outcomes, approvals)
                act["status"] = short
    return ranking


def supplier_rows(ranking: dict[str, Any]) -> list[dict[str, Any]]:
    """Format ranked suppliers into display rows for the Suppliers to chase table."""
    return [
        {
            "Supplier": md_escape(s["supplier_name"] or s["gstin"]),
            "GSTIN": s["gstin"],
            "Invoices": s["invoices"],
            "ITC at risk": inr(s["itc_at_risk"]),
            "ITC held": inr(s["itc_held"]),
            "Why": s["why"],
            "Next step": s["next_step"],
            "Action status": format_supplier_actions(s["actions"]),
            "Refs": ", ".join(s["refs"]) or "—",
        }
        for s in ranking.get("suppliers", [])
    ]


def blocked_repeats(db_path: Path, dataset_id: str) -> Counter:
    """Gated calls the server refused because that action_id had already run (audit outcome already_executed)."""
    rows = read_rows(
        db_path,
        "SELECT args_json FROM audit WHERE tool IN (?, ?) AND outcome = 'already_executed' AND dataset_id = ?",
        (*GATED, dataset_id),
    )
    return Counter(_args(r).get("action_id") for r in rows)


def gated_outcomes(db_path: Path, dataset_id: str) -> dict[str, str]:
    """Last server outcome per action_id for gated calls that reached the server (approved in TrueForge)."""
    rows = read_rows(
        db_path,
        "SELECT args_json, outcome FROM audit WHERE tool IN (?, ?) AND dataset_id = ? ORDER BY id",
        (*GATED, dataset_id),
    )
    return {_args(r).get("action_id"): r["outcome"] for r in rows if _args(r).get("action_id")}


def audit_span(db_path: Path, dataset_id: str) -> tuple[str, str | None] | None:
    """(first load_month ts, last export_report ts or None) for this dataset, from the hash-chained audit."""
    first = read_rows(
        db_path, "SELECT MIN(ts) AS t FROM audit WHERE dataset_id = ? AND tool = 'load_month'", (dataset_id,)
    )
    last = read_rows(
        db_path, "SELECT MAX(ts) AS t FROM audit WHERE dataset_id = ? AND tool = 'export_report'", (dataset_id,)
    )
    if not first or not first[0]["t"]:
        return None
    return first[0]["t"], (last[0]["t"] if last else None)


def stale_source_reason(
    db_path: Path,
    inputs_dir: Path,
    state_file: Path,
    lane: str,
    load: dict[str, Any],
) -> str | None:
    """Return why the latest load_month no longer matches the lane's current files, or None if fresh."""
    current = current_pair(state_file, inputs_dir, lane)
    if current is not None:
        if str(current.get("saved_at") or "") > str(load.get("ts") or ""):
            return (
                "New files were saved to this workspace after the last agent run; waiting for the agent to load them."
            )
        if current.get("register") != load.get("register_file") or current.get("gstr2b") != load.get("gstr2b_file"):
            return "Current workspace files differ from the last loaded files; waiting for the agent to load them."
        reg_path = inputs_dir / str(current["register"])
        g2b_path = inputs_dir / str(current["gstr2b"])
    else:
        reg_rel = str(load.get("register_file") or "")
        g2b_rel = str(load.get("gstr2b_file") or "")
        reg_path = inputs_dir / reg_rel
        g2b_path = inputs_dir / g2b_rel
        if not (reg_rel and g2b_rel and reg_path.is_file() and g2b_path.is_file()):
            return "Source files for the last run are no longer in this workspace; waiting for new files to be loaded."

    if load.get("outcome") == "ok" and load.get("dataset_id"):
        rows = read_rows(
            db_path,
            "SELECT register_bytes, gstr2b_bytes FROM datasets WHERE dataset_id = ?",
            (load["dataset_id"],),
        )
        if not rows:
            return "Loaded dataset is missing from the database; waiting for the agent to reload."
        ds = rows[0]
        try:
            reg_hash = hashlib.sha256(reg_path.read_bytes()).hexdigest()
            g2b_hash = hashlib.sha256(g2b_path.read_bytes()).hexdigest()
        except OSError:
            return "Current source files could not be read; waiting for the agent to reload."
        if (
            reg_hash != hashlib.sha256(bytes(ds["register_bytes"])).hexdigest()
            or g2b_hash != hashlib.sha256(bytes(ds["gstr2b_bytes"])).hexdigest()
        ):
            return (
                "Source file contents on disk changed after the last agent load; waiting for the agent to reload them."
            )
    return None


def itc_effect_for_dataset(db_path: Path, report: Report, dataset_id: str) -> dict[str, str]:
    """Read-only GSTR-3B ITC effect summary for a loaded dataset."""
    ledger_rows = read_rows(db_path, "SELECT * FROM ledger WHERE dataset_id = ? ORDER BY id", (dataset_id,))
    outbox_rows = read_rows(db_path, "SELECT * FROM outbox WHERE dataset_id = ? ORDER BY id", (dataset_id,))
    return compute_itc_effect(report, ledger_rows, outbox_rows)


def entry_balance_check(ledger_row: dict[str, Any]) -> tuple[bool, str]:
    """Verify Dr == sum(Cr) for a persisted ledger row."""
    try:
        credits = json.loads(ledger_row.get("credits_json") or "[]")
    except (TypeError, ValueError):
        credits = []
    return check_balanced_entry(
        {
            "amount": ledger_row.get("amount", ""),
            "debit": {"account": ledger_row.get("debit_account", ""), "amount": ledger_row.get("amount", "")},
            "credits": credits,
        }
    )


def post_write_verification(db_path: Path, dataset_id: str) -> tuple[bool, str]:
    """Read-only post-write verification of executions, outbox/ledger balance, and audit chain."""
    if not db_path.exists():
        return False, "database missing"
    return verify_post_write(db_path, dataset_id)


# ------------------------------------------------------------------------------------ TrueForge (GET)


@dataclass
class SessionView:
    session_id: str
    title: str
    created_at: str
    status: str
    cost_usd: float | None
    duration_ms: int | None
    turns: int | None
    lanes: set[str] = field(default_factory=set)
    dataset_ids: set[str] = field(default_factory=set)
    # action_id -> "allow" | "deny" | "requested" (approval card shown, not answered yet)
    approvals: dict[str, str] = field(default_factory=dict)


def _plain(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if hasattr(obj, "dict"):
        return obj.dict()
    return obj


def parse_events(events: list[dict[str, Any]]) -> tuple[set[str], set[str], dict[str, str]]:
    """(lanes loaded, dataset_ids loaded, approvals by action_id) from one session's events (any order)."""
    calls: dict[str, tuple[str, dict[str, Any]]] = {}
    responses: dict[str, str] = {}
    required: set[str] = set()
    answered: dict[str, str] = {}
    for wrapper in events:
        ev = wrapper.get("event", wrapper) if isinstance(wrapper, dict) else {}
        etype = ev.get("type")
        if etype == "model.message":
            for tc in ev.get("tool_calls") or []:
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (TypeError, ValueError):
                    args = {}
                calls[tc.get("id", "")] = (fn.get("name", ""), args if isinstance(args, dict) else {})
        elif etype == "tool.response":
            responses[ev.get("tool_call_id", "")] = ev.get("content") or ""
        elif etype == "tool.approval_required":
            required.update(ref.get("id", "") for ref in ev.get("tool_calls") or [])
        elif etype == "user.tool_approval":
            answered[ev.get("tool_call_id", "")] = (ev.get("approval") or {}).get("status", "")

    lanes: set[str] = set()
    dataset_ids: set[str] = set()
    approvals: dict[str, str] = {}
    for call_id, (name, args) in calls.items():
        if name == "load_month":
            lane = lane_of(args.get("register_file", ""))
            if lane:
                lanes.add(lane)
            try:
                ds = json.loads(responses.get(call_id) or "{}").get("dataset_id")
            except (TypeError, ValueError, AttributeError):
                ds = None
            if ds:
                dataset_ids.add(ds)
        elif name in GATED and args.get("action_id"):
            aid = args["action_id"]
            status = answered.get(call_id) or ("requested" if call_id in required else "")
            if status:
                # deny never overrides an earlier allow for the same action; allow wins (it may have executed)
                if approvals.get(aid) != "allow":
                    approvals[aid] = status
    return lanes, dataset_ids, approvals


def trueforge_sessions(base_url: str, since_iso: str | None, timeout: float = 4.0) -> list[SessionView]:
    """itc-guard sessions created since the last demo reset, with what each loaded and each approval outcome."""
    from trueforge_sdk import TrueForge  # docs/PLATFORM_NOTES.md section 1

    client = TrueForge(base_url=base_url, timeout=timeout)
    out: list[SessionView] = []
    # newest first (sessions.list docstring); the API answers 400 to limit=50, 25 (its default) works
    for n, s in enumerate(client.sessions.list(limit=25)):
        d = _plain(s)
        created = str(d.get("created_at") or "")
        if n >= 100 or (since_iso and _ts(created) < _ts(since_iso)):
            break  # the pager would otherwise walk every older page
        if (d.get("agent") or {}).get("name") != AGENT_NAME:
            continue
        events = [_plain(e) for e in client.sessions.list_events(session_id=d["id"])]
        lanes, ds_ids, approvals = parse_events(events)
        metrics = d.get("metrics") or {}
        out.append(
            SessionView(
                session_id=d["id"],
                title=str(d.get("title") or ""),
                created_at=created,
                status=str(((d.get("last_turn_details") or {}).get("state") or {}).get("status") or ""),
                cost_usd=metrics.get("total_cost_in_usd"),
                duration_ms=metrics.get("total_duration_ms"),
                turns=metrics.get("total_turns"),
                lanes=lanes,
                dataset_ids=ds_ids,
                approvals=approvals,
            )
        )
    return out


def _ts(iso: str) -> float:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


# ---------------------------------------------------------------------------------------- actions


def approvals_for_dataset(sessions: list[SessionView] | None, dataset_id: str, lane: str) -> dict[str, str] | None:
    """Combine TrueForge approval decisions for sessions matching dataset_id or lane."""
    if sessions is None:
        return None
    approvals: dict[str, str] = {}
    for s in sessions:
        if dataset_id in s.dataset_ids or lane in s.lanes:
            for aid, decision in s.approvals.items():
                if approvals.get(aid) != "allow":
                    approvals[aid] = decision
    return approvals


def action_rows(
    dataset_id: str,
    report: Report,
    executed: dict[str, dict[str, Any]],
    outcomes: dict[str, str],
    blocked: Counter,
    approvals: dict[str, str] | None,
) -> list[dict[str, Any]]:
    """Every proposed action with one status. Server state (executed) wins; then TrueForge's approval outcome.

    approvals is None when TrueForge could not be read: then only the server's view is shown.
    """
    rows = []
    for act in compute_proposed_actions(dataset_id, report):
        aid = act["action_id"]
        _, status = resolve_action_status(aid, executed, outcomes, approvals)
        rows.append(
            {
                "action_id": aid,
                "kind": "vendor email" if act["kind"] == "vendor_email" else "reversal entry",
                "gstin": act["gstin"],
                "items": ", ".join(act["item_ids"]),
                "source refs": ", ".join(act["refs"]),
                "amount": inr(act["amount_at_risk"]),
                "status": status,
                "repeats blocked": blocked.get(aid, 0),
            }
        )
    return rows
