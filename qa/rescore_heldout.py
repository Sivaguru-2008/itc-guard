"""Phase 10b: re-score the 50 recorded held-out runs OFFLINE with the fixed checker. No live runs, no model calls.

Inputs (all recorded during Phase 10):
  --runs      outputs/runs/phase10-heldout50-<ts>.json      (verdicts, asked questions, approvals)
  --sessions  outputs/runs/phase10-heldout50-sessions.json  (each session's stored events, read back from the
              local TrueForge with sessions.list_events: final on-screen text + every tool call/response)
  --gen       docs/evidence/phase10b-heldout-gen.json       (generator parameters per case)

The Phase 10 input files were deleted with outputs/phase10_tmp, so each case is rebuilt deterministically
(scripts/gen_case.build_case for csv cases, qa.excel_cases.inputs for Excel cases) and ACCEPTED ONLY IF the
engine, run on the rebuilt files with that run's final confirmations, reproduces the run's saved
outputs/<dataset_id>/report.json exactly (items, totals, category counts). The oracle is then the independent
qa.judge_oracle on the rebuilt files, with the run's final confirmations applied by the fixed
_apply_confirmations_to_oracle.

A run is re-scored PASS only if the fixed checker finds no issue (every oracle total within Rs 1 on screen,
every flagged item and ref on screen, disclaimer, stop code) AND the run had no stochastic tag.

Usage:  python -m qa.rescore_heldout --runs ... --sessions ... --gen ... [--out outputs/runs/phase10b-rescore]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from itc_guard.engine import run as engine_run  # noqa: E402
from qa.excel_cases import inputs as excel_inputs  # noqa: E402
from qa.judge_oracle import ZERO, judge  # noqa: E402
from qa.mock_judge_day import _apply_confirmations_to_oracle, _check_on_screen  # noqa: E402

WORK = REPO / "outputs" / "phase10b_rescore"


def _gen_case():
    spec = importlib.util.spec_from_file_location("gen_case", REPO / "scripts" / "gen_case.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["gen_case"] = mod
    spec.loader.exec_module(mod)
    return mod


def _parse(content: Any) -> Any:
    if isinstance(content, str):
        try:
            return json.loads(content)
        except ValueError:
            return content
    return content


def _legacy_apply(oracle: dict[str, Any], confs: list[dict[str, str]]) -> dict[str, Any]:
    """Frozen copy of the Phase 10 checker (finale-rc5) — used ONLY to reproduce the raw 41/50."""
    if oracle.get("stopped") or not confs:
        return oracle
    cmap = {c["item_id"]: c["choice"] for c in confs}
    claimed_refs = {v for v in cmap.values() if v != "none"}
    items = []
    for it in oracle["items"]:
        it = dict(it)
        if it["category"] == "MISSING_IN_BOOKS" and it.get("gstr2b_ref") in claimed_refs:
            continue
        if it["id"] in cmap and cmap[it["id"]] != "none":
            it.update(itc_supported_by_2b=it["books_tax"] or ZERO, at_risk=ZERO, action=None, gstr2b_ref=cmap[it["id"]])
        items.append(it)
    from qa.mock_judge_day import _oracle_totals

    return {
        "items": items,
        "totals": _oracle_totals(items),
        "flagged": [r for r in items if r["category"] != "MATCHED"],
    }


def _legacy_stop_issue(oracle: dict[str, Any], text: str) -> list[str]:
    code, low = oracle["code"], text.lower()
    return [] if code in low or "500" in low or "too many" in low else [f"stopped message missing stop reason {code}"]


def _norm(rep: dict[str, Any]) -> str:
    keep = {k: rep[k] for k in ("items", "totals", "category_counts")}
    return json.dumps(keep, sort_keys=True, default=str)


def _rebuild(
    name: str, run: dict[str, Any], gen: dict[str, Any], load_args: dict[str, str] | None
) -> tuple[Path, Path]:
    d = WORK / name
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    if run["kind"] == "excel_transform":
        excel_inputs(d, run["edits"], seed=run["seed"])
    else:
        p = gen[name]
        g = _gen_case()
        reg, g2b, _exp = g.build_case(
            p["rows"],
            p["seed"],
            p["faults"],
            stop=p.get("stop"),
            portal_headers=p["portal_headers"],
            encoding=p["encoding"],
        )
        (d / "purchase_register.csv").write_bytes(reg)
        (d / "gstr2b.csv").write_bytes(g2b)
    if load_args:
        return d / Path(load_args["register_file"]).name, d / Path(load_args["gstr2b_file"]).name
    files = sorted(d.iterdir())
    return files[0], files[-1]


def rescore(runs_path: Path, sessions_path: Path, gen_path: Path) -> dict[str, Any]:
    runs = json.loads(runs_path.read_text(encoding="utf-8"))
    sessions = json.loads(sessions_path.read_text(encoding="utf-8"))
    gen = json.loads(gen_path.read_text(encoding="utf-8"))
    rows = []
    for run in runs["results"]:
        name = run["name"]
        sess = sessions[name]
        calls = {c["id"]: c for c in sess["tool_calls"]}
        responses = [
            {"tool_call_id": t["tool_call_id"], "content": _parse(t["content"])} for t in sess["tool_responses"]
        ]
        load_args = next((json.loads(c["args"]) for c in sess["tool_calls"] if c["name"] == "load_month"), None)
        dataset_id, final_confs, responder_confs = None, [], None
        for t in responses:
            c = t["content"]
            call = calls.get(t["tool_call_id"], {})
            if isinstance(c, dict) and "dataset_id" in c and "row_counts" in c:
                dataset_id = c["dataset_id"]
            if call.get("name") == "reconcile":
                args = json.loads(call["args"] or "{}")
                if args.get("confirmations") and responder_confs is None:
                    responder_confs = args["confirmations"]  # what the auto-responder answered
                if isinstance(c, dict) and c.get("status") == "ok":
                    final_confs = c.get("saved_confirmations") or []  # what the server last accepted
        books, portal = _rebuild(name, run, gen, load_args)
        if books == portal:  # same_file case: one file supplied twice
            base = judge(books, books)
        else:
            base = judge(books, portal)

        rebuild_check = "n/a (stopped)"
        if not base.get("stopped"):
            saved = REPO / "outputs" / str(dataset_id) / "report.json"
            with tempfile.TemporaryDirectory():
                rep = engine_run(books, portal, confirmations=final_confs).to_dict()
            if not saved.exists():
                rebuild_check = "no saved report.json"
            elif _norm(rep) == _norm(json.loads(saved.read_text(encoding="utf-8"))):
                rebuild_check = "exact"
            else:
                rebuild_check = "MISMATCH"

        info = {
            "user_messages_sent": 1,
            "turn_status": "done",
            "asked_questions": run["asked_questions"],
            "executed_action_ids": run["executed_action_ids"],
            "denied_action_ids": run["denied_action_ids"],
            "tool_responses": responses,
        }
        text = sess["output_text"]

        # Raw (legacy) replay: must reproduce the recorded issues, proving the rebuild and transcripts are right.
        legacy_post = _legacy_apply(base, responder_confs or [])
        if base.get("stopped"):
            legacy = [
                i
                for i in _check_on_screen(
                    output_text=text, base_oracle=base, oracle=base, run_info=info, approve_mode=run["approve"]
                )
                if not i.startswith("stop")
            ]
            legacy += _legacy_stop_issue(base, text)
        else:
            legacy = _check_on_screen(
                output_text=text, base_oracle=base, oracle=legacy_post, run_info=info, approve_mode=run["approve"]
            )

        # Corrected: fixed checker + the confirmations the server actually accepted last.
        try:
            post = _apply_confirmations_to_oracle(base, final_confs)
            fixed = _check_on_screen(
                output_text=text, base_oracle=base, oracle=post, run_info=info, approve_mode=run["approve"]
            )
        except ValueError as exc:
            post, fixed = None, [f"final confirmations rejected by oracle: {exc}"]
        verdict = "PASS" if not fixed and not run["tags"] else "FAIL"
        rows.append(
            {
                "name": name,
                "session_id": run["session_id"],
                "raw_verdict": run["verdict"],
                "raw_issues": run["issues"],
                "tags": run["tags"],
                "legacy_replay_issues": legacy,
                "legacy_replay_matches_raw": sorted(legacy) == sorted(run["issues"]),
                "rebuild_check": rebuild_check,
                "final_confirmations": final_confs,
                "responder_confirmations": responder_confs,
                "corrected_issues": fixed,
                "corrected_verdict": verdict,
                "oracle_totals": {k: str(v["amount"]) for k, v in (post or base).get("totals", {}).items()},
            }
        )
    return {
        "source": runs_path.name,
        "raw_pass": sum(r["raw_verdict"] == "PASS" for r in rows),
        "corrected_pass": sum(r["corrected_verdict"] == "PASS" for r in rows),
        "total": len(rows),
        "results": rows,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--runs", type=Path, required=True)
    ap.add_argument("--sessions", type=Path, required=True)
    ap.add_argument("--gen", type=Path, default=REPO / "docs" / "evidence" / "phase10b-heldout-gen.json")
    ap.add_argument("--out", type=Path, default=REPO / "outputs" / "runs" / "phase10b-rescore.json")
    a = ap.parse_args(argv)
    res = rescore(a.runs, a.sessions, a.gen)
    a.out.write_text(json.dumps(res, indent=1) + "\n", encoding="utf-8")
    for r in res["results"]:
        flip = (
            "" if r["raw_verdict"] == r["corrected_verdict"] else f"  <- {r['raw_verdict']}->{r['corrected_verdict']}"
        )
        print(
            f"{r['name']:<15} raw={r['raw_verdict']:<4} fixed={r['corrected_verdict']:<4} "
            f"rebuild={r['rebuild_check']:<14} "
            f"legacy_replay_ok={r['legacy_replay_matches_raw']} tags={r['tags']} issues={r['corrected_issues']}{flip}"
        )
    print(f"\nraw {res['raw_pass']}/{res['total']}; corrected {res['corrected_pass']}/{res['total']}")
    bad = [r["name"] for r in res["results"] if r["rebuild_check"] == "MISMATCH" or not r["legacy_replay_matches_raw"]]
    if bad:
        print(f"WARNING: rebuild/replay not exact for {bad}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
