"""make.ps1 batch wrappers: a script's stderr logging must never abort the wrapper; its exit code decides.

Windows PowerShell 5.1 turns redirected native stderr into ErrorRecords, and with $ErrorActionPreference = "Stop"
the first one is terminating (preflight, audit and redteam log HTTP requests on stderr). The fix is the Invoke-Py
helper in make.ps1. These tests run the helper's real text in a child powershell.exe with redirected output.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MAKE = (ROOT / "make.ps1").read_text(encoding="utf-8")
POWERSHELL = shutil.which("powershell.exe")
needs_ps = pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell not available")

BATCH_TARGETS = ("preflight", "audit", "redteam", "qa-local", "pdfs", "demo-reset")


def _target_body(name: str) -> str:
    m = re.search(rf'^    "{re.escape(name)}" \{{\r?\n(.*?)^    \}}', MAKE, re.S | re.M)
    assert m, f"target {name} not found in make.ps1"
    return m.group(1)


def _invoke_py_source() -> str:
    m = re.search(r"^function Invoke-Py \{\r?\n.*?^\}", MAKE, re.S | re.M)
    assert m, "Invoke-Py not found in make.ps1"
    return m.group(0)


def test_batch_targets_run_python_only_through_invoke_py():
    for name in (*BATCH_TARGETS, "demo-start"):
        body = _target_body(name)
        assert "Invoke-Py" in body, name
        assert "& $Py" not in body, f"{name} calls python directly (stderr would abort under Stop)"
    for name in BATCH_TARGETS[:-1]:  # all but demo-reset exit with the script's own code
        assert "exit $script:PyExit" in _target_body(name), name


def _run_ps(tmp_path: Path, body: str, code: int) -> subprocess.CompletedProcess[str]:
    script = tmp_path / "noisy.py"
    script.write_text(
        "import sys\nprint('out line')\nprint('HTTP Request: GET http://x', file=sys.stderr)\n"
        f"print('PASS | done')\nsys.exit({code})\n",
        encoding="utf-8",
    )
    ps = tmp_path / "harness.ps1"
    ps.write_text(
        f'$ErrorActionPreference = "Stop"\n$Root = "{tmp_path}"\n$Py = "{sys.executable}"\n{body}\n',
        encoding="utf-8",
    )
    # capture_output = redirected stdout/stderr: the exact condition that used to abort the wrapper.
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps)],
        capture_output=True,
        text=True,
        timeout=60,
    )


@needs_ps
@pytest.mark.parametrize("code", [0, 3])
def test_invoke_py_keeps_running_on_stderr_and_returns_script_exit_code(tmp_path, code):
    r = _run_ps(tmp_path, _invoke_py_source() + "\nInvoke-Py noisy.py\nexit $script:PyExit\n", code)
    assert r.returncode == code, (r.stdout, r.stderr)
    # PowerShell merges the two streams asynchronously, so only membership (not order) is guaranteed.
    assert sorted(r.stdout.splitlines()) == sorted(["out line", "HTTP Request: GET http://x", "PASS | done"])
    assert r.stderr == "" and "NativeCommandError" not in r.stdout


@needs_ps
def test_control_old_direct_call_loses_exit_code_on_stderr(tmp_path):
    """The pre-fix pattern: a script that PASSES (exit 0) but logs on stderr made the wrapper exit 1."""
    old = "Push-Location $Root\ntry { & $Py noisy.py 2>&1; exit $LASTEXITCODE } finally { Pop-Location }\n"
    r = _run_ps(tmp_path, old, 0)
    assert r.returncode == 1
    assert "NativeCommandError" in r.stderr
