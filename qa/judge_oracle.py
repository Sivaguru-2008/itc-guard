"""Hand reconciliation from docs/RUBRIC.md and the README input card only.
Neither itc_guard/ nor scripts/gen_case.py was opened while writing the original oracle.
Post-comparison clarifications are recorded in docs/QA_FINDINGS.md.
Run: python qa/judge_oracle.py BOOKS TWO_B. Amount strings are exact rupees.
"""

import csv
import io
import json
import re
import sys
from collections import defaultdict
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from pathlib import Path

FIELDS = "gstin supplier_name invoice_no invoice_date taxable_value igst cgst sgst cess".split()
PORTAL = [
    "GSTIN of supplier",
    "Trade/Legal name",
    "Invoice number",
    "Invoice Date",
    "Taxable Value",
    "Integrated Tax",
    "Central Tax",
    "State/UT Tax",
    "Cess",
]
CENT = Decimal("0.01")
ZERO = Decimal("0.00")
ACTIONS = {
    "DUPLICATE_IN_BOOKS": "reversal_entry",
    "VALUE_MISMATCH": "vendor_email",
    "TAX_HEAD_MISMATCH": "vendor_email",
    "MISSING_IN_2B": "vendor_email",
    "AMBIGUOUS_MATCH": "ask_user",
    "PROBABLE_MATCH": "ask_user",
}


class Stop(ValueError):
    def __init__(self, code, file, detail=""):
        self.result = {"stopped": True, "code": code, "file": file, "detail": detail}


def clean(value):
    if isinstance(value, float):
        return format(Decimal(str(value)), "f")
    return "" if value is None else str(value).strip()


def header(value):
    return re.sub(r"[^a-z0-9]", "", clean(value).lower().replace("rs", ""))


def valid_gstin(value):
    if not re.fullmatch(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[A-Z0-9]", value):
        return False
    checksum = 0
    for i, c in enumerate(value[:-1]):
        carry, digit = divmod(int(c, 36) * (1 + i % 2), 36)
        checksum += carry + digit
    return (-checksum) % 36 == int(value[-1], 36)


def money(value, tax):
    s = clean(value)
    if tax and s in ("", "-"):
        return ZERO
    s = re.sub(r"^(?:Rs\.?|INR|₹|\?(?=[0-9]))\s*", "", s, flags=re.I)
    amount_re = r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,2}(?:,[0-9]{2})+,[0-9]{3})(?:\.[0-9]+)?|[+-]?\.[0-9]+"
    if not re.fullmatch(amount_re, s):
        raise ValueError("amount")
    n = Decimal(s.replace(",", ""))
    if n < 0:
        raise ValueError("negative")
    with localcontext(prec=28):
        return n.quantize(CENT, rounding=ROUND_HALF_UP)


def invoice_date(value):
    if isinstance(value, datetime):
        if value.time() != time():
            raise ValueError("time")
        return value.date()
    if isinstance(value, date):
        return value
    s = clean(value)
    match = re.fullmatch(r"([0-9]{1,4})([-./])([0-9]{1,2})\2([0-9]{1,4})", s)
    if not match:
        raise ValueError("date")
    first, _, month, last = match.groups()
    if len(first) == 4 and len(last) <= 2:
        return date(int(first), int(month), int(last))
    if len(last) == 4 and len(first) <= 2:
        return date(int(last), int(month), int(first))
    raise ValueError("year")


def records(path):
    if path.stat().st_size > 2**21:
        raise Stop("file_too_large", path.name)
    if path.suffix.lower() == ".xlsx":
        from openpyxl import load_workbook

        try:
            book = load_workbook(path, read_only=True, data_only=False)
            try:
                return list(book.worksheets[0].values)
            finally:
                book.close()
        except (ImportError, MemoryError):
            raise
        except Exception as exc:
            raise Stop("malformed_xlsx", path.name) from exc
    raw = path.read_bytes()
    try:
        data = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            data = raw.decode("cp1252")
        except UnicodeDecodeError as exc:
            raise Stop("invalid_encoding", path.name) from exc
    try:
        return list(csv.reader(io.StringIO(data, newline=""), strict=True))
    except csv.Error as exc:
        raise Stop("malformed_csv", path.name) from exc


def invoices(path):
    nonblank = [(n, cells) for n, cells in enumerate(records(path), 1) if any(map(clean, cells))]
    if not nonblank:
        raise Stop("empty_file", path.name)

    def locate(cells):
        titles = [header(x) for x in cells]
        found = {}
        for field, alias in zip(FIELDS, PORTAL, strict=True):
            pos = next((i for i, title in enumerate(titles) if title in (header(field), header(alias))), None)
            if pos is not None:
                found[field] = pos
        return found

    # Portal downloads put title rows (and a two-row header) above the columns: search the first ten
    # non-blank rows, each alone and then over the row below it (the lower cell unless it is blank).
    options = []
    for k in range(min(10, len(nonblank))):
        options.append((locate(nonblank[k][1]), k + 1))
        if k + 1 < min(10, len(nonblank)):
            hi, lo = list(nonblank[k][1]), list(nonblank[k + 1][1])
            size = max(len(hi), len(lo))
            hi, lo = hi + [None] * (size - len(hi)), lo + [None] * (size - len(lo))
            options.append((locate([b if clean(b) else a for a, b in zip(hi, lo, strict=True)]), k + 2))
    needed = [f for f in FIELDS if f != "cess"]
    full = [(found, start) for found, start in options if all(f in found for f in needed)]
    if not full:
        nearest = max((found for found, _ in options), key=lambda f: sum(x in f for x in needed))
        raise Stop("missing_column", path.name, next(f for f in needed if f not in nearest))
    index, start = full[0]
    body = nonblank[start:]
    if len(body) > 500:
        raise Stop("too_many_rows", path.name)
    out = []
    for n, cells in body:
        row = {k: cells[i] for k, i in index.items() if i < len(cells)}
        gstin = clean(row.get("gstin")).upper()
        raw = clean(row.get("invoice_no"))
        number = re.sub("[^A-Z0-9]", "", raw.upper())
        item = dict(n=n, ref=f"{path.name}:{n}", key=(gstin, number), tax=None)
        try:
            if path.suffix.lower() == ".xlsx" and (
                raw.startswith("=") or raw in ("#REF!", "#VALUE!", "#DIV/0!", "#N/A", "#NAME?", "#NUM!", "#NULL!")
            ):
                raise ValueError("Excel formula/error identifier")
            if not valid_gstin(gstin) or not number or re.fullmatch(r"[0-9]+(?:\.[0-9]+)?[Ee][+-]?[0-9]+", raw):
                raise ValueError("identifier")
            amounts = [money(row.get(k), k != "taxable_value") for k in FIELDS[4:]]
            if amounts[0] == 0:
                raise ValueError("taxable_value")
            item.update(day=invoice_date(row.get("invoice_date")), amounts=amounts, tax=sum(amounts[1:]))
        except (ValueError, InvalidOperation):
            pass
        out.append(item)
    return out


def distance(a, b):
    if a.isdigit() and b.isdigit() and a.lstrip("0") == b.lstrip("0"):
        return 1
    if abs(len(a) - len(b)) > 2:
        return 3
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        curr = [i]
        for j, y in enumerate(b, 1):
            curr.append(min(curr[-1] + 1, prev[j] + 1, prev[j - 1] + (x != y)))
        prev = curr
    return prev[-1]


def near(a, b):
    return all(abs(x - y) <= 1 for x, y in zip(a["amounts"], b["amounts"], strict=True))


def judge(books_path, two_path):
    with localcontext(prec=64):
        return _judge(books_path, two_path)


def _judge(books_path, two_path):
    books_path, two_path = map(Path, (books_path, two_path))
    try:
        if books_path.samefile(two_path):
            raise Stop("same_file", books_path.name)
        books, two = invoices(books_path), invoices(two_path)
    except Stop as exc:
        return exc.result
    except OSError as exc:
        return {"stopped": True, "code": "unreadable_file", "detail": str(exc)}
    results = []

    def add(category, b=None, t=None, supported=ZERO, candidates=()):
        bt = b["tax"] if b and category != "INVALID_ROW" else None
        tt = t["tax"] if t and category != "INVALID_ROW" else None
        results.append(
            dict(
                id=f"PR-{b['n']}" if b else f"2B-{t['n']}",
                category=category,
                gstin=(b or t)["key"][0],
                books_ref=b["ref"] if b else None,
                gstr2b_ref=t["ref"] if t else None,
                books_tax=bt,
                gstr2b_tax=tt,
                itc_supported_by_2b=supported,
                at_risk=(bt or ZERO) - supported,
                action=ACTIONS.get(category),
                candidate_refs=[x["ref"] for x in candidates],
            )
        )

    available = {}
    for t in two:
        if t["tax"] is None or t["key"] in available:
            add("INVALID_ROW", t=t)
        else:
            available[t["key"]] = t
    seen = set()
    unpaired = []
    for b in books:
        key = b["key"]
        if b["tax"] is None:
            add("INVALID_ROW", b)
            continue
        if key in seen:
            add("DUPLICATE_IN_BOOKS", b)
            continue
        seen.add(key)
        t = available.pop(key, None)
        if t is None:
            unpaired.append(b)
        elif near(b, t):
            add("MATCHED", b, t, b["tax"])
        elif abs(b["tax"] - t["tax"]) <= 1 and abs(b["amounts"][1] - t["amounts"][1]) > 1:
            add("TAX_HEAD_MISMATCH", b, t)
        else:
            add("VALUE_MISMATCH", b, t, min(b["tax"], t["tax"]))
    choices = defaultdict(list)
    for b in unpaired:
        for t in available.values():
            if b["key"][0] == t["key"][0] and abs((b["day"] - t["day"]).days) <= 7 and near(b, t):
                d = distance(b["key"][1], t["key"][1])
                if d <= 2:
                    choices[b["n"]].append((d, t))
    # Pencil-and-paper procedure: cross out mutually unique minimums, then list residual ties.
    waiting = {b["n"]: b for b in unpaired}
    while waiting:
        edges = [(d, n, t) for n in waiting for d, t in choices[n] if t["key"] in available]
        books_costs, portal_costs = defaultdict(list), defaultdict(list)
        for cost, n, t in edges:
            books_costs[n].append(cost)
            portal_costs[t["n"]].append(cost)

        def unique_minimum(costs):
            lowest = min(costs)
            return lowest if costs.count(lowest) == 1 else None

        left = {n: unique_minimum(v) for n, v in books_costs.items()}
        right = {n: unique_minimum(v) for n, v in portal_costs.items()}
        winners = [(n, t) for cost, n, t in edges if left[n] == cost == right[t["n"]]]
        if not winners:
            break
        for n, t in winners:
            add("PROBABLE_MATCH", waiting.pop(n), t, candidates=[t])
            del available[t["key"]]
    for n, b in waiting.items():
        options = [(d, t) for d, t in choices[n] if t["key"] in available]
        if options:
            best = min(d for d, t in options)
            add("AMBIGUOUS_MATCH", b, candidates=[t for d, t in options if d == best])
        else:
            add("MISSING_IN_2B", b)
    for t in available.values():
        add("MISSING_IN_BOOKS", t=t)
    results.sort(key=lambda x: (not x["id"].startswith("PR"), int(x["id"].split("-")[1])))
    totals = {}
    for name, field in (
        ("books_itc", "books_tax"),
        ("gstr2b_itc", "gstr2b_tax"),
        ("itc_supported_by_2b", "itc_supported_by_2b"),
        ("at_risk", "at_risk"),
        ("held_pending_confirmation", "books_tax"),
    ):
        entries = [r for r in results if r[field] is not None]
        if name == "held_pending_confirmation":
            entries = [r for r in entries if r["action"] == "ask_user"]
        if name in ("at_risk", "itc_supported_by_2b"):
            entries = [r for r in entries if r[field] > 0]
        totals[name] = dict(amount=sum((r[field] for r in entries), ZERO), item_ids=[r["id"] for r in entries])
    by_gstin = defaultdict(list)
    books_invoices = defaultdict(int)
    for r in results:
        if r["books_ref"] is not None:
            books_invoices[r["gstin"]] += 1
        if r["at_risk"] > ZERO or r["action"] is not None:
            by_gstin[r["gstin"]].append(r)
    suppliers = []
    for gstin, items in by_gstin.items():
        problems = defaultdict(int)
        for r in items:
            problems[r["category"]] += 1
        suppliers.append(
            dict(
                gstin=gstin,
                invoices=books_invoices[gstin],
                problems=dict(problems),
                itc_at_risk=sum((r["at_risk"] for r in items), ZERO),
                itc_held=sum(
                    (
                        r["books_tax"] or ZERO
                        for r in items
                        if r["category"] in ("PROBABLE_MATCH", "AMBIGUOUS_MATCH") and r["action"] == "ask_user"
                    ),
                    ZERO,
                ),
            )
        )
    suppliers.sort(key=lambda s: (-s["itc_at_risk"], s["gstin"]))
    return dict(
        items=results,
        totals=totals,
        suppliers=suppliers,
        flagged=[r for r in results if r["category"] != "MATCHED"],
    )


if __name__ == "__main__":
    print(json.dumps(judge(*sys.argv[1:]), default=str, indent=2))
