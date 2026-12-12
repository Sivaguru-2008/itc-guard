"""Unit tests for the pure parts of scripts/setup_agent.py (no LLM, no live TrueForge)."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from helpers import REPO


def _load_setup_agent():
    spec = importlib.util.spec_from_file_location("setup_agent", REPO / "scripts" / "setup_agent.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["setup_agent"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_exact_name_matching_ignores_substring_matches():
    mod = _load_setup_agent()
    agents = [
        SimpleNamespace(id="a1", name="itc-guard-spike"),
        SimpleNamespace(id="a2", name="my-itc-guard"),
        SimpleNamespace(id="a3", name="itc-guard"),
        SimpleNamespace(id="a4", name="ITC-GUARD"),
    ]
    found = mod.find_exact_agent(agents, "itc-guard")
    assert found is not None and found.id == "a3"
    assert mod.find_exact_agent(agents[:2], "itc-guard") is None


def test_build_agent_manifest_matches_spec():
    mod = _load_setup_agent()
    instructions = (REPO / "agent" / "instructions.md").read_text(encoding="utf-8")
    manifest = mod.build_agent_manifest("gemini/gemini-3-flash-preview", instructions)

    assert manifest["model"] == {"type": "fixed", "name": "gemini/gemini-3-flash-preview"}
    assert manifest["instructions"] == instructions
    assert len(manifest["mcp_servers"]) == 1
    srv = manifest["mcp_servers"][0]
    assert srv["name"] == "itc-guard"
    assert srv["enable_tools"] == list(mod.ALLOWED_MCP_TOOLS)
    assert srv["require_approval_for_tools"] == ["send_vendor_email", "post_journal_entry"]
    assert srv["preload"] is True

    cfg = manifest["config"]
    assert cfg["generative_ui"] == {"enabled": True}
    assert cfg["ask_user_questions"] == {"enabled": True}
    assert cfg["dynamic_sub_agents"] == {"enabled": False}
    assert cfg["sandbox"] == {"enabled": False}
    assert cfg["memory"] == {"enabled": False}
    assert cfg["web_search"] == {"enabled": False}
    assert cfg["iteration_limit"] == 30


def test_missing_itc_model_exits_cleanly_without_traceback(tmp_path: Path):
    env = dict(os.environ)
    env.pop("ITC_MODEL", None)
    empty_env = tmp_path / ".env"
    empty_env.write_text("# empty\n", encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "setup_agent.py"), "--env-file", str(empty_env)],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2
    assert "ITC_MODEL is not set" in proc.stderr
    assert "Traceback" not in proc.stderr
