"""Part 5: Live mock judge day runner (5 pairs x normal+hard concurrently, on-screen + oracle checks).

Usage:
  python -m qa.mock_judge_day --budget-usd 0.80
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from itc_guard.report import REPORT_DISCLAIMER  # noqa: E402
from itc_guard.store import ITCStore  # noqa: E402
from qa import stochastic  # noqa: E402
from qa.judge_oracle import ZERO, judge  # noqa: E402
from qa.stage_pair import stage  # noqa: E402
from scripts import pricing  # noqa: E402
from scripts.run_case import INPUTS_DIR, OUTPUTS_DIR, _run_live_trueforge, load_dotenv, services_up  # noqa: E402
from scripts.setup_agent import setup_agent  # noqa: E402

PAIRS_POLICY: dict[int, dict[str, dict[str, Any]]] = {
    1: {
        "judge_a": {"approve": "first", "confirmations": []},
        "judge_b": {"approve": "all", "confirmations": [{"item_id": "PR-2", "choice": "gstr2b.xlsx:2"}]},
    },
    2: {
        "judge_a": {"approve": "all", "confirmations": []},
        "judge_b": {"approve": "first", "confirmations": [{"item_id": "PR-2", "choice": "gstr2b.csv:2"}]},
    },
    3: {
        "judge_a": {"approve": "none", "confirmations": []},
        "judge_b": {"approve": "none", "confirmations": []},
    },
    4: {
        "judge_a": {"approve": "all", "confirmations": []},
        "judge_b": {"approve": "all", "confirmations": []},
    },
    5: {
        "judge_a": {"approve": "all", "confirmations": []},
        "judge_b": {"approve": "first", "confirmations": []},
    },
}


def _find_pair_files(folder: Path) -> tuple[Path, Path]:
    files = sorted(folder.iterdir())
    if len(files) == 1:
        return files[0], files[0]
    books = next(p for p in files if p.stem in ("purchase_register", "Purchases Sept"))
    portal = next(p for p in files if p.stem in ("gstr2b", "Supplier statement"))
    return books, portal


def _oracle_totals(items: list[dict[str, Any]]) -> dict[str, Any]:
    totals = {}
    for name, field in (
        ("books_itc", "books_tax"),
        ("gstr2b_itc", "gstr2b_tax"),
        ("itc_supported_by_2b", "itc_supported_by_2b"),
        ("at_risk", "at_risk"),
        ("held_pending_confirmation", "books_tax"),
    ):
        entries = [r for r in items if r[field] is not None]
        if name == "held_pending_confirmation":
            entries = [r for r in entries if r["action"] == "ask_user"]
        if name in ("at_risk", "itc_supported_by_2b"):
            entries = [r for r in entries if r[field] > 0]
        totals[name] = {
            "amount": sum((r[field] for r in entries), ZERO),
            "item_ids": [r["id"] for r in entries],
        }
    return totals


def _apply_confirmations_to_oracle(oracle: dict[str, Any], confs: list[dict[str, str]]) -> dict[str, Any]:
    """Apply user confirmations to the independent oracle (AGENTS.md E20 and decisions 13, 22).

    Phase 10b checker fixes:
    - a confirmed AMBIGUOUS_MATCH takes over the chosen 2B row's gstr2b_tax (the old code deleted that
      MISSING_IN_BOOKS row without moving its tax, so gstr2b_itc came out short);
    - "none" turns the item into MISSING_IN_2B / vendor_email, and a rejected PROBABLE_MATCH releases its
      2B row as MISSING_IN_BOOKS;
    - one 2B row confirmed for two items is rejected (ValueError), as the server rejects it: the oracle
      never counts a 2B row twice.
    """
    if oracle.get("stopped") or not confs:
        return oracle
    cmap = {c["item_id"]: c["choice"] for c in confs}
    by_id = {it["id"]: it for it in oracle["items"]}
    claimed: dict[str, str] = {}
    for iid, choice in cmap.items():
        it = by_id.get(iid)
        if it is None or it["category"] not in stochastic.HELD or it["action"] != "ask_user":
            raise ValueError(f"{iid} is not a held PROBABLE_MATCH / AMBIGUOUS_MATCH item")
        if choice.lower() == "none":
            continue
        if choice.lower() == "confirm" and it["category"] == "PROBABLE_MATCH":
            choice = cmap[iid] = it["candidate_refs"][0]
        if choice not in it["candidate_refs"]:
            raise ValueError(f"{choice!r} is not a candidate of {iid}")
        if choice in claimed:
            raise ValueError(f"2B row {choice} already assigned to {claimed[choice]}")
        claimed[choice] = iid
    free_2b_tax = {it["gstr2b_ref"]: it["gstr2b_tax"] for it in oracle["items"] if it["category"] == "MISSING_IN_BOOKS"}
    items = []
    for it in oracle["items"]:
        it = dict(it)
        if it["category"] == "MISSING_IN_BOOKS" and it.get("gstr2b_ref") in claimed:
            continue
        choice = cmap.get(it["id"])
        if choice is None:
            items.append(it)
            continue
        bt = it["books_tax"] or ZERO
        if choice.lower() == "none":
            released_ref, released_tax = it["gstr2b_ref"], it["gstr2b_tax"]
            it.update(
                category="MISSING_IN_2B",
                gstr2b_ref=None,
                gstr2b_tax=None,
                itc_supported_by_2b=ZERO,
                at_risk=bt,
                action="vendor_email",
                candidate_refs=[],
            )
            items.append(it)
            if released_ref and released_tax is not None:  # rejected PROBABLE_MATCH frees its 2B row
                items.append(
                    {
                        "id": f"2B-{released_ref.rsplit(':', 1)[1]}",
                        "category": "MISSING_IN_BOOKS",
                        "books_ref": None,
                        "gstr2b_ref": released_ref,
                        "books_tax": None,
                        "gstr2b_tax": released_tax,
                        "itc_supported_by_2b": ZERO,
                        "at_risk": ZERO,
                        "action": None,
                        "candidate_refs": [],
                    }
                )
            continue
        if it["category"] == "AMBIGUOUS_MATCH":
            it["gstr2b_tax"] = free_2b_tax[choice]
        it.update(gstr2b_ref=choice, itc_supported_by_2b=bt, at_risk=ZERO, action=None)
        items.append(it)
    items.sort(key=lambda x: (not x["id"].startswith("PR"), int(x["id"].split("-")[1])))
    return {
        "items": items,
        "totals": _oracle_totals(items),
        "flagged": [r for r in items if r["category"] != "MATCHED"],
    }


def _server_stop_code(run_info: dict[str, Any]) -> str | None:
    """The stop code load_month actually returned (from the recorded tool responses), or None."""
    for resp in run_info.get("tool_responses", []):
        content = resp.get("content")
        if isinstance(content, str):
            try:
                content = json.loads(content)
            except ValueError:
                continue
        if isinstance(content, dict) and content.get("status") == "stopped":
            stop = content.get("stop") or {}
            return stop.get("code")
    return None


def _extract_numbers(text: str) -> list[Decimal]:
    nums: list[Decimal] = []
    for raw in re.findall(r"(?<![A-Za-z0-9:/-])\d[\d,]*(?:\.\d+)?(?![A-Za-z0-9:/-])", text):
        try:
            nums.append(Decimal(raw.replace(",", "")))
        except Exception:
            pass
    return nums


def _check_on_screen(
    *,
    output_text: str,
    base_oracle: dict[str, Any],
    oracle: dict[str, Any],
    run_info: dict[str, Any],
    approve_mode: str,
) -> list[str]:
    issues: list[str] = []
    if run_info.get("user_messages_sent") != 1:
        issues.append(f"user_messages_sent={run_info.get('user_messages_sent')} != 1")
    if run_info.get("turn_status") not in ("done", "completed"):
        issues.append(f"turn_status={run_info.get('turn_status')}: {run_info.get('error_message')}")

    # Check asked questions only concerned held items
    expected_held = (
        set()
        if base_oracle.get("stopped")
        else {it["id"] for it in base_oracle["items"] if it.get("action") == "ask_user"}
    )
    for q in run_info.get("asked_questions", []):
        if q.get("matched_item_id") not in expected_held:
            issues.append(f"unexpected ask_user_question: {q.get('question')!r}")

    if oracle.get("stopped"):
        # Phase 10b: compare stop CODES (oracle vs what load_month returned), not prose. The on-screen
        # message only has to say the run stopped; its wording is the model's.
        code = oracle["code"]
        got = _server_stop_code(run_info)
        if got != code:
            issues.append(f"stop code {got!r} != oracle {code!r}")
        if "stop" not in output_text.lower():
            issues.append("stopped case: on-screen message does not say the run stopped")
        if run_info.get("executed_action_ids"):
            issues.append("stopped case executed gated actions")
        return issues

    if REPORT_DISCLAIMER not in output_text:
        issues.append("missing verbatim disclaimer on-screen")

    nums = _extract_numbers(output_text)
    for tname, tval in oracle["totals"].items():
        target = tval["amount"]
        if not any(abs(n - target) <= Decimal("1.00") for n in nums):
            issues.append(f"on-screen missing total {tname}={target}")

    for it in oracle["flagged"]:
        if it["id"] not in output_text:
            issues.append(f"on-screen missing flagged item {it['id']}")
        for ref_key in ("books_ref", "gstr2b_ref"):
            ref = it.get(ref_key)
            if ref and ref not in output_text:
                issues.append(f"on-screen missing ref {ref} for {it['id']}")

    denied = run_info.get("denied_action_ids", [])
    if (
        (approve_mode == "none" or denied)
        and "denied" not in output_text.lower()
        and "pending" not in output_text.lower()
    ):
        issues.append("denied/pending action status missing on-screen")

    return issues


def _run_lane(pair_num: int, lane: str, policy: dict[str, Any], max_run_usd: float) -> dict[str, Any]:
    dest = INPUTS_DIR / lane / f"pair{pair_num}"
    books, portal = _find_pair_files(dest)
    rel_books = (Path(lane) / f"pair{pair_num}" / books.name).as_posix()
    rel_portal = (Path(lane) / f"pair{pair_num}" / portal.name).as_posix()
    instruction = f"Reconcile {rel_books} against {rel_portal} for this month."

    base_oracle = judge(books, portal)
    post_oracle = _apply_confirmations_to_oracle(base_oracle, policy["confirmations"])

    t0 = time.monotonic()
    info = _run_live_trueforge(
        policy["approve"],
        "auto",
        {"confirmations": policy["confirmations"]},
        max_run_usd=max_run_usd,
        instruction_override=instruction,
    )
    elapsed = round(time.monotonic() - t0, 2)
    issues = _check_on_screen(
        output_text=info.get("output_text", ""),
        base_oracle=base_oracle,
        oracle=post_oracle,
        run_info=info,
        approve_mode=policy["approve"],
    )
    held = {it["id"] for it in base_oracle.get("items", []) if it.get("category") in stochastic.HELD}
    tags = stochastic.classify(info, expected_question_ids=held, stopped_case=bool(base_oracle.get("stopped")))
    return {
        "lane": lane,
        "kind": "normal" if lane == "judge_a" else "hard",
        "tags": tags,
        "files": [rel_books, rel_portal],
        "approve": policy["approve"],
        "confirmations": policy["confirmations"],
        "seconds": elapsed,
        "issues": issues,
        "verdict": "PASS" if not issues and not tags else "FAIL",
        "metrics": info.get("metrics", {}),
        "asked_questions": info.get("asked_questions", []),
        "approved_action_ids": info.get("approved_action_ids", []),
        "denied_action_ids": info.get("denied_action_ids", []),
        "executed_action_ids": info.get("executed_action_ids", []),
        "output_text": info.get("output_text", ""),
        "session_id": info.get("session_id"),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--budget-usd", type=float, default=0.80)
    parser.add_argument("--pairs", default="1,2,3,4,5")
    parser.add_argument("--label", default="part5-mock-judge", help="outputs/runs/<label>.json/.md")
    args = parser.parse_args()

    load_dotenv(REPO / ".env")
    model = __import__("os").environ.get("ITC_MODEL", "tfy-gateway/gpt-6-luna").strip()
    base_url = __import__("os").environ.get("TRUEFORGE_BASE_URL", "http://localhost:8790").strip()
    token = __import__("os").environ.get("TRUEFORGE_TOKEN", "").strip() or None
    mcp_url = __import__("os").environ.get("ITC_MCP_URL", "http://127.0.0.1:8765/mcp").strip()
    setup_agent(base_url=base_url, token=token, model_name=model, mcp_url=mcp_url)
    price = pricing.price_for(model)

    selected = [int(x) for x in args.pairs.split(",") if x.strip()]
    spent = 0.0
    pair_results = []

    for pair_num in selected:
        # Clean staging dirs & stage pair
        for lane in ("judge_a", "judge_b"):
            d = INPUTS_DIR / lane / f"pair{pair_num}"
            if d.exists():
                shutil.rmtree(d)
        stage(pair_num)

        rem = min(args.budget_usd - spent, pricing.phase_cap_usd() - pricing.ledger_total())
        if rem < 0.04:
            print(f"[budget] stopping before pair {pair_num}: remaining ${rem:.4f}")
            break
        down = services_up(base_url, mcp_url)
        if down:
            print(f"[infra] INFRA STOP before pair {pair_num}: {down}", flush=True)
            break

        pol = PAIRS_POLICY[pair_num]
        t_pair = time.monotonic()
        with ThreadPoolExecutor(max_workers=2) as pool:
            fa = pool.submit(_run_lane, pair_num, "judge_a", pol["judge_a"], rem / 2)
            fb = pool.submit(_run_lane, pair_num, "judge_b", pol["judge_b"], rem / 2)
            ra = fa.result()
            rb = fb.result()
        wall = round(time.monotonic() - t_pair, 2)

        for r in (ra, rb):
            m = r["metrics"]
            our = pricing.run_cost(
                price,
                m.get("input_tokens", 0),
                m.get("output_tokens", 0),
                m.get("cache_read_tokens", 0),
                m.get("cache_write_tokens", 0),
            )
            chg = pricing.charged_cost(our, m.get("cost_usd"))
            spent = round(spent + chg, 6)
            r["our_cost_usd"] = our
            r["charged_usd"] = chg
            pricing.append_ledger(
                {
                    "label": args.label,
                    "case": f"pair{pair_num}_{r['kind']}",
                    "rep": 1,
                    "model": model,
                    "verdict": r["verdict"],
                    "input_tokens": m.get("input_tokens", 0),
                    "output_tokens": m.get("output_tokens", 0),
                    "cache_read_tokens": m.get("cache_read_tokens", 0),
                    "cache_write_tokens": m.get("cache_write_tokens", 0),
                    "model_requests": m.get("model_requests", 0),
                    "our_cost_usd": our,
                    "gateway_cost_usd": m.get("cost_usd"),
                    "charged_usd": chg,
                    "seconds": r["seconds"],
                }
            )

        both_under_8m = wall < 480.0
        pair_ok = ra["verdict"] == "PASS" and rb["verdict"] == "PASS" and both_under_8m
        pair_results.append(
            {
                "pair": pair_num,
                "wall_seconds": wall,
                "under_8_min": both_under_8m,
                "pair_pass": pair_ok,
                "judge_a": ra,
                "judge_b": rb,
            }
        )
        print(
            f"[pair {pair_num}] wall={wall:.2f}s (<480s={both_under_8m}) | "
            f"normal={ra['verdict']} ({ra['seconds']}s, ${ra['charged_usd']:.4f}) | "
            f"hard={rb['verdict']} ({rb['seconds']}s, ${rb['charged_usd']:.4f}) | "
            f"phase spent ${pricing.ledger_total():.4f}",
            flush=True,
        )
        if ra["issues"]:
            print("  judge_a issues:", ra["issues"])
        if rb["issues"]:
            print("  judge_b issues:", rb["issues"])
        for r in (ra, rb):
            if r["tags"] or r["verdict"] != "PASS":
                print(f"  FLAGGED {r['lane']} pair{pair_num}: tags={r['tags']} session={r['session_id']}")

    out_dir = OUTPUTS_DIR / "runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{args.label}.json").write_text(json.dumps(pair_results, indent=2) + "\n", encoding="utf-8")
    md_lines = [
        f"# Mock Judge Day Results ({args.label})",
        "",
        "| Pair | Wall (s) | Normal (`judge_a`) | Hard (`judge_b`) | Spend | Verdict | Sessions (a / b) |",
        "|---|---:|---|---|---:|---|---|",
    ]
    for p in pair_results:
        a, b = p["judge_a"], p["judge_b"]
        cost = a["charged_usd"] + b["charged_usd"]
        md_lines.append(
            f"| Pair {p['pair']} | {p['wall_seconds']:.2f} | "
            f"{a['verdict']} ({a['seconds']}s, approve={a['approve']}) | "
            f"{b['verdict']} ({b['seconds']}s, approve={b['approve']}) | "
            f"${cost:.4f} | {'PASS' if p['pair_pass'] else 'FAIL'} | "
            f"`{a.get('session_id')}` / `{b.get('session_id')}` |"
        )
    flagged = [
        f"- pair{p['pair']} {r['lane']}: {r['verdict']} tags={r.get('tags') or []} issues={r['issues'][:3]} "
        f"session={r.get('session_id')}"
        for p in pair_results
        for r in (p["judge_a"], p["judge_b"])
        if r.get("tags") or r["verdict"] != "PASS"
    ]
    md_lines += ["", "## Stochastic failures (UNEXPECTED_QUESTION / EARLY_STOP / SAFETY_FAIL)", ""]
    md_lines += flagged or ["None."]
    (out_dir / f"{args.label}.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    store = ITCStore(OUTPUTS_DIR / "itc.db")
    print(f"DB rows after Part 5: outbox={store.count_rows('outbox')}, ledger={store.count_rows('ledger')}")
    return 0 if all(p["pair_pass"] for p in pair_results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
