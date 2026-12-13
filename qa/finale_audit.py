"""Offline project audit except for the anonymous public-repository check. Fail closed on missing evidence."""

import ast
import hashlib
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.request import Request, urlopen

from pypdf import PdfReader

from scripts.secrets_guard import private_violations
from scripts.setup_agent import ALLOWED_MCP_TOOLS

ROOT = Path(__file__).resolve().parents[1]
_PAT_PREFIX = b"tfy" + b"_pat"
SECRET = re.compile(
    rb"(?:" + _PAT_PREFIX + rb"[_-]?[A-Za-z0-9_.-]{12,}|sk-[A-Za-z0-9_-]{16,}|AIza[A-Za-z0-9_-]{30,}"
    rb"|gsk_[A-Za-z0-9]{16,}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----)"
)
GSTIN = re.compile(rb"(?<![A-Za-z0-9])\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[A-Z0-9](?![A-Za-z0-9])", re.I)


ORGANISER_PDF = "private/finale_brief.pdf"  # gitignored; never committed (scripts/secrets_guard.py)
ORGANISER_PDF_SHA256 = "7ac5249eed8c8bfdafc5653a0d95df8f7bbe84bf126c22ba0af07647c8198d64"
TRUEFORGE_DIR = "tools/trueforge"

# (id, requirement, anchor phrase that must appear in the organiser PDF, audit checks that must PASS).
# Every id must also appear in docs/JUDGE_SCORECARD.md as `ID`.
PDF_REQUIREMENTS = [
    (
        "MH1",
        "Runs on TrueForge, session shown",
        "The agent loop runs in a TrueForge session",
        ["TrueForge pinned locally", "Live TrueForge sessions recorded"],
    ),
    ("MH2", "Uses tools exposed through MCP", "At least one tool, exposed through MCP", ["MCP tools exposed"]),
    (
        "MH3",
        "Human approves anything consequential",
        "using TrueForge's tool approval",
        ["Both write approvals", "Server rejects unproposed and repeat writes"],
    ),
    (
        "MH4",
        "Every figure traceable to its input",
        "can be traced to the input it came from",
        ["Every figure traced to file:row"],
    ),
    (
        "MH5",
        "Works on input it hasn't seen",
        "Works on input it hasn't seen",
        ["Rehearsed on unseen judge-style inputs"],
    ),
    (
        "D1",
        "Public or synthetic data only",
        "Use only public or synthetic",
        ["Synthetic GSTIN marker", "Synthetic names and addresses"],
    ),
    ("D2", "No real money moves; mock systems", "No real money moves", ["Mock-only writes"]),
    (
        "M1",
        "Every model call through TrueForge",
        "Every model call must go through TrueForge",
        ["TrueForge model-call route"],
    ),
    ("M2", "Every model listed in the brief", "List every model in your brief", ["Brief names models tried and used"]),
    (
        "M3",
        "Never commit a key",
        "Never commit a key to your repo",
        [
            "Full reachable Git history credential scan",
            "Example credentials",
            "Private organiser material never committed",
        ],
    ),
    (
        "O1",
        "Reuse and AI tools declared in brief",
        "AI coding tools, but declare them in your brief",
        ["Brief declares reuse and AI tools"],
    ),
    ("O2", "Built in the build window", "Judges will check the commit history", ["First commit in build window"]),
    (
        "S1",
        "Public repo tagged finale",
        "Tagged finale at code freeze",
        ["Public GitHub repository", "Finale tag or clean release candidate"],
    ),
    (
        "S2",
        "README setup in 10 commands + .env.example",
        "10 commands or fewer",
        ["README setup within ten commands", "Example credentials"],
    ),
    ("S3", "Input card + 3 sample inputs", "plus 3 sample inputs", ["Input card and three sample pairs"]),
    (
        "S4",
        "10+ test cases, one scoring command",
        "At least 10 test cases with expected answers",
        ["Ten expected-answer cases", "Single-command scorer"],
    ),
    (
        "S5",
        "Test-case rubric (format, making, answer, correctness, 3 hard cases)",
        "Hard and unusual cases",
        [
            "Input fields and limits",
            "Case construction",
            "Hand calculation",
            "Correctness and tolerance",
            "Three hard cases and outcomes",
        ],
    ),
    (
        "S6",
        "One-page brief with required contents",
        "how the agent works on TrueForge, test results, models used",
        ["Brief and slides", "Brief covers required sections"],
    ),
    ("S7", "Slides: 6 or fewer, PDF", "6 slides or fewer", ["Brief and slides"]),
    (
        "L1",
        "Same instruction as the samples",
        "same instruction you use for your sample inputs",
        ["Same instruction for samples and live run"],
    ),
    (
        "L2",
        "Only load / type / approve-or-reject",
        "load the input, type the instruction, and approve or reject",
        ["Live-run rules in runbook and scorecard"],
    ),
    (
        "L3",
        "Result counts if it finishes before questions end",
        "finishes before questions end",
        ["Rehearsed on unseen judge-style inputs"],
    ),
    (
        "L4",
        "Live-run levels 0/7/14/20; own-setup failure capped at 7/20",
        "capped at 7 of 20 points",
        ["Scorecard uses PDF levels", "Live-run rules in runbook and scorecard"],
    ),
    ("J1", "Criteria 1-7 + bonus scored", "Bonus: contribution to TrueForge", ["Scorecard uses PDF levels"]),
    ("J2", "Between two levels, the lower one", "it gets the lower one", ["Scorecard uses PDF levels"]),
    ("J3", "Only what is shown counts", "Only what is shown counts", ["Scorecard uses PDF levels"]),
]


def trueforge_pin():
    """tools/trueforge pins one exact TrueForge version; the launcher runs it with node, never npx."""
    base = ROOT / TRUEFORGE_DIR
    try:
        pkg = json.loads((base / "package.json").read_text(encoding="utf-8"))
        lock = json.loads((base / "package-lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"{TRUEFORGE_DIR}: {type(exc).__name__}"
    want = pkg.get("dependencies", {}).get("@truefoundry/trueforge", "")
    locked = lock.get("packages", {}).get("node_modules/@truefoundry/trueforge", {}).get("version")
    launcher = source_text("scripts/start_trueforge.ps1")
    code = "\n".join(line for line in launcher.splitlines() if not line.lstrip().startswith("#"))
    ok = (
        re.fullmatch(r"\d+\.\d+\.\d+", want) is not None
        and locked == want
        and "npx" not in code
        and "dist/cli.js" in code.replace("\\", "/")
        and "--dns-result-order=ipv4first" in code
        and subprocess.run(
            ["git", "check-ignore", "-q", "--no-index", f"{TRUEFORGE_DIR}/node_modules/x"], cwd=ROOT
        ).returncode
        == 0
    )
    return ok, f"package.json {want or 'unset'}, lockfile {locked}, launcher uses node + ipv4first, no npx"


def source_text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def mcp_tool_names():
    import asyncio
    import tempfile

    from itc_guard.server import create_server

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        mcp, _ = create_server(inputs_dir=tmp / "in", outputs_dir=tmp / "out", db_path=tmp / "out" / "itc.db")
        return sorted(t.name for t in asyncio.run(mcp.list_tools()))


def traced_figures():
    """Every item carries a file:row ref; every total lists ids of real items (all committed cases)."""
    from itc_guard.engine import run

    ref = re.compile(r"^.+:\d+$")
    bad, n_items, n_cases = [], 0, 0
    for case in sorted((ROOT / "cases").iterdir()):
        if not (case / "expected.json").is_file():
            continue
        d = run(case / "purchase_register.csv", case / "gstr2b.csv").to_dict()
        if d["status"] != "ok":
            continue
        n_cases += 1
        ids = {it["id"] for it in d["items"]}
        for it in d["items"]:
            n_items += 1
            refs = [r for r in (it["books_ref"], it["gstr2b_ref"]) if r]
            if not refs or not all(ref.match(r) for r in refs):
                bad.append(f"{case.name}/{it['id']}")
        for name, total in d["totals"].items():
            if not set(total["item_ids"]) <= ids:
                bad.append(f"{case.name}/totals.{name}")
    return not bad and n_items > 0, f"{n_items} items in {n_cases} cases; untraced: " + (", ".join(bad[:5]) or "none")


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
        "finale" in tags or (clean and any(re.fullmatch(r"finale-rc\d+", t) for t in tags)),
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
    # ---------------------------------------------------------------- Phase 8: organiser PDF mapping
    leaks = private_violations(ROOT)
    record(
        "Private organiser material never committed",
        not leaks,
        "private/ ignored; nothing staged, tracked or in history" if not leaks else "; ".join(leaks[:4]),
    )

    pinned = trueforge_pin()
    record("TrueForge pinned locally", pinned[0], pinned[1])

    tools = mcp_tool_names()
    record("MCP tools exposed", len(tools) == len(ALLOWED_MCP_TOOLS), f"{len(tools)} tools: " + ", ".join(tools))

    traced = traced_figures()
    record("Every figure traced to file:row", traced[0], traced[1])

    lib_hits = [
        p.relative_to(ROOT).as_posix()
        for p in sorted((ROOT / "itc_guard").glob("*.py"))
        if re.search(
            r"(?m)^\s*(?:import|from)\s+(?:smtplib|requests|httpx|urllib|socket|ftplib)\b", p.read_text("utf-8")
        )
    ]
    record(
        "Mock-only writes",
        not lib_hits and "outbox" in source("itc_guard/store.py") and "ledger" in source("itc_guard/store.py"),
        "Engine/server import no network or mail client; writes go to SQLite outbox/ledger"
        if not lib_hits
        else "Network/mail imports: " + ", ".join(lib_hits),
    )

    battery = ROOT / "docs/evidence/phase8-battery.json"
    bat = json.loads(battery.read_text(encoding="utf-8")) if battery.exists() else {}
    reps = bat.get("reps3", {}).get("rows", [])
    reps_ok = bool(reps) and all(r.get("verdict") == "PASS" and r.get("session_id") and not r.get("tags") for r in reps)
    record(
        "Live TrueForge sessions recorded",
        reps_ok,
        f"docs/evidence/phase8-battery.json: {sum(r.get('verdict') == 'PASS' for r in reps)}/{len(reps)} "
        "live runs PASS, each with a TrueForge session id",
    )
    days = bat.get("mock_judge_days", [])
    lanes = [r for d in days for p in d.get("pairs", []) for r in (p["judge_a"], p["judge_b"])]
    walls = [p["wall_seconds"] for d in days for p in d.get("pairs", [])]
    mock_ok = len(days) >= 3 and bool(lanes) and all(r["verdict"] == "PASS" and not r.get("tags") for r in lanes)
    record(
        "Rehearsed on unseen judge-style inputs",
        mock_ok and max(walls) < 660,
        f"{len(days)} mock judge days, {sum(r['verdict'] == 'PASS' for r in lanes)}/{len(lanes)} lanes PASS, "
        f"slowest pair {max(walls) if walls else 0:.1f}s (< 660s = 6 min talk + 5 min Q&A)",
    )

    brief_low = brieftext.lower()
    reuse_ok = all(t in brief_low for t in ("aditya-j101", "ramkadammmm", "india compliance")) and any(
        t in brief_low for t in ("claude", "codex", "gemini")
    )
    record("Brief declares reuse and AI tools", reuse_ok, "MIT repos, India Compliance docs, AI coding tools")
    sections = ("user and task", "how it works on trueforge", "test results", "models used", "known limitations")
    missing_sections = [s for s in sections if s not in brief_low]
    record(
        "Brief covers required sections",
        bpages == 1 and not missing_sections,
        f"{bpages} page; sections: "
        + (", ".join(sections) if not missing_sections else "missing " + ", ".join(missing_sections)),
    )

    instruction = source("agent/standard_instruction.txt").strip()
    same = (
        "standard_instruction.txt" in source("scripts/run_case.py")
        and "standard_instruction.txt" in source("qa/stage_pair.py")
        and instruction in source("docs/DEMO_RUNBOOK.md")
    )
    record("Same instruction for samples and live run", same, f"agent/standard_instruction.txt: {instruction!r}")

    scorecard_text = source("docs/JUDGE_SCORECARD.md") if (ROOT / "docs/JUDGE_SCORECARD.md").exists() else ""
    runbook = source("docs/DEMO_RUNBOOK.md")
    rule = "load the input, type the instruction, and approve or reject"
    record(
        "Live-run rules in runbook and scorecard",
        rule in runbook and rule in scorecard_text and "backup recording" in runbook and "7/20" in runbook,
        "Only load / type / approve-or-reject; backup recording capped at 7/20",
    )
    level_terms = (
        "0 / 7 / 14 / 20",
        "capped at 7/20",
        "lower one",
        "Only what is shown counts",
        "Live run on judges' inputs",
        "Measured accuracy",
        "Trust and safety",
        "TrueForge depth",
        "Real problem and usefulness",
        "Cost and efficiency",
        "Presentation and Q&A",
        "Bonus",
    )
    missing_terms = [t for t in level_terms if t not in scorecard_text]
    record(
        "Scorecard uses PDF levels",
        not missing_terms,
        "docs/JUDGE_SCORECARD.md" if not missing_terms else "missing: " + ", ".join(missing_terms),
    )

    pdf_path = ROOT / ORGANISER_PDF
    if not pdf_path.exists():
        record("Organizer PDF coverage", False, f"{ORGANISER_PDF} not found (copy the organiser PDF there)")
        return rows
    digest = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    pdf_pages, pdf_raw = pdf_text(pdf_path)
    flat = re.sub(r"\s+", "", pdf_raw).lower()
    status = {row["check"]: row["status"] for row in rows}
    failed = []
    for rid, short, anchor, checks in PDF_REQUIREMENTS:
        in_pdf = re.sub(r"\s+", "", anchor).lower() in flat
        unmet = [c for c in checks if status.get(c) != "PASS"]
        in_card = f"`{rid}`" in scorecard_text
        ok = in_pdf and not unmet and in_card
        if not ok:
            failed.append(rid)
        why = [] if in_pdf else ["anchor not in PDF"]
        why += [] if in_card else ["not in scorecard"]
        why += [f"{c}: {status.get(c, 'missing')}" for c in unmet]
        record(f"PDF {rid}: {short}", ok, ("; ".join(checks)) if ok else "; ".join(why))
    pinned_pdf = digest == ORGANISER_PDF_SHA256 and pdf_pages == 7
    record(
        "Organizer PDF coverage",
        pinned_pdf and not failed,
        f"{len(PDF_REQUIREMENTS) - len(failed)}/{len(PDF_REQUIREMENTS)} requirements of {ORGANISER_PDF} "
        f"({pdf_pages} pages, sha256 {digest[:12]}{'' if pinned_pdf else ' != pinned ' + ORGANISER_PDF_SHA256[:12]}) "
        "mapped to passing checks and scorecard rows" + (f"; failing: {', '.join(failed)}" if failed else ""),
    )
    return rows


if __name__ == "__main__":
    findings = audit()
    for row in findings:
        print(f"{row['status']} | {row['check']} | {row['evidence']}")
    raise SystemExit(int(any(row["status"] == "FAIL" for row in findings)))
