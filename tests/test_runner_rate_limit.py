"""Unit tests for Phase 4B rate-limit detection and Retry-After parsing in scripts/run_case.py."""

from __future__ import annotations

from scripts.run_case import (
    _match_question_item_id,
    is_daily_quota_error,
    is_rate_limit_error,
    parse_retry_after_seconds,
)


def test_is_rate_limit_error_detects_429_and_rate_limit_messages():
    assert is_rate_limit_error("[Model Error] Request failed (429): Rate limit reached")
    assert is_rate_limit_error("rate_limit_exceeded on tokens per minute")
    assert is_rate_limit_error("HTTP 429 Too Many Requests")
    assert not is_rate_limit_error("[Model Error] Request failed (400): unsupported reasoning_content")
    assert not is_rate_limit_error("")
    assert not is_rate_limit_error(None)


def test_parse_retry_after_seconds_parses_groq_and_header_formats():
    msg = "Limit 7000, Used 3288, Requested 5477. Please try again in 15.128571428s. Need more tokens?"
    secs = parse_retry_after_seconds(msg)
    assert secs is not None and 16.0 <= secs <= 16.2

    mins_secs = parse_retry_after_seconds("Please try again in 1m12.5s.")
    assert mins_secs == 73.5

    header_secs = parse_retry_after_seconds("Retry-After: 15")
    assert header_secs == 16.0

    gemini_secs = parse_retry_after_seconds("Please retry in 14.37s.")
    assert gemini_secs is not None and 15.3 <= gemini_secs <= 15.4

    assert parse_retry_after_seconds("some unrelated error") is None
    assert parse_retry_after_seconds(None) is None


def test_is_daily_quota_error_and_item_id_word_boundary():
    assert is_daily_quota_error("Generate content requests per day limit exceeded. Please retry in 17h54m17s.")
    assert not is_daily_quota_error("Please try again in 15.1s")

    answers = {"PR-40": "none", "PR-407": "gstr2b.csv:176"}
    assert _match_question_item_id("Ambiguous match for item PR-407 (tax 123)", answers) == "PR-407"
    assert _match_question_item_id("Ambiguous match for item PR-40 (tax 123)", answers) == "PR-40"
    assert _match_question_item_id("Probable match PR-501", {}) == "PR-501"
    assert _match_question_item_id("Is purchase_register.csv:17 a match for gstr2b.csv:15?", {}) == "PR-17"
