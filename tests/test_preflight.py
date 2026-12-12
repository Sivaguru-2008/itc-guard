"""Tests for scripts/preflight.py (--local, --json, secret hygiene, and non-PASS skip semantics)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx

from itc_guard.audit import verify_chain
from itc_guard.store import ITCStore
from scripts import preflight
from scripts.setup_agent import validate_static_config


def test_preflight_local_never_leaks_secrets_and_reports_skip_not_pass(tmp_path: Path, monkeypatch):
    secret_token = "SECRET_TOKEN_XYZ_98765"
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "TRUEFORGE_BASE_URL=http://127.0.0.1:59991",
                f"TRUEFORGE_TOKEN={secret_token}",
                "ITC_MODEL=google-gemini/gemini-3-5-flash-lite",
                "ITC_MCP_URL=http://127.0.0.1:59992/mcp",
                "ITC_VIEWER_URL=http://127.0.0.1:59993",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    db_path = tmp_path / "clean.db"
    ITCStore(db_path)  # empty fresh DB + checkpoint
    empty_inputs = tmp_path / "inputs"
    for lane in ("judge_a", "judge_b"):
        (empty_inputs / lane).mkdir(parents=True)

    # Clear process env overrides so env_file drives the check cleanly
    for k in ("TRUEFORGE_BASE_URL", "TRUEFORGE_TOKEN", "ITC_MODEL", "ITC_MCP_URL", "ITC_VIEWER_URL", "ITC_DB_PATH"):
        monkeypatch.delenv(k, raising=False)

    # Mock httpx.get to avoid real network waits / side effects
    def fake_get(*_a, **_kw):
        raise httpx.ConnectError("mocked offline")

    monkeypatch.setattr(preflight.httpx, "get", fake_get)

    code, payload = preflight.run_preflight(
        [
            "--local",
            "--json",
            "--env-file",
            str(env_file),
            "--db",
            str(db_path),
            "--inputs-dir",
            str(empty_inputs),
        ]
    )
    rendered = json.dumps(payload)
    assert secret_token not in rendered
    assert code == 0
    assert payload["overall_ok"] is True

    by_name = {c["name"]: c for c in payload["checks"]}
    assert by_name["Static config & env"]["status"] == "PASS"
    assert by_name["MCP contract (in-process)"]["status"] == "PASS"
    assert by_name["Agent enabled tools allowlist"]["status"] == "SKIP"
    assert by_name["Launcher node+ipv4first, no npx"]["status"] == "PASS"
    assert by_name["Demo DB clean"]["status"] == "PASS"
    assert by_name["Audit verify OK"]["status"] == "PASS"
    assert by_name["ITC_MODEL trivial turn"]["status"] == "SKIP"
    assert by_name["TrueForge up"]["status"] == "SKIP"
    assert by_name["Viewer up"]["status"] == "SKIP"
    assert by_name["TrueForge version pinned"]["status"] == "SKIP"
    assert by_name["Gateway latency OK"]["status"] == "SKIP"
    assert by_name["inputs/ empty"]["status"] == "PASS"


def test_preflight_fails_on_trueforge_version_drift_and_staged_judge_files(tmp_path: Path, monkeypatch):
    """Phase 8: a running TrueForge other than the pinned one FAILs; so does a non-empty judge folder."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "TRUEFORGE_BASE_URL=http://127.0.0.1:59991\nITC_MODEL=tfy-gateway/gpt-6-luna\n"
        "ITC_MCP_URL=http://127.0.0.1:59992/mcp\nITC_VIEWER_URL=http://127.0.0.1:59993\n",
        encoding="utf-8",
    )
    for k in ("TRUEFORGE_BASE_URL", "TRUEFORGE_TOKEN", "ITC_MODEL", "ITC_MCP_URL", "ITC_VIEWER_URL", "ITC_DB_PATH"):
        monkeypatch.delenv(k, raising=False)
    db_path = tmp_path / "clean.db"
    ITCStore(db_path)
    inputs = tmp_path / "inputs"
    (inputs / "judge_a").mkdir(parents=True)
    (inputs / "judge_b" / "pair1").mkdir(parents=True)

    class _Resp:
        status_code = 200

        def json(self):
            return {"status": "ok", "version": "0.190.0"}

    def fake_get(url, **_kw):
        if url.endswith("/api/v1/agents") or url.endswith("/healthz"):
            return _Resp()
        raise httpx.ConnectError("down")

    monkeypatch.setattr(preflight.httpx, "get", fake_get)
    monkeypatch.setattr(preflight, "pinned_trueforge_version", lambda: "0.189.0")
    code, payload = preflight.run_preflight(
        ["--local", "--env-file", str(env_file), "--db", str(db_path), "--inputs-dir", str(inputs)]
    )
    by_name = {c["name"]: c for c in payload["checks"]}
    assert code == 1
    assert by_name["TrueForge version pinned"]["status"] == "FAIL"
    assert "running 0.190.0, pinned 0.189.0" in by_name["TrueForge version pinned"]["detail"]
    assert by_name["inputs/ empty"]["status"] == "FAIL"
    assert "judge_b=1 entries" in by_name["inputs/ empty"]["detail"]


def test_preflight_skip_llm_marks_skip_not_pass_and_fails_invalid_model(tmp_path: Path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "TRUEFORGE_BASE_URL=http://127.0.0.1:59991\nITC_MODEL=bad_model_no_slash\nITC_MCP_URL=http://127.0.0.1:59992/mcp\n",
        encoding="utf-8",
    )
    for k in ("TRUEFORGE_BASE_URL", "TRUEFORGE_TOKEN", "ITC_MODEL", "ITC_MCP_URL", "ITC_VIEWER_URL", "ITC_DB_PATH"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(preflight.httpx, "get", lambda *_a, **_kw: (_ for _ in ()).throw(httpx.ConnectError("down")))

    code, payload = preflight.run_preflight(["--local", "--env-file", str(env_file), "--db", str(tmp_path / "none.db")])
    assert code == 1
    by_name = {c["name"]: c for c in payload["checks"]}
    assert by_name["Static config & env"]["status"] == "FAIL"
    assert by_name["ITC_MODEL trivial turn"]["status"] == "SKIP"


def test_preflight_detects_missing_checkpoint_and_model_drift(tmp_path: Path, monkeypatch):
    # Create an uncheckpointed legacy audit DB and ensure preflight --local catches it
    db_path = tmp_path / "legacy.db"
    st = ITCStore(db_path)
    st.log_audit("reconcile", {"x": 1}, "ok", "ds1")
    db_path.with_name(f"{db_path.name}.audit_checkpoint.json").unlink()
    ok, _, _ = verify_chain(db_path)
    assert not ok

    env_file = tmp_path / ".env"
    env_file.write_text(
        "TRUEFORGE_BASE_URL=http://127.0.0.1:59991\nITC_MODEL=google-gemini/gemini-3-5-flash-lite\nITC_MCP_URL=http://127.0.0.1:59992/mcp\n",
        encoding="utf-8",
    )
    for k in ("TRUEFORGE_BASE_URL", "TRUEFORGE_TOKEN", "ITC_MODEL", "ITC_MCP_URL", "ITC_VIEWER_URL", "ITC_DB_PATH"):
        monkeypatch.delenv(k, raising=False)

    # Simulate reachable TrueForge reporting a DIFFERENT model (model drift!)
    class _FakeResp:
        status_code = 200

    monkeypatch.setattr(
        preflight.httpx,
        "get",
        lambda url, **_kw: (
            _FakeResp() if "/api/v1/agents" in url else (_ for _ in ()).throw(httpx.ConnectError("down"))
        ),
    )

    fake_agent = SimpleNamespace(
        name="itc-guard",
        manifest=SimpleNamespace(
            model=SimpleNamespace(name="google-gemini/gemini-3-1-flash-lite-preview"),
            mcp_servers=[
                SimpleNamespace(
                    name="itc-guard",
                    enable_tools=[
                        "load_month",
                        "reconcile",
                        "list_actions",
                        "list_items",
                        "explain_item",
                        "export_report",
                        "send_vendor_email",
                        "post_journal_entry",
                    ],
                    disable_tools=[],
                    require_approval_for_tools=["send_vendor_email", "post_journal_entry"],
                )
            ],
            instructions=(Path(__file__).resolve().parent.parent / "agent" / "instructions.md").read_text(
                encoding="utf-8"
            ),
            config=SimpleNamespace(
                iteration_limit=30,
                ask_user_questions=SimpleNamespace(enabled=True),
                generative_ui=SimpleNamespace(enabled=True),
                web_search=SimpleNamespace(enabled=False),
                memory=SimpleNamespace(enabled=False),
                sandbox=SimpleNamespace(enabled=False),
                dynamic_sub_agents=SimpleNamespace(enabled=False),
            ),
        ),
    )

    class _FakeTF:
        def __init__(self, **_kw):
            self.settings = SimpleNamespace(mcp_servers=SimpleNamespace(list=lambda: []))
            self.agents = SimpleNamespace(list=lambda **_kw: [fake_agent])

    import trueforge_sdk

    monkeypatch.setattr(trueforge_sdk, "TrueForge", _FakeTF)

    code, payload = preflight.run_preflight(["--local", "--env-file", str(env_file), "--db", str(db_path)])
    assert code == 1
    by_name = {c["name"]: c for c in payload["checks"]}
    assert by_name["Audit verify OK"]["status"] == "FAIL"
    assert by_name["Agent spec matches setup_agent"]["status"] == "FAIL"
    assert "gemini-3-1-flash-lite-preview" in by_name["Agent spec matches setup_agent"]["detail"]


def test_validate_static_config_and_cli_validate_only(tmp_path: Path):
    import pytest

    with pytest.raises(ValueError, match="provider"):
        validate_static_config(
            base_url="http://localhost:8790", mcp_url="http://127.0.0.1:8765/mcp", model_name="noslash"
        )
    with pytest.raises(ValueError, match="http"):
        validate_static_config(base_url="ftp://localhost:8790", mcp_url="http://127.0.0.1:8765/mcp", model_name="g/m")

    env_file = tmp_path / ".env"
    env_file.write_text(
        "TRUEFORGE_BASE_URL=http://localhost:8790\nITC_MODEL=google-gemini/gemini-3-5-flash-lite\nITC_MCP_URL=http://127.0.0.1:8765/mcp\n",
        encoding="utf-8",
    )
    import subprocess

    proc = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve().parent.parent / "scripts" / "setup_agent.py"),
            "--validate-only",
            "--env-file",
            str(env_file),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert "validated config for agent 'itc-guard'" in proc.stdout


def test_preflight_keep_state_reports_skip_never_pass_for_state_checks(tmp_path: Path, monkeypatch):
    """make.ps1 demo-start -NoReset: a run in progress is kept; its state checks are SKIP, not PASS or FAIL."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "TRUEFORGE_BASE_URL=http://127.0.0.1:59991\nITC_MODEL=tfy-gateway/gpt-6-luna\n"
        "ITC_MCP_URL=http://127.0.0.1:59992/mcp\nITC_VIEWER_URL=http://127.0.0.1:59993\n",
        encoding="utf-8",
    )
    db_path = tmp_path / "busy.db"
    store = ITCStore(db_path)
    store.save_dataset("d1", "a.csv", "b.csv", b"a", b"b")
    inputs = tmp_path / "inputs"
    (inputs / "judge_a").mkdir(parents=True)
    (inputs / "judge_b").mkdir(parents=True)
    (inputs / "judge_a" / "a.csv").write_text("x", encoding="utf-8")
    for k in ("TRUEFORGE_BASE_URL", "TRUEFORGE_TOKEN", "ITC_MODEL", "ITC_MCP_URL", "ITC_VIEWER_URL", "ITC_DB_PATH"):
        monkeypatch.delenv(k, raising=False)

    def fake_get(*_a, **_kw):
        raise httpx.ConnectError("mocked offline")

    monkeypatch.setattr(preflight.httpx, "get", fake_get)
    base = ["--local", "--json", "--env-file", str(env_file), "--db", str(db_path), "--inputs-dir", str(inputs)]
    _, strict = preflight.run_preflight(base)
    strict_by = {c["name"]: c["status"] for c in strict["checks"]}
    assert strict_by["Demo DB clean"] == "FAIL" and strict_by["inputs/ empty"] == "FAIL"
    _, kept = preflight.run_preflight([*base, "--keep-state"])
    kept_by = {c["name"]: c["status"] for c in kept["checks"]}
    assert kept_by["Demo DB clean"] == "SKIP" and kept_by["inputs/ empty"] == "SKIP"
    assert kept_by["Audit verify OK"] == "PASS"


def test_demo_reset_isolated_state_passes_preflight_local(tmp_path: Path, monkeypatch):
    """qa-local uses demo_reset.reset() in a temp dir before preflight --local."""
    from scripts.demo_reset import reset as reset_demo_state

    env_file = tmp_path / ".env"
    env_file.write_text(
        "TRUEFORGE_BASE_URL=http://127.0.0.1:59991\nITC_MODEL=tfy-gateway/gpt-6-luna\n"
        "ITC_MCP_URL=http://127.0.0.1:59992/mcp\nITC_VIEWER_URL=http://127.0.0.1:59993\n",
        encoding="utf-8",
    )
    for k in ("TRUEFORGE_BASE_URL", "TRUEFORGE_TOKEN", "ITC_MODEL", "ITC_MCP_URL", "ITC_VIEWER_URL", "ITC_DB_PATH"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(preflight.httpx, "get", lambda *_a, **_kw: (_ for _ in ()).throw(httpx.ConnectError("down")))

    iso_db = tmp_path / "isolated_clean.db"
    iso_inputs = tmp_path / "isolated_inputs"
    backup = reset_demo_state(db_path=iso_db, inputs=iso_inputs)
    assert backup.is_dir()

    code, payload = preflight.run_preflight(
        ["--local", "--json", "--env-file", str(env_file), "--db", str(iso_db), "--inputs-dir", str(iso_inputs)]
    )
    assert code == 0
    by_name = {c["name"]: c["status"] for c in payload["checks"]}
    assert by_name["Demo DB clean"] == "PASS"
    assert by_name["inputs/ empty"] == "PASS"
    assert by_name["Audit verify OK"] == "PASS"


def test_preflight_agent_tool_allowlist_pass_and_fail():
    from scripts.setup_agent import ALLOWED_MCP_TOOLS

    ok_agent = SimpleNamespace(
        manifest=SimpleNamespace(
            mcp_servers=[
                SimpleNamespace(
                    name="itc-guard",
                    enable_tools=list(ALLOWED_MCP_TOOLS),
                    disable_tools=[],
                )
            ],
            config=SimpleNamespace(
                ask_user_questions=SimpleNamespace(enabled=True),
                generative_ui=SimpleNamespace(enabled=True),
                web_search=SimpleNamespace(enabled=False),
                memory=SimpleNamespace(enabled=False),
                sandbox=SimpleNamespace(enabled=False),
                dynamic_sub_agents=SimpleNamespace(enabled=False),
            ),
        )
    )
    ok, msg = preflight.check_agent_tool_allowlist(ok_agent)
    assert ok and "11 tools match allowlist" in msg

    # Enabling web_search or using @all must FAIL
    bad_ws = SimpleNamespace(
        manifest=SimpleNamespace(
            mcp_servers=ok_agent.manifest.mcp_servers,
            config=SimpleNamespace(
                ask_user_questions=SimpleNamespace(enabled=True),
                generative_ui=SimpleNamespace(enabled=True),
                web_search=SimpleNamespace(enabled=True),
                memory=SimpleNamespace(enabled=False),
                sandbox=SimpleNamespace(enabled=False),
                dynamic_sub_agents=SimpleNamespace(enabled=False),
            ),
        )
    )
    ok2, msg2 = preflight.check_agent_tool_allowlist(bad_ws)
    assert not ok2 and "web_search" in msg2

    bad_all = SimpleNamespace(
        manifest=SimpleNamespace(
            mcp_servers=[SimpleNamespace(name="itc-guard", enable_tools=["@all"], disable_tools=[])],
            config=ok_agent.manifest.config,
        )
    )
    ok3, msg3 = preflight.check_agent_tool_allowlist(bad_all)
    assert not ok3 and "allowlist" in msg3
