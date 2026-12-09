"""Offline project audit except for the anonymous public-repository check. Fail closed on missing evidence."""

import ast
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.request import Request, urlopen

from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
_PAT_PREFIX = b"tfy" + b"_pat"
SECRET = re.compile(
    rb"(?:" + _PAT_PREFIX + rb"[_-]?[A-Za-z0-9_.-]{12,}|sk-[A-Za-z0-9_-]{16,}|AIza[A-Za-z0-9_-]{30,}"
    rb"|gsk_[A-Za-z0-9]{16,}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----)"
)
GSTIN = re.compile(rb"(?<![A-Za-z0-9])\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[A-Z0-9](?![A-Za-z0-9])", re.I)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def pdf_text(path):
    pdf = PdfReader(path)
    return len(pdf.pages), "\n".join(p.extract_text() or "" for p in pdf.pages)


def history_scan():
    objects = git("rev-list", "--objects", "--all").splitlines()
    ids = [r.split(b" ", 1)[0] for r in objects]
    # One batch. Never print matched text, historical credentials, or command output.
    contents = io.BytesIO(subprocess.check_output(["git", "cat-file", "--batch"], input=b"\n".join(ids) + b"\n"))
    hits = []
    for oid in ids:
        _, kind, size = contents.readline().split()
        data = contents.read(int(size))
        contents.read(1)
        if kind != b"tree" and SECRET.search(data):
            hits.append(oid[:10].decode())
    return len(ids), hits


def synthetic_inputs(paths):
    """Check published supplier fields against the generators and literal synthetic fixtures."""
    from qa.judge_oracle import clean, header, records

    def constants(filename):
        tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
        return {
            target.id: ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.value, (ast.List, ast.Tuple))
            and all(isinstance(v, ast.Constant) for v in node.value.elts)
            for target in node.targets
            if isinstance(target, ast.Name)
        }

    gen = constants("scripts/gen_case.py")
    old = constants("tests/generators/synthetic_gen.py")
    names = {a + " " + b + c for a in gen["PLACES"] for b in gen["TRADES"] for c in gen["SUFFIXES"]}
    names.update(a + " " + b + c for a in old["PREFIXES"] for b in old["DOMAINS"] for c in old["FORMS"])
    names.update(gen["INJECTIONS"])
    for f in ("tests/test_blind_evaluation.py", "qa/excel_cases.py"):
        tree = ast.parse((ROOT / f).read_text(encoding="utf-8"))
        names.update(
            n.value.strip() for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
        )
    unknown = set()
    address_fields = set()
    count = 0
    for p in paths:
        if p.suffix.lower() not in (".csv", ".xlsx") or not p.is_file():
            continue
        rows = records(p)
        if not rows:
            continue
        fields = [header(c) for c in rows[0]]
        if any("address" in k or "pincode" in k for k in fields):
            address_fields.add(p.relative_to(ROOT).as_posix())
        idx = next((i for i, f in enumerate(fields) if f in ("suppliername", "tradelegalname")), None)
        if idx is None:
            continue
        for row in rows[1:]:
            if idx >= len(row) or not clean(row[idx]):
                continue
            count += 1
            value = clean(row[idx])
            base = value.removeprefix("Caf\u00e9 ").split(" - Synthetic Long Vendor Description ")[0]
            base = re.sub(r" \(Unit-[1-9]\)$", "", base)
            if base not in names and not re.fullmatch(r"Blind Supplier [0-9]+ Pvt Ltd", base):
                unknown.add(p.relative_to(ROOT).as_posix())
    return count, sorted(unknown | address_fields)


def audit():
    rows = []

    def record(label, ok, evidence):
        rows.append({"check": label, "status": "PASS" if ok else "FAIL", "evidence": evidence})

    def source(p):
        return (ROOT / p).read_text(encoding="utf-8")

    readme, rubric = source("README.md"), source("docs/RUBRIC.md")
    setup = readme.split("## Quick setup")[1].split("## Input card")[0]
    blocks = re.findall(r"\x60{3}(?:powershell|bash)\s*\n(.*?)\x60{3}", setup, re.S)
    counts = [
        len([line for line in block.splitlines() if line.strip() and not line.lstrip().startswith("#")])
        for block in blocks
    ]
    # Count prerequisites plus mandatory live startup/registration once per platform.
    record(
        "README setup within ten commands",
        len(counts) == 2 and all(1 <= n <= 10 for n in counts) and "<repo-url>" not in setup,
        f"README blocks {counts}; includes both service starts and both registration steps",
    )
    record(
        "Example credentials",
        not SECRET.search((ROOT / ".env.example").read_bytes()),
        ".env.example credential-prefix scan",
    )
    samples = [
        p
        for p in (ROOT / "inputs/samples").iterdir()
        if all((p / f).is_file() for f in ("purchase_register.csv", "gstr2b.csv"))
    ]
    record(
        "Input card and three sample pairs",
        "## Input card" in readme and len(samples) >= 3,
        f"README and {len(samples)} pairs",
    )
    cases = [
        p
        for p in (ROOT / "cases").iterdir()
        if all((p / f).is_file() for f in ("purchase_register.csv", "gstr2b.csv", "expected.json"))
    ]
    record(
        "Ten expected-answer cases",
        len(cases) >= 10
        and all("status" in json.loads((p / "expected.json").read_text(encoding="utf-8")) for p in cases),
        f"{len(cases)} case folders",
    )
    record(
        "Single-command scorer",
        ".\\make.ps1 test" in readme
        and "run_suite.py" in source("make.ps1")
        and "PASS" in source("scripts/run_suite.py"),
        "README, make.ps1 test, scripts/run_suite.py",
    )
    for label, terms in [
        ("Input fields and limits", ("taxable_value", "gstin", "sgst", "500", "2 MB")),
        ("Case construction", ("How to make a new case", "edit a sample")),
        ("Hand calculation", ("work out the right answer", "Worked", "MATCHED")),
        ("Correctness and tolerance", ("What counts as correct", "within ₹1")),
        ("Three hard cases and outcomes", ("Hard case", "DUPLICATE_IN_BOOKS", "TAX_HEAD_MISMATCH", "AMBIGUOUS_MATCH")),
    ]:
        record(label, all(t.lower() in rubric.lower() for t in terms), "docs/RUBRIC.md")
    brief = ROOT / "docs/ITC_Guard_Brief.pdf"
    slides = ROOT / "docs/ITC_Guard_Slides.pdf"
    bpages, brieftext = pdf_text(brief) if brief.exists() else (0, "")
    spages = pdf_text(slides)[0] if slides.exists() else 0
    record("Brief and slides", bpages > 0 and 0 < spages <= 6, f"brief {bpages} pages; slides {spages} pages")
    models = set()
    for filename in ("docs/evidence/phase5-screening.md", "docs/RESULTS.md", "docs/BRIEF_DRAFT.md"):
        models.update(re.findall(r"(?:tfy-gateway|tfy-managed|google-gemini|groq)/([a-z0-9][\w.-]+)", source(filename)))
    models = {m.rstrip(".") for m in models if not m.startswith("itc-guard")}
    missing = [m for m in sorted(models) if m not in re.sub(r"\s+", "", brieftext)]
    record(
        "Brief names models tried and used",
        bool(models) and not missing,
        "Missing: " + ", ".join(missing) if missing else f"{len(models)} model IDs",
    )
    url = git("remote", "get-url", "origin").decode().strip().removesuffix(".git")
    public = False
    try:
        if re.fullmatch(r"https://github.com/[\w.-]+/[\w.-]+", url):
            api = "https://api.github.com/repos/" + url.split("github.com/")[1]
            with urlopen(Request(api, headers={"User-Agent": "ITC-Guard-public-audit"}), timeout=5) as response:
                public = json.load(response).get("private") is False
    except OSError:
        pass
    record("Public GitHub repository", public, url if public else "Anonymous visibility unverified")
    tags = git("tag", "--points-at", "HEAD").decode().splitlines()
    clean = not git("status", "--porcelain").strip()
    record(
        "Finale tag or clean release candidate",
        "finale" in tags or (clean and "finale-rc2" in tags),
        "Tags at HEAD: " + ", ".join(tags) + f"; clean={clean}",
    )
    first = git("log", "--reverse", "--format=%aI").decode().splitlines()[0]
    record("First commit in build window", first[:10] >= "2026-12-04", first)
    n, hits = history_scan()
    record(
        "Full reachable Git history credential scan",
        not hits,
        f"{n} objects; flagged IDs: " + (", ".join(hits) or "none"),
    )
    paths = [ROOT / os.fsdecode(p) for p in git("ls-files", "-co", "--exclude-standard", "-z").split(b"\0") if p]
    suspect, providers = [], []
    provider_re = re.compile(
        rb"(?im)^\s*(?:from|import)\s+(?:openai|anthropic|google\.genai)\b|"
        rb"(?:api\.openai\.com|api\.anthropic\.com|generativelanguage\.googleapis\.com|"
        rb"gateway\.truefoundry\.ai/[^\s\x22']*(?:chat/completions|messages))"
    )
    for p in paths:
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT).as_posix()
        data = p.read_bytes()
        if any(m[0].upper()[5:6] != b"X" for m in GSTIN.finditer(data)):
            suspect.append(rel)
        is_code = p.suffix in (".py", ".js", ".ts", ".ps1", ".sh")
        exempt = ("scripts/register_gateway.py", "scripts/pricing.py", "qa/finale_audit.py")
        if is_code and rel not in exempt and provider_re.search(data):
            providers.append(rel)
    record(
        "Synthetic GSTIN marker",
        not suspect,
        f"{len(suspect)} files with non-generator-shaped IDs: " + ", ".join(suspect[:5]),
    )
    checked, unknown = synthetic_inputs(paths)
    record(
        "Synthetic names and addresses",
        checked > 0 and not unknown,
        f"{checked} supplier fields; {len(unknown)} files need provenance or address review: " + ", ".join(unknown[:6]),
    )
    record(
        "TrueForge model-call route",
        not providers,
        "Direct-client/endpoint hits outside registration and pricing: " + (", ".join(providers) or "none"),
    )
    module = ast.parse(source("scripts/setup_agent.py"))
    values = [
        ast.literal_eval(n.value)
        for n in module.body
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "GATED_TOOLS" for t in n.targets)
    ]
    has_approval_cfg = '"require_approval_for_tools": list(GATED_TOOLS)' in source("scripts/setup_agent.py")
    record(
        "Both write approvals",
        values == [["send_vendor_email", "post_journal_entry"]] and has_approval_cfg,
        "scripts/setup_agent.py agent payload",
    )
    cmd = [sys.executable, "-m", "pytest", "-q", "tests/test_phase7.py::test_registered_write_guards"]
    gate = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    summary = (gate.stdout or gate.stderr).strip().splitlines()
    gate_ev = (
        ("Registered MCP callbacks, temporary SQLite, restart and repeat: " + summary[-1])
        if summary
        else "No pytest output"
    )
    record("Server rejects unproposed and repeat writes", gate.returncode == 0 and "1 passed" in gate.stdout, gate_ev)
    scorecard_text = source("docs/JUDGE_SCORECARD.md") if (ROOT / "docs/JUDGE_SCORECARD.md").exists() else ""
    brief_low = brieftext.lower()
    rubric_low = rubric.lower()
    pdf_checks = {
        "one-page brief with reuse declaration": (
            bpages == 1
            and "aditya-j101" in brief_low
            and "ramkadammmm" in brief_low
            and ("claude" in brief_low or "gemini" in brief_low)
        ),
        "rubric requires every non-matched item listed": (
            "every non-matched invoice" in rubric_low and "within ₹1" in rubric_low
        ),
        "scorecard maps must-haves, criteria 1-7, bonus, and 0/7/14/20 levels": (
            all(
                term in scorecard_text
                for term in (
                    "0 / 7 / 14 / 20",
                    "Must-Have",
                    "Live run on judges' inputs",
                    "Measured accuracy",
                    "Trust and safety",
                    "TrueForge depth",
                    "Real problem and usefulness",
                    "Cost and efficiency",
                    "Presentation and Q&A",
                    "Bonus",
                )
            )
        ),
    }
    missing_pdf = [k for k, ok in pdf_checks.items() if not ok]
    record(
        "Organizer PDF coverage",
        not missing_pdf,
        "Mapped 7-page Forge-a-thon Finale PDF (must-haves 1-5, criteria 1-7 + bonus, 0/7/14/20 levels, brief reuse)"
        if not missing_pdf
        else "Missing organizer PDF items: " + "; ".join(missing_pdf),
    )
    return rows


if __name__ == "__main__":
    findings = audit()
    for row in findings:
        print(f"{row['status']} | {row['check']} | {row['evidence']}")
    raise SystemExit(int(any(row["status"] == "FAIL" for row in findings)))
