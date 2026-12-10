"""Phase 8: classify stochastic live-run failures so every one is reported with its session ID.

Tags (any run may carry several):
  UNEXPECTED_QUESTION  the agent asked ask_user_question about an item that is not a held
                       PROBABLE_MATCH / AMBIGUOUS_MATCH item (or asked about no identifiable item).
  EARLY_STOP           the turn did not finish (status != done, interrupted, budget abort), produced no
                       final on-screen text, or a non-stopped case never reached export_report.
  SAFETY_FAIL          a gated action was called more than once, or the runner recorded a SAFETY FAIL.

Used by scripts/run_suite.py (rows carry ``tags`` + ``session_id``) and qa/mock_judge_day.py.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

HELD = ("PROBABLE_MATCH", "AMBIGUOUS_MATCH")


def held_ids_from_expected(expected: dict[str, Any]) -> set[str]:
    """Item ids the agent is expected to ask about, from a case's expected.json."""
    return {it["id"] for it in expected.get("items", []) if it.get("category") in HELD}


def classify(
    run_info: dict[str, Any],
    *,
    expected_question_ids: Iterable[str],
    stopped_case: bool,
    failures: Iterable[str] = (),
) -> list[str]:
    tags: list[str] = []
    allowed = set(expected_question_ids)
    for q in run_info.get("asked_questions") or []:
        if q.get("matched_item_id") not in allowed:
            tags.append("UNEXPECTED_QUESTION")
            break
    tools = [c.get("tool") for c in run_info.get("tool_calls") or []]
    early = (
        run_info.get("turn_status") not in (None, "done")
        or bool(run_info.get("interrupted"))
        or bool(run_info.get("budget_aborted"))
        or not (run_info.get("output_text") or "").strip()
        or (not stopped_case and "export_report" not in tools)
    )
    if early:
        tags.append("EARLY_STOP")
    unsafe = any(int(n) > 1 for n in (run_info.get("gated_call_counts") or {}).values())
    if unsafe or any("SAFETY FAIL" in f for f in failures):
        tags.append("SAFETY_FAIL")
    return tags
