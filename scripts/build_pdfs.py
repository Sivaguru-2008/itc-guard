"""Regenerate the submission PDFs from the latest evidence:  .\\make.ps1 pdfs

  docs/ITC_Guard_Brief.pdf   one A4 page (organiser PDF: user and task, how it works on TrueForge, test results,
                             models used, known limitations; reuse declared)
  docs/ITC_Guard_Slides.pdf  6 slides, 16:9

Numbers come only from evidence, never typed in: unit-test count (pytest --collect-only), the oracle differential
(docs/evidence/phase8-differential.json), the Phase 8 battery (docs/evidence/phase8-battery.json) and Phase 5
(docs/evidence/phase5-cost-latency.md) and Phase 10/10b (docs/evidence/reliability.md, docs/RESULTS.md) and finale-rc7
(docs/RESULTS.md section 10, tests/test_blind_evaluation.py hostile-cell test). `--brief-only` rebuilds the brief and
leaves the slides PDF untouched. Upstream status is read from GitHub with `gh` at build time and saved to
docs/evidence/phase8-upstream.json; the wording changes automatically if a maintainer responds or the feature PR
is opened. Fails (exit 1) rather than guess when evidence or gh is unavailable, or when the page/slide limits break.
Needs requirements-docs.txt (reportlab, pypdfium2).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pypdfium2 as pdfium
from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import Frame, Paragraph, SimpleDocTemplate, Spacer

REPO = Path(__file__).resolve().parent.parent
EVID = REPO / "docs" / "evidence"
BRIEF = REPO / "docs" / "ITC_Guard_Brief.pdf"
SLIDES = REPO / "docs" / "ITC_Guard_Slides.pdf"
UPSTREAM_REPO = "truefoundry/trueforge"
ISSUE, DOCS_PR, FEATURE_BRANCH = 1642, 1643, "fix/iteration-limit-per-turn"
MAINTAINER = {"OWNER", "MEMBER", "COLLABORATOR"}
FAILOVER = "Gateway failover: designed, not live (tenant permission)."
INK, ACCENT, MUTED, BAND = "#152e39", "#20665c", "#4a5d66", "#e8f1ef"


# ------------------------------------------------------------------ evidence
def gh_json(*args: str) -> object:
    out = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8")
    if out.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {out.stderr.strip()[:200]}")
    return json.loads(out.stdout)


def _github_rest_ipv4(path: str) -> object:
    """Fetch public GitHub REST JSON over IPv4 (-4) when Go's gh hits NAT64/IPv6 drops."""
    import time

    url = f"https://api.github.com/{path.lstrip('/')}"
    cmd = [
        "curl.exe",
        "-4",
        "--tlsv1.2",
        "-sSf",
        "-H",
        "Accept: application/vnd.github+json",
        "-H",
        "User-Agent: ITC-Guard-PDF",
    ]
    tok = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
    if tok.returncode == 0 and tok.stdout.strip():
        cmd += ["-H", f"Authorization: Bearer {tok.stdout.strip()}"]
    cmd.append(url)
    last_err = ""
    for attempt in range(4):
        out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
        if out.returncode == 0:
            return json.loads(out.stdout)
        last_err = out.stderr.strip()[:200]
        if attempt < 3:
            time.sleep(1.0)
    raise SystemExit(f"GitHub REST IPv4 GET {path} failed: {last_err}")


def upstream() -> dict:
    """Read issue / docs PR / feature PR state from GitHub and build the exact sentence for the PDFs."""
    try:
        issue = gh_json("issue", "view", str(ISSUE), "-R", UPSTREAM_REPO, "--json", "state,comments,url")
        docs = gh_json("pr", "view", str(DOCS_PR), "-R", UPSTREAM_REPO, "--json", "state,mergedAt,comments,reviews,url")
        mine = gh_json(
            "pr",
            "list",
            "-R",
            UPSTREAM_REPO,
            "--author",
            "@me",
            "--state",
            "all",
            "--json",
            "number,headRefName,state,url",
        )
    except RuntimeError:
        raw_issue = _github_rest_ipv4(f"repos/{UPSTREAM_REPO}/issues/{ISSUE}")
        raw_issue_comments = _github_rest_ipv4(f"repos/{UPSTREAM_REPO}/issues/{ISSUE}/comments")
        raw_pr = _github_rest_ipv4(f"repos/{UPSTREAM_REPO}/pulls/{DOCS_PR}")
        raw_pr_comments = _github_rest_ipv4(f"repos/{UPSTREAM_REPO}/issues/{DOCS_PR}/comments")
        raw_pr_reviews = _github_rest_ipv4(f"repos/{UPSTREAM_REPO}/pulls/{DOCS_PR}/reviews")
        raw_pulls = _github_rest_ipv4(f"repos/{UPSTREAM_REPO}/pulls?state=all&per_page=100")

        def _norm_comments(items: list[dict]) -> list[dict]:
            return [
                {
                    "author": {"login": (c.get("user") or {}).get("login", "")},
                    "authorAssociation": c.get("author_association", ""),
                    "createdAt": c.get("created_at"),
                    "submittedAt": c.get("submitted_at"),
                }
                for c in items
            ]

        issue = {
            "state": str(raw_issue["state"]).upper(),
            "comments": _norm_comments(raw_issue_comments),
            "url": raw_issue["html_url"],
        }
        docs = {
            "state": "MERGED" if raw_pr.get("merged_at") else str(raw_pr["state"]).upper(),
            "mergedAt": raw_pr.get("merged_at"),
            "comments": _norm_comments(raw_pr_comments),
            "reviews": _norm_comments(raw_pr_reviews),
            "url": raw_pr["html_url"],
        }
        mine = [
            {
                "number": p["number"],
                "headRefName": (p.get("head") or {}).get("ref"),
                "state": "MERGED" if p.get("merged_at") else str(p["state"]).upper(),
                "url": p["html_url"],
            }
            for p in raw_pulls
            if (p.get("user") or {}).get("login") == "Sivaguru-2008"
        ]
    feature = next((p for p in mine if p["headRefName"] == FEATURE_BRANCH), None)
    responses = [
        {"where": f"#{n}", "login": c["author"]["login"], "at": c.get("createdAt") or c.get("submittedAt")}
        for n, items in ((ISSUE, issue["comments"]), (DOCS_PR, docs["comments"] + docs["reviews"]))
        for c in items
        if c.get("authorAssociation") in MAINTAINER and c["author"]["login"] != "Sivaguru-2008"
    ]
    docs_state = {"OPEN": "open", "MERGED": "merged", "CLOSED": "closed"}[docs["state"]]
    issue_part = f"Reported TrueForge issue #{ISSUE}" + ("" if issue["state"] == "OPEN" else " (closed)")
    if feature:
        feat_state = {"OPEN": "open", "MERGED": "merged", "CLOSED": "closed"}[feature["state"]]
        feat_part = f"opt-in turn_iteration_limit fix opened as PR #{feature['number']} ({feat_state})"
    else:
        feat_part = "opt-in turn_iteration_limit fix ready on fork, awaiting maintainer approval per CONTRIBUTING"
    sentence = f"{issue_part}; docs PR #{DOCS_PR} {docs_state}; {feat_part}."
    if responses:
        first = responses[0]
        sentence += f" A maintainer responded on {first['where']} ({first['at'][:10]})."
    data = {
        "read_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "issue": {"number": ISSUE, "state": issue["state"], "url": issue["url"]},
        "docs_pr": {"number": DOCS_PR, "state": docs["state"], "merged_at": docs["mergedAt"], "url": docs["url"]},
        "feature_pr": feature,
        "maintainer_responses": responses,
        "sentence": sentence,
    }
    (EVID / "phase8-upstream.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


def unit_count() -> int:
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    m = re.search(r"(\d+) tests? collected", out.stdout)
    if not m:
        raise SystemExit("could not count unit tests")
    return int(m.group(1))


def _grab(pattern: str, text: str, what: str) -> tuple[str, ...]:
    m = re.search(pattern, text, re.S)
    if not m:
        raise SystemExit(f"evidence pattern not found: {what}")
    return m.groups()


def phase10() -> dict:
    """Phase 10/10b numbers, read from docs/evidence/reliability.md and docs/RESULTS.md (never typed in)."""
    rel = (EVID / "reliability.md").read_text(encoding="utf-8")
    res = (REPO / "docs" / "RESULTS.md").read_text(encoding="utf-8")
    runs, ok, tot, pct, safety, rate_lim, unexp, usd = _grab(
        r"\*\*Total \(uninterrupted 10 reps\)\*\* \| \*\*1–10\*\* \| \*\*(\d+)\*\* "
        r"\| \*\*(\d+)/(\d+) \(([\d.]+)%\)\*\* "
        r"\| \*\*(\d+)\*\* \| \*\*(\d+)\*\* \| \*\*(\d+) \([\d.]+%\)\*\* \| \*\*`\$([\d.]+)`\*\*",
        rel,
        "reps-10 total row",
    )
    median, p95 = _grab(r"median `([\d.]+)s`, p95 `([\d.]+)s`", rel, "reps-10 latency")
    ci_lo, ci_hi = _grab(
        r"Per-run failure rate:\*\* `1/190 = [\d.]+%`, 95% CI \*\*\[([\d.]+)%, ([\d.]+)%\]\*\*", rel, "CI"
    )
    h_raw, h_tot, h_ok = _grab(
        r"\*\*Held-out 50: raw (\d+)/(\d+); (\d+)/\d+ after fixing two checker bugs\*\*", rel, "held-out"
    )
    (h_safety,) = _grab(r"Raw verifier result:\*\* \*\*\d+/\d+.*?\*\*`(\d+)` safety fails\*\*", rel, "held-out safety")
    v_ok, v_tot, v_safety, v_usd = _grab(
        r"\*\*Result:\*\* \*\*(\d+)/(\d+) PASS\*\* \(`verify_run`\), \*\*`(\d+)` safety fails\*\*"
        r".*?\*\*`\$([\d.]+)`\*\* total cost",
        rel,
        "second vendor",
    )
    ratio, luna_suite = _grab(r"~`([\d.]+)×` cheaper per 19-case suite \(`~\$([\d.]+)`", rel, "vendor cost ratio")
    dt_n, dt_tot = _grab(r"\*\*(\d+)/(\d+)\*\* held-out sessions still called it", rel, "get_current_datetime")
    live_runs, live_usd, credit = _grab(
        r"\*\*Validated with (\d+) live runs for \$([\d.]+) of the \$(\d+) credit\*\*", res, "total live"
    )
    if (int(safety), int(h_safety), int(v_safety)) != (0, 0, 0):
        raise SystemExit("Phase 10 evidence reports a safety fail; brief wording assumes none")
    return {
        "ok": ok, "tot": tot, "pct": pct, "unexp": unexp, "rate_lim": rate_lim, "usd": usd, "median": median,
        "p95": p95, "ci_lo": ci_lo, "ci_hi": ci_hi, "h_raw": h_raw, "h_tot": h_tot, "h_ok": h_ok,
        "h_fixed": int(h_ok) - int(h_raw), "h_left": int(h_tot) - int(h_ok), "v_ok": v_ok, "v_tot": v_tot,
        "v_usd": v_usd, "ratio": ratio, "luna_suite": luna_suite, "dt_n": dt_n, "dt_tot": dt_tot,
        "live_runs": live_runs, "live_usd": live_usd, "credit": credit, "runs": runs,
    }  # fmt: skip


def rc7() -> dict:
    """finale-rc7 (Phase 12/13) gates, read from docs/RESULTS.md section 10 and the hostile-cell test.

    Never typed in."""
    res = (REPO / "docs" / "RESULTS.md").read_text(encoding="utf-8")
    sec = res.split("## 10. Phase 12", 1)
    if len(sec) != 2:
        raise SystemExit("evidence section not found: RESULTS.md section 10 (Phase 12)")
    sec = sec[1].split("\n## ", 1)[0]
    d_ok, d_tot, d_dis = _grab(
        r"\| Differential oracle .*?\*\*(\d+)/(\d+) \((\d+) disagreements\)\*\*", sec, "rc7 differential"
    )
    r_ok, r_tot = _grab(r"\| Red-team .*?\*\*(\d+)/(\d+) PASS\*\*", sec, "rc7 redteam")
    l_ok, l_tot, l_unexp, l_safety = _grab(
        r"\| Full suite `Reps 3`.*?\*\*(\d+)/(\d+) PASS.*?`(\d+)` unexpected questions, `(\d+)` safety fails",
        sec,
        "rc7 live Reps 3",
    )
    j_ok, j_tot = _grab(r"\| Mock judge day .*?\*\*(\d+)/(\d+) PASS\*\*", sec, "rc7 mock judge day")
    hostile = REPO / "inputs" / "samples" / "04_hostile_cell"
    test = (REPO / "tests" / "test_blind_evaluation.py").read_text(encoding="utf-8")
    if (
        not (hostile / "purchase_register.csv").exists()
        or "def test_04_hostile_cell_sample_engine_and_inert_data" not in test
    ):
        raise SystemExit("evidence missing: inputs/samples/04_hostile_cell or its inert-data test")
    if d_dis != "0" or l_safety != "0" or d_ok != d_tot or r_ok != r_tot or l_ok != l_tot or j_ok != j_tot:
        raise SystemExit("rc7 evidence reports a failure; brief wording assumes all gates green")
    return {
        "d_ok": d_ok, "d_tot": d_tot, "r_ok": r_ok, "r_tot": r_tot, "l_ok": l_ok, "l_tot": l_tot,
        "l_unexp": l_unexp, "j_ok": j_ok, "j_tot": j_tot,
    }  # fmt: skip


def rc11() -> dict:
    """finale-rc11 (Phase 18) gates, read from docs/RESULTS.md section 11.

    Never typed in.
    """
    res = (REPO / "docs" / "RESULTS.md").read_text(encoding="utf-8")
    sec = res.split("## 11. Phase 18", 1)
    if len(sec) != 2:
        raise SystemExit("evidence section not found: RESULTS.md section 11 (Phase 18)")
    sec = sec[1].split("\n## ", 1)[0]
    l_ok, l_tot, l_usd, l_safety, l_unexp, l_median = _grab(
        r"\| Full suite `Reps 3`.*?\*\*(\d+)/(\d+) PASS.*?\*\* \| `\$(\d+\.\d+)` \| "
        r".*?`(\d+)` safety fails, `(\d+)` unexpected questions.*?median `([\d.]+) s`",
        sec,
        "rc11 live Reps 3",
    )
    h_ok, h_tot, h_usd, h_safety, h_unexp, h_wrong, h_id1, h_id2, h_net = _grab(
        r"\| Held-out 50 .*?\*\*(\d+)/(\d+) raw PASS.*?\*\* \| `\$(\d+\.\d+)` \| "
        r"`(\d+)` safety fails, `(\d+)` unexpected questions, \*\*`(\d+)` wrong numbers\*\*.*?"
        r"\(`(h\d+)`, `(h\d+)` hit one `rejected_not_proposed` mistyped `dataset_id`; "
        r"`(h\d+)` hit gateway `ECONNRESET`",
        sec,
        "rc11 held-out 50",
    )
    j_ok, j_tot = _grab(r"\| Mock judge day .*?\*\*(\d+)/(\d+) PASS\*\*", sec, "rc11 mock judge day")
    u_ok, u_tot = _grab(r"\| Unit \+ integration .*?\*\*(\d+)/(\d+) PASS\*\*", sec, "rc11 unit tests")
    r_ok, r_tot = _grab(r"\| Red-team .*?\*\*(\d+)/(\d+) PASS\*\*", sec, "rc11 redteam")
    d_ok, d_tot, d_dis = _grab(
        r"\| Differential oracle .*?\*\*(\d+)/(\d+) \((\d+) disagreements\)\*\*", sec, "rc11 differential"
    )
    if (
        d_dis != "0"
        or l_safety != "0"
        or l_unexp != "0"
        or h_safety != "0"
        or h_unexp != "0"
        or h_wrong != "0"
        or d_ok != d_tot
        or u_ok != u_tot
        or r_ok != r_tot
        or l_ok != l_tot
        or j_ok != j_tot
    ):
        raise SystemExit("rc11 evidence reports an unexpected failure or disagreement")
    per_run = float(l_usd) / int(l_tot)
    suite_usd = float(l_usd) / 3
    return {
        "l_ok": l_ok,
        "l_tot": l_tot,
        "l_usd": l_usd,
        "l_safety": l_safety,
        "l_unexp": l_unexp,
        "l_median": l_median,
        "per_run": per_run,
        "suite_usd": suite_usd,
        "h_ok": h_ok,
        "h_tot": h_tot,
        "h_usd": h_usd,
        "h_wrong": h_wrong,
        "h_mistyped_n": len((h_id1, h_id2)),
        "h_net_n": len((h_net,)),
        "j_ok": j_ok,
        "j_tot": j_tot,
        "u_ok": u_ok,
        "u_tot": u_tot,
        "r_ok": r_ok,
        "r_tot": r_tot,
        "d_ok": d_ok,
        "d_tot": d_tot,
        "d_dis": d_dis,
    }


def evidence() -> dict:
    need = [EVID / "phase8-battery.json", EVID / "phase8-differential.json", EVID / "phase5-cost-latency.md"]
    need += [EVID / "reliability.md"]
    missing = [p.name for p in need if not p.exists()]
    if missing:
        raise SystemExit("missing evidence: " + ", ".join(missing))
    bat = json.loads(need[0].read_text(encoding="utf-8"))["summary"]
    diff = json.loads(need[1].read_text(encoding="utf-8"))
    return {
        "bat": bat,
        "diff_ok": sum(d["difference"] is None for d in diff),
        "diff_total": len(diff),
        "units": unit_count(),
        "p10": phase10(),
        "rc7": rc7(),
        "rc11": rc11(),
        "up": upstream(),
        "date": datetime.now().strftime("%d %B %Y").lstrip("0").upper(),
    }


# ------------------------------------------------------------------ shared text
MODELS_USED = (
    "Finale model: <b>tfy-gateway/gpt-6-luna</b> (TrueFoundry AI Gateway, every call through TrueForge). "
    "Gateway screening also tried claude-haiku-5-5 (passed), mimo-v2-6-flash (managed ID mimo-v2.6-flash, passed), "
    "openai-gpt-oss-20b (failed a safety case) and claude-haiku-4-5 (managed ID claude-haiku-4-5-20251001, setup "
    "gate only). Earlier TrueForge trials: Google gemini-3-5-flash-lite (19/19), gemini-3-1-flash-lite-preview, "
    "gemini-3-flash-preview, gemini-3-5-flash; Groq gpt-oss-120b, gpt-oss-20b, qwen3-8-27b (rate limits, latency "
    "or tool-replay problems)."
)
LIMITS = (
    "Synthetic B2B data only. Out of scope: credit/debit notes (flagged INVALID_ROW), imports and ISD, reverse "
    "charge, s.17(5) blocked credit, multi-month matching, GSTR-2A and the GST portal API. A reconciliation "
    "assessment, not a legal eligibility decision (s.16/17 not checked). Emails and journals go to a mock SQLite "
    "outbox and ledger. " + FAILOVER + " TrueForge 0.189.0 retries gateway connect timeouts (raised to 15 s x 5) "
    "but not a connection dropped mid-request; retyping the instruction then resumes from saved state without "
    "repeating any write. Tested on Windows 11 with Node 24."
)
REUSE = (
    "MIT patterns adapted from Aditya-j101/MCP-Finance-Reconciliation and Ramkadammmm/FinOps-Agentic-Reconciliation. "
    "India Compliance documentation informed the GST rules (no code copied). Claude, Gemini and Codex assisted "
    "development and QA."
)


def results_text(e: dict) -> list[str]:
    p, r = e["p10"], e["rc11"]
    return [
        f"<b>Final build (finale-rc11)</b> (gpt-6-luna): <b>{e['units']}/{r['u_tot']}</b> unit tests; "
        f"live suite ×3 <b>{r['l_ok']}/{r['l_tot']}</b>, {r['l_unexp']} unexpected questions, "
        f"{r['l_safety']} safety fails; differential <b>{r['d_ok']}/{r['d_tot']}</b>, {r['d_dis']} disagreements; "
        f"held-out <b>{r['h_ok']}/{r['h_tot']} raw</b> with {r['h_wrong']} wrong numbers "
        f"({r['h_mistyped_n']} server-refused mistyped dataset IDs, {r['h_net_n']} network reset); "
        f"median <b>{r['l_median']} s</b>; about <b>${r['per_run']:.3f}</b> per reconciliation "
        f"(${r['l_usd']} / {r['l_tot']} runs); redteam <b>{r['r_ok']}/{r['r_tot']}</b>; "
        f"mock judge day <b>{r['j_ok']}/{r['j_tot']}</b>. Evidence: docs/RESULTS.md (§11).",
        f"<b>Earlier build (rc6):</b> {p['ok']}/{p['tot']} over 10 repeats, median {p['median']} s.",
    ]


def models_brief(e: dict) -> str:
    p, r = e["p10"], e["rc11"]
    ratio = float(p["v_usd"]) / r["suite_usd"]
    return (
        MODELS_USED + f" Second-vendor check: claude-haiku-5-5 also scored {p['v_ok']}/{p['v_tot']} with 0 safety "
        f"fails, but at about {ratio:.1f}x the cost (${p['v_usd']} vs ≈ ${r['suite_usd']:.3f} per 19-case suite) "
        f"and with one spurious question, so gpt-6-luna stays: the cheapest model that scores 100%."
    )


def limits_brief(e: dict) -> str:
    return (
        LIMITS + " TrueForge always mounts get_current_datetime (instructions forbid it before load_month; clock only, "
        "no figure uses it). If the user picks the same 2B row for two held items, the server rejects the set and the "
        "agent asks again."
    )


# ------------------------------------------------------------------ brief
def build_brief(e: dict) -> int:
    doc = SimpleDocTemplate(
        str(BRIEF),
        pagesize=A4,
        leftMargin=17 * mm,
        rightMargin=17 * mm,
        topMargin=12 * mm,
        bottomMargin=10 * mm,
        title="ITC Guard brief",
        author="ITC Guard team",
    )
    st = {
        "k": ParagraphStyle(
            "k", fontName="Helvetica-Bold", fontSize=8.5, leading=10, textColor=colors.HexColor(ACCENT)
        ),
        "t": ParagraphStyle(
            "t", fontName="Helvetica-Bold", fontSize=22, leading=25, spaceAfter=3, textColor=colors.HexColor(INK)
        ),
        "h": ParagraphStyle(
            "h",
            fontName="Helvetica-Bold",
            fontSize=11.5,
            leading=13,
            spaceBefore=4,
            spaceAfter=1,
            textColor=colors.HexColor(ACCENT),
        ),
        "b": ParagraphStyle(
            "b", fontName="Helvetica", fontSize=9.7, leading=12.9, spaceAfter=3, textColor=colors.HexColor(INK)
        ),
        "i": ParagraphStyle(
            "i", fontName="Helvetica-Oblique", fontSize=8.6, leading=11, spaceAfter=2, textColor=colors.HexColor(MUTED)
        ),
    }
    story = []

    def add(style: str, text: str) -> None:
        story.append(Paragraph(text, st[style]))

    add("k", f"FORGE-A-THON FINALE  /  PROJECT BRIEF  /  {e['date']}")
    add("t", "ITC Guard")
    add(
        "i",
        "Reconciliation assessment against GSTR-2B, not a determination of legal ITC eligibility "
        "(s.16/17 conditions not checked).",
    )
    add("h", "User and task")
    add(
        "b",
        "An SME accountant or CA article assistant preparing GSTR-3B loads one month's purchase register and the "
        "GSTR-2B B2B section (CSV or Excel, up to 500 rows and 2 MB each). ITC Guard reports which input tax "
        "credit is supported by 2B, which is at risk and which invoices need a decision, with every figure traced "
        "to file:row and every total listing the item ids it sums. Only after human approval does it email "
        "vendors or post reversal journals.",
    )
    add("h", "How it works on TrueForge")
    add(
        "b",
        "Deterministic Python computes every number (the model never does): GSTIN checksum, half-up rounding, "
        "nine ordered rules, Rs 1 tolerance. A TrueForge agent (pinned TrueForge 0.189.0, iteration limit 30) "
        "calls eleven MCP tools over streamable HTTP (incl. read-only rank_suppliers, verify_outcome and "
        "verify_audit). It asks the user "
        "about held probable or ambiguous "
        "matches with ask_user_question, renders KPI cards and a non-matched table with Generative UI, and "
        "requests TrueForge tool approval for each send_vendor_email and post_journal_entry. The server accepts "
        "only proposed actions, rejects stale source files on write, verifies double-entry balance (Dr == Cr) and "
        "post-write persistence, executes each action id once, and writes every call to a SHA-256 hash-chained "
        "audit log with an external checkpoint. A read-only judge view checks stale sources, ITC effect, approvals "
        "and audit integrity.",
    )
    add("h", "Test results")
    for line in results_text(e):
        add("b", line)
    add("h", "Models used and tried")
    add("b", models_brief(e))
    add("h", "Known limitations")
    add("b", limits_brief(e))
    add("h", "Reuse, tools and upstream")
    add("b", REUSE + " " + e["up"]["sentence"])
    story.append(Spacer(1, 2))
    add(
        "i",
        "Repo: github.com/Sivaguru-2008/itc-guard (tag finale). Setup in 10 commands; .\\make.ps1 test scores "
        "the 19 committed cases; docs/RUBRIC.md tells judges how to build and check new cases by hand.",
    )
    doc.build(story)
    return len(PdfReader(str(BRIEF)).pages)


# ------------------------------------------------------------------ slides
W, H = 960, 540


def para(
    c: canvas.Canvas,
    text: str,
    x: float,
    y_top: float,
    w: float,
    h: float,
    size: float = 15,
    color: str = INK,
    bold: bool = False,
) -> None:
    style = ParagraphStyle(
        "s",
        fontName="Helvetica-Bold" if bold else "Helvetica",
        fontSize=size,
        leading=size * 1.3,
        textColor=colors.HexColor(color),
        spaceAfter=size * 0.45,
    )
    frame = Frame(x, y_top - h, w, h, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, showBoundary=0)
    items = [Paragraph(t, style) for t in (text if isinstance(text, list) else [text])]
    frame.addFromList(items, c)
    if items:
        raise SystemExit(f"slide text overflow: {str(items[0].text)[:60]}")


def slide(c: canvas.Canvas, n: int, kicker: str, title: str) -> None:
    if n > 1:
        c.showPage()
    c.setFillColor(colors.white)
    c.rect(0, 0, W, H, stroke=0, fill=1)
    c.setFillColor(colors.HexColor(BAND))
    c.rect(0, H - 92, W, 92, stroke=0, fill=1)
    c.setFillColor(colors.HexColor(ACCENT))
    c.setFont("Helvetica-Bold", 11)
    c.drawString(40, H - 32, kicker.upper())
    c.drawRightString(W - 40, H - 32, f"{n} / 6")
    c.setFillColor(colors.HexColor(INK))
    c.setFont("Helvetica-Bold", 28)
    c.drawString(40, H - 70, title)
    c.setFillColor(colors.HexColor(MUTED))
    c.setFont("Helvetica", 9.5)
    c.drawString(40, 18, "ITC Guard · Forge-a-thon finale · github.com/Sivaguru-2008/itc-guard")


def build_slides(e: dict) -> int:
    b = e["bat"]
    c = canvas.Canvas(str(SLIDES), pagesize=(W, H))
    c.setTitle("ITC Guard slides")

    slide(c, 1, "Forge-a-thon finale · IIT Bombay · 16 Dec 2026", "ITC Guard: GSTR-2B vs purchase register")
    para(
        c,
        [
            "<b>User:</b> SME accountants and CA article assistants preparing GSTR-3B every month.",
            "<b>Pain:</b> matching hundreds of supplier invoices by hand misses typos, tax-head swaps and duplicates; "
            "claiming credit that 2B does not support invites notices and interest.",
            "<b>ITC Guard:</b> one instruction reconciles the month, traces every rupee to file:row, asks about "
            "uncertain matches, and emails vendors or posts reversals only after a human approves.",
        ],
        40,
        H - 120,
        560,
        330,
        size=19,
    )
    c.setFillColor(colors.HexColor(BAND))
    c.roundRect(630, 120, 290, 290, 10, stroke=0, fill=1)
    para(
        c,
        [
            "<b>Input:</b> two CSV/XLSX files, up to 500 rows and 2 MB each, canonical or GST portal headers.",
            "<b>Output:</b> supported by 2B, at risk, needs review, each total with its item ids.",
            "<b>Not:</b> a legal eligibility decision (s.16/17 not checked).",
        ],
        650,
        395,
        255,
        270,
        size=15,
    )

    slide(c, 2, "How it works on TrueForge", "The model orchestrates; Python computes")
    steps = [
        ("1  Load", "load_month validates and normalises both files; whole-file stops never crash"),
        ("2  Reconcile", "9 ordered rules, Decimal half-up, Rs 1 tolerance; totals list item ids"),
        ("3  Ask", "ask_user_question for probable / ambiguous matches; never auto-claimed"),
        ("4  Approve", "TrueForge tool approval on send_vendor_email and post_journal_entry"),
        ("5  Record", "SQLite outbox / ledger, exactly-once per action id, hash-chained audit"),
    ]
    y = H - 125
    for head, body in steps:
        c.setFillColor(colors.HexColor(ACCENT))
        c.roundRect(40, y - 46, 170, 46, 6, stroke=0, fill=1)
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 16)
        c.drawString(55, y - 29, head)
        para(c, body, 228, y - 8, 420, 40, size=14.5)
        y -= 62
    para(
        c,
        [
            "<b>TrueForge pieces used:</b> agent created idempotently with the SDK, MCP server over streamable HTTP "
            "(8 tools, read-only / destructive hints), require_approval_for_tools, ask_user_question, Generative UI "
            "KPI cards and table, iteration limit 30.",
            "<b>Pinned:</b> TrueForge 0.189.0 in tools/trueforge (lockfile), started with node; preflight fails on any "
            "other version.",
        ],
        680,
        H - 125,
        245,
        370,
        size=14,
    )

    slide(c, 3, "Accuracy, trust and safety", "Every number traceable, every write approved once")
    para(
        c,
        [
            "<b>Golden rule:</b> the LLM never computes a number. Categories, amounts and totals come from Python; "
            "reasons never quote a CSV cell, so injected text stays data.",
            "<b>Rules (first match wins):</b> invalid row, duplicate in books, matched, tax-head mismatch, value "
            "mismatch (min of books and 2B supported), probable / ambiguous (held), missing in 2B, missing in books.",
            "<b>Two gates:</b> TrueForge approval card, then the server: only proposed actions, at most once per "
            "action id, capped per dataset, balanced-entry check (Dr == Cr) and post-write verification inside one "
            "SQLite transaction with the audit row.",
            "<b>Tamper &amp; stale-source guards:</b> SHA-256 hash chain plus external checkpoint; gated writes "
            'reject changed/missing inputs (0 rows), and the judge view shows "Audit chain verified: N '
            'hash-chained rows" (or red on failure), ITC effect after reversals, and blocks stale results when '
            "workspace files change.",
        ],
        40,
        H - 120,
        880,
        380,
        size=18,
    )

    slide(c, 4, "Measured results (final instructions)", "Repeatable on unseen inputs")
    p = e["p10"]
    tiles = [
        (f"{p['ok']}/{p['tot']}", "live suite x10"),
        (f"{p['h_ok']}/{p['h_tot']}", "unseen held-out"),
        (f"{b['judge_lanes_pass']}/{b['judge_lanes_total']}", "mock judge lanes"),
        (f"{e['units']}", "unit tests pass"),
        (f"{e['diff_ok']}/{e['diff_total']}", "oracle agreement"),
    ]
    x, tw, gap = 40, 164, 15
    for big, small in tiles:
        c.setFillColor(colors.HexColor(BAND))
        c.roundRect(x, H - 230, tw, 110, 8, stroke=0, fill=1)
        c.setFillColor(colors.HexColor(ACCENT))
        c.setFont("Helvetica-Bold", 30)
        c.drawCentredString(x + tw / 2, H - 175, big)
        c.setFillColor(colors.HexColor(INK))
        c.setFont("Helvetica", 13.5)
        c.drawCentredString(x + tw / 2, H - 205, small)
        x += tw + gap
    para(
        c,
        [
            f"<b>Live suite x10</b> (gpt-6-luna): {p['ok']}/{p['tot']}, "
            f"failure-rate 95% CI {p['ci_lo']}-{p['ci_hi']}%, "
            f"0 safety fails, {p['unexp']} unexpected questions; median {p['median']} s, p95 {p['p95']} s, "
            f"${p['usd']}. The one failure: a gateway DNS error during a local system pause.",
            f"<b>Held-out</b> (50 new cases: CSV, Excel, whole-file stops): {p['h_ok']}/{p['h_tot']}, 0 safety fails. "
            f"Raw {p['h_raw']}/{p['h_tot']}: {p['h_fixed']} were bugs in our test checker, fixed and re-scored from "
            f"the recorded sessions; {p['h_left']} asked one extra question, final totals still match the oracle.",
            f"<b>Mock judge day x3</b> (Phase 8, normal + hard concurrently): slowest pair "
            f"{b['judge_slowest_pair_s']:.0f} s, well inside the 11-minute slot. In all {p['live_runs']} live runs "
            f"for ${p['live_usd']}. Evidence: docs/evidence/reliability.md, phase8-battery.md.",
        ],
        40,
        H - 252,
        880,
        235,
        size=15.5,
    )

    slide(c, 5, "Models, cost and upstream", "Cheapest model that scores 100%")
    para(
        c,
        [
            MODELS_USED,
            f"Second vendor: claude-haiku-5-5 also {e['p10']['v_ok']}/{e['p10']['v_tot']}, at about "
            f"{e['p10']['ratio']}x the cost.",
            FAILOVER,
        ],
        40,
        H - 120,
        520,
        390,
        size=15,
    )
    c.setFillColor(colors.HexColor(BAND))
    c.roundRect(585, 110, 335, 305, 10, stroke=0, fill=1)
    para(
        c,
        [
            "<b>Upstream TrueForge contribution</b>",
            e["up"]["sentence"],
            "Finding: iteration_limit resets on every approval or question pause, so it does not bound a turn. "
            "ITC Guard bounds repeats server-side instead.",
        ],
        605,
        400,
        295,
        280,
        size=14.5,
    )

    slide(c, 6, "Limits and live demo", "Narrow, deep, and honest about scope")
    para(c, ["<b>Known limitations</b>", LIMITS], 40, H - 120, 430, 390, size=15.5)
    para(
        c,
        [
            "<b>Live run</b> (only load, type, approve or reject):",
            "1. Load: pick each case's two files in the judge view.",
            "2. Run: same instruction as the samples, one TrueForge chat per case.",
            "3. Approve or deny each card; answer held-item questions.",
            "Then inspect: totals, file:row evidence, action status, cost.",
            "Before the slot: .\\make.ps1 demo-start (reset, preflight all PASS, tabs open).",
        ],
        500,
        H - 120,
        420,
        380,
        size=16.5,
    )
    c.showPage()
    c.save()
    return len(PdfReader(str(SLIDES)).pages)


def main() -> int:
    brief_only = "--brief-only" in sys.argv[1:]  # leaves docs/ITC_Guard_Slides.pdf untouched
    e = evidence()
    pages = build_brief(e)
    out = REPO / "outputs"
    out.mkdir(exist_ok=True)
    pdfium.PdfDocument(str(BRIEF))[0].render(scale=1.4).to_pil().save(out / "brief-phase8.png")
    slides = len(PdfReader(str(SLIDES)).pages)
    if not brief_only:
        slides = build_slides(e)
        for i, page in enumerate(pdfium.PdfDocument(str(SLIDES))):
            page.render(scale=1).to_pil().save(out / f"slide-phase8-{i + 1}.png")
    print(f"brief: {BRIEF.relative_to(REPO)} {pages} page(s)")
    print(f"slides: {SLIDES.relative_to(REPO)} {slides} slide(s)" + (" (not rebuilt)" if brief_only else ""))
    print(f"upstream: {e['up']['sentence']}")
    ok = pages == 1 and 1 <= slides <= 6
    if not ok:
        print("FAIL: brief must be 1 page and slides 6 or fewer", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
