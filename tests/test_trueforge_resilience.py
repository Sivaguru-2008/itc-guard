"""scripts/trueforge_resilience.cjs: DNS and dropped-connection retries for the pinned TrueForge's model calls.

Each scenario runs tests/node/resilience_harness.cjs in node, with and without the preload. HTTP scenarios go through
TrueForge's own outbound fetch (trueforge-core ssrfGuard.js createOutboundFetch, the model call path) against a local
server, so the "without" runs reproduce the live errors in outputs/trueforge.log and the "with" runs show the fix.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest
from helpers import REPO

HARNESS = REPO / "tests" / "node" / "resilience_harness.cjs"
CORE = REPO / "tools" / "trueforge" / "node_modules" / "@truefoundry" / "trueforge-core"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None or not CORE.is_dir(), reason="needs node and tools/trueforge installed"
)


def run(scenario: str, preload: bool = True) -> dict:
    args = ["node", str(HARNESS), scenario] + ([] if preload else ["--no-preload"])
    proc = subprocess.run(args, capture_output=True, text=True, timeout=60, cwd=REPO)
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
    assert proc.returncode == 0 and lines, (proc.returncode, proc.stdout, proc.stderr)
    return json.loads(lines[-1])


def test_dns_failure_is_retried_until_it_resolves():
    assert run("dns_retry") == {"address": "104.18.10.241", "family": 4, "calls": 3}
    assert run("dns_retry", preload=False) == {"error": "ENOTFOUND", "calls": 1}


def test_dns_outage_falls_back_to_the_last_good_answer():
    got = run("dns_cache_fallback")
    assert got["second"] == got["first"] == {"address": [{"address": "104.18.10.241", "family": 4}]}
    assert got["calls"] == 6  # 1 + 5 retries, then the cached answer
    assert run("dns_cache_fallback", preload=False)["second"] == {"error": "EAI_AGAIN"}


def test_dns_never_resolved_still_fails_after_bounded_retries():
    assert run("dns_permanent") == {"error": "ENOTFOUND", "calls": 6}


def test_localhost_lookups_pass_straight_through():
    assert run("dns_localhost") == {"error": "ENOTFOUND", "calls": 1}


def test_users_live_error_getaddrinfo_enotfound_on_the_model_call_is_fixed():
    assert run("http_dns_blip") == {"status": 200, "requests": 1, "dnsCalls": 3}
    assert run("http_dns_blip", preload=False) == {"error": "ENOTFOUND", "requests": 0, "dnsCalls": 1}


def test_gateway_dropping_the_connection_is_replayed_with_the_same_body():
    got = run("http_dropped_then_ok")
    assert got["status"] == 200 and got["requests"] == 3 and got["sameBody"] is True
    assert run("http_dropped_then_ok", preload=False)["error"] == "UND_ERR_SOCKET"  # "other side closed"


def test_gateway_502_is_retried():
    got = run("http_502_then_ok")
    assert got["status"] == 200 and got["requests"] == 2
    assert run("http_502_then_ok", preload=False)["status"] == 502


def test_retries_are_bounded():
    assert run("http_always_dropped") == {"error": "UND_ERR_SOCKET", "requests": 5, "sameBody": True}


def test_hosts_outside_the_gateway_list_are_never_replayed():
    # The MCP server (127.0.0.1) executes tools: it must never see a replayed request.
    assert run("http_host_not_listed") == {"error": "UND_ERR_SOCKET", "requests": 1, "sameBody": True}


def test_an_aborted_turn_stops_retrying():
    assert run("http_aborted") == {"error": "AbortError", "requests": 1, "sameBody": True}


def test_launcher_preloads_the_resilience_layer():
    ps1 = (REPO / "scripts" / "start_trueforge.ps1").read_text(encoding="utf-8")
    assert "trueforge_resilience.cjs" in ps1 and "'-r'" in ps1
    assert "MODEL_HTTP_HEADERS_TIMEOUT_MS = '120000'" in ps1
