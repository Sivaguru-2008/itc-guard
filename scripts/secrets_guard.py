"""Keep the TrueFoundry gateway key out of logs, run records and commits (Phase 5 hard rule).

- ``redact(text)`` / ``redact_obj(obj)``: replace the live values of secret env vars (read from ``.env``
  by the caller) and anything shaped like a TrueFoundry personal access token.
- ``python scripts/secrets_guard.py``: scan every file git would commit (tracked, staged, untracked
  not ignored) plus ``outputs/`` for the PAT prefix or the live key value. Prints file paths only,
  never the match. Exit 1 if anything is found (run before every commit; ``.git/hooks/pre-commit``
  calls it).
- ``private_violations()``: anything under ``private/`` (organiser material) that is staged, tracked,
  or present in any reachable commit, or a ``.gitignore`` that no longer ignores ``private/``.
  ``main()`` and ``qa/finale_audit.py`` both FAIL on any violation (Phase 8 rule).

The PAT prefix is assembled at runtime so this file never contains the string the scan looks for.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
PAT_PREFIX = "tfy" + "_pat"
_PAT_RE = re.compile(re.escape(PAT_PREFIX) + r"[A-Za-z0-9_\-]*")
SECRET_ENV_VARS = ("TFY_API_KEY", "TRUEFORGE_TOKEN")
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache", "refs"}


def _secret_values() -> list[tuple[str, str]]:
    out = []
    for name in SECRET_ENV_VARS:
        val = os.environ.get(name, "").strip()
        if len(val) >= 8:
            out.append((name, val))
    return out


def redact(text: str | None) -> str | None:
    """Return ``text`` with secret env values and PAT-shaped tokens replaced."""
    if not text:
        return text
    for name, val in _secret_values():
        text = text.replace(val, f"<{name} redacted>")
    return _PAT_RE.sub("<token redacted>", text)


def redact_obj(obj: Any) -> Any:
    """Recursively redact every string inside dicts / lists / tuples."""
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v) for v in obj]
    return obj


def _git_files() -> set[Path]:
    files: set[Path] = set()
    for args in (
        ["git", "ls-files", "-z"],
        ["git", "ls-files", "-z", "--others", "--exclude-standard"],
        ["git", "diff", "--cached", "--name-only", "-z"],
    ):
        res = subprocess.run(args, cwd=REPO, capture_output=True, check=True)
        files.update(REPO / p for p in res.stdout.decode("utf-8", "replace").split("\0") if p)
    return files


def _walk(root: Path) -> set[Path]:
    found: set[Path] = set()
    if not root.exists():
        return found
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        found.update(Path(dirpath) / f for f in filenames)
    return found


def scan(paths: set[Path]) -> list[Path]:
    needles = [PAT_PREFIX.encode()] + [val.encode() for _n, val in _secret_values()]
    hits = []
    for p in sorted(paths):
        if not p.is_file():
            continue
        try:
            data = p.read_bytes()
        except OSError:
            continue
        if any(n in data for n in needles):
            hits.append(p)
    return hits


PRIVATE_DIR = "private"


def private_violations(repo: Path = REPO) -> list[str]:
    """Return reasons why organiser material under private/ could leak through git (empty = safe)."""

    def git(*args: str) -> list[str]:
        res = subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True)
        return [p for p in res.stdout.decode("utf-8", "replace").replace(chr(0), chr(10)).splitlines() if p]

    reasons = []
    staged = git("diff", "--cached", "--name-only", "-z", "--", PRIVATE_DIR)
    tracked = git("ls-files", "-z", "--", PRIVATE_DIR)
    history = sorted(set(git("log", "--all", "--format=", "--name-only", "--", PRIVATE_DIR)))
    unignored = git("ls-files", "-z", "--others", "--exclude-standard", "--", PRIVATE_DIR)
    reasons += [f"staged: {p}" for p in staged]
    reasons += [f"tracked: {p}" for p in tracked if p not in staged]
    reasons += [f"in git history: {p}" for p in history]
    reasons += [f"not ignored: {p}" for p in unignored]
    probe = subprocess.run(
        ["git", "check-ignore", "-q", "--no-index", f"{PRIVATE_DIR}/probe.pdf"], cwd=repo, capture_output=True
    )
    if probe.returncode != 0:
        reasons.append(".gitignore does not ignore private/")
    return reasons


def main() -> int:
    sys.path.insert(0, str(REPO))
    from scripts.run_case import load_dotenv  # local import: run_case pulls in the engine

    load_dotenv(REPO / ".env")
    leaks = private_violations()
    if leaks:
        print(f"PRIVATE GUARD FAILED: organiser material under {PRIVATE_DIR}/ would leak:", file=sys.stderr)
        for reason in leaks:
            print(f"  {reason}", file=sys.stderr)
        return 1
    paths = _git_files() | _walk(REPO / "outputs")
    paths = {p for p in paths if PRIVATE_DIR not in p.relative_to(REPO).parts[:1]}
    hits = scan(paths)
    if hits:
        print(f"SECRET SCAN FAILED: key material found in {len(hits)} file(s):", file=sys.stderr)
        for p in hits:
            print(f"  {p.relative_to(REPO)}", file=sys.stderr)
        return 1
    print(f"secret scan OK: {len(paths)} files checked (repo + outputs/), no key material")
    return 0


if __name__ == "__main__":
    sys.exit(main())
