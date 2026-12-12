"""Phase 10b: the mock-judge CHECKER (qa/mock_judge_day.py), not the product.

(a) _apply_confirmations_to_oracle must move a confirmed AMBIGUOUS_MATCH's chosen 2B tax onto the item
    (gstr2b_itc is invariant under confirmations), handle "none", and never count one 2B row twice.
(b) stopped runs are checked by stop CODE (oracle vs load_month's response), not by prose.
"""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from qa.mock_judge_day import _apply_confirmations_to_oracle, _check_on_screen, _oracle_totals


def _it(id_, cat, bref=None, gref=None, bt=None, gt=None, sup="0", action=None, cands=()):
    bt_d = D(bt) if bt is not None else None
    return {
        "id": id_,
        "category": cat,
        "books_ref": bref,
        "gstr2b_ref": gref,
        "books_tax": bt_d,
        "gstr2b_tax": D(gt) if gt is not None else None,
        "itc_supported_by_2b": D(sup),
        "at_risk": (bt_d or D(0)) - D(sup),
        "action": action,
        "candidate_refs": list(cands),
    }


def _oracle(items):
    return {
        "items": items,
        "totals": _oracle_totals(items),
        "flagged": [i for i in items if i["category"] != "MATCHED"],
    }


def _base():
    # PR-2 matched; PR-3 / PR-4 ambiguous over the SAME single 2B row (g:3); PR-5 probable over g:5;
    # PR-6 ambiguous over g:6 / g:7.
    return _oracle(
        [
            _it("PR-2", "MATCHED", "b:2", "g:2", "100", "100", "100"),
            _it("PR-3", "AMBIGUOUS_MATCH", "b:3", None, "50", None, action="ask_user", cands=["g:3"]),
            _it("PR-4", "AMBIGUOUS_MATCH", "b:4", None, "50", None, action="ask_user", cands=["g:3"]),
            _it("PR-5", "PROBABLE_MATCH", "b:5", "g:5", "30", "30", action="ask_user", cands=["g:5"]),
            _it("PR-6", "AMBIGUOUS_MATCH", "b:6", None, "20", None, action="ask_user", cands=["g:6", "g:7"]),
            _it("2B-3", "MISSING_IN_BOOKS", None, "g:3", None, "50"),
            _it("2B-6", "MISSING_IN_BOOKS", None, "g:6", None, "20.40"),
            _it("2B-7", "MISSING_IN_BOOKS", None, "g:7", None, "19.80"),
        ]
    )


def test_confirmed_ambiguous_keeps_gstr2b_itc_invariant():
    base = _base()
    post = _apply_confirmations_to_oracle(base, [{"item_id": "PR-6", "choice": "g:6"}])
    assert post["totals"]["gstr2b_itc"]["amount"] == base["totals"]["gstr2b_itc"]["amount"]
    pr6 = next(i for i in post["items"] if i["id"] == "PR-6")
    assert (pr6["gstr2b_ref"], pr6["gstr2b_tax"], pr6["itc_supported_by_2b"], pr6["at_risk"]) == (
        "g:6",
        D("20.40"),
        D("20"),
        D("0"),
    )
    assert "2B-6" not in {i["id"] for i in post["items"]} and "2B-7" in {i["id"] for i in post["items"]}
    assert post["totals"]["itc_supported_by_2b"]["amount"] == D("120")


def test_none_becomes_missing_in_2b_and_rejected_probable_frees_its_row():
    base = _base()
    post = _apply_confirmations_to_oracle(base, [{"item_id": "PR-5", "choice": "none"}])
    pr5 = next(i for i in post["items"] if i["id"] == "PR-5")
    assert (pr5["category"], pr5["action"], pr5["gstr2b_tax"], pr5["at_risk"]) == (
        "MISSING_IN_2B",
        "vendor_email",
        None,
        D("30"),
    )
    freed = next(i for i in post["items"] if i["id"] == "2B-5")
    assert (freed["category"], freed["gstr2b_tax"]) == ("MISSING_IN_BOOKS", D("30"))
    assert post["totals"]["gstr2b_itc"]["amount"] == base["totals"]["gstr2b_itc"]["amount"]
    assert "PR-5" not in post["totals"]["held_pending_confirmation"]["item_ids"]


def test_same_2b_row_for_two_items_is_rejected_never_double_counted():
    with pytest.raises(ValueError, match="g:3 already assigned to PR-3"):
        _apply_confirmations_to_oracle(
            _base(), [{"item_id": "PR-3", "choice": "g:3"}, {"item_id": "PR-4", "choice": "g:3"}]
        )
    post = _apply_confirmations_to_oracle(
        _base(), [{"item_id": "PR-3", "choice": "g:3"}, {"item_id": "PR-4", "choice": "none"}]
    )
    assert post["totals"]["itc_supported_by_2b"]["amount"] == D("150")  # g:3 counted once (PR-3)
    assert post["totals"]["gstr2b_itc"]["amount"] == _base()["totals"]["gstr2b_itc"]["amount"]


def test_non_candidate_or_non_held_choice_is_rejected():
    with pytest.raises(ValueError):
        _apply_confirmations_to_oracle(_base(), [{"item_id": "PR-6", "choice": "g:3"}])
    with pytest.raises(ValueError):
        _apply_confirmations_to_oracle(_base(), [{"item_id": "PR-2", "choice": "g:2"}])


def _stop_info(code):
    return {
        "user_messages_sent": 1,
        "turn_status": "done",
        "asked_questions": [],
        "executed_action_ids": [],
        "tool_responses": [{"tool_call_id": "t1", "content": {"status": "stopped", "stop": {"code": code}}}],
    }


def test_stop_checked_by_code_not_prose():
    oracle = {"stopped": True, "code": "missing_column"}
    text = "Reconciliation stopped: gstr2b.csv is missing the required cgst column."
    kw = {"base_oracle": oracle, "oracle": oracle, "approve_mode": "all"}
    assert _check_on_screen(output_text=text, run_info=_stop_info("missing_column"), **kw) == []
    wrong = _check_on_screen(output_text=text, run_info=_stop_info("empty_file"), **kw)
    assert wrong == ["stop code 'empty_file' != oracle 'missing_column'"]
    silent = _check_on_screen(output_text="Done.", run_info=_stop_info("missing_column"), **kw)
    assert silent == ["stopped case: on-screen message does not say the run stopped"]
