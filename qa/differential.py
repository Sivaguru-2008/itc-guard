"""Compare judge and application down to each source reference, action and paise."""

import argparse
import json
import random
from collections import Counter
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from itc_guard.engine import run
from itc_guard.report import build_supplier_ranking
from qa.excel_cases import EDGES, EDITS, ROOT, inputs
from qa.judge_oracle import judge

MONEY = ("books_tax", "gstr2b_tax", "itc_supported_by_2b", "at_risk")


def compare(paths):
    expected = judge(*paths)
    report = run(*paths)
    actual = report.to_dict()
    if expected.get("stopped") or actual["status"] == "stopped":
        stop = actual.get("stop") or {}
        if (expected.get("code"), expected.get("file")) != (stop.get("code"), stop.get("file")):
            return f"stop: expected {expected.get('code', 'ok')}, got {stop.get('code', 'ok')}"
        if expected.get("detail") and expected["detail"] not in stop["message"]:
            return "stop omits detail " + expected["detail"]
        return None
    exp = {r["id"]: r for r in expected["items"]}
    act = {r["id"]: r for r in actual["items"]}
    if exp.keys() != act.keys():
        return f"item IDs differ: {sorted(exp.keys() ^ act.keys())[:4]}"
    for key, e in exp.items():
        a = act[key]
        for f in ("category", "books_ref", "gstr2b_ref", "action", "candidate_refs", *MONEY):
            ev, av = e.get(f), a.get(f)
            if f in MONEY and av is not None:
                av = Decimal(av)
            if f == "candidate_refs":
                av = av or []
            if ev != av:
                return f"{key} {f}: expected {ev}, got {av}"
    for name, e in expected["totals"].items():
        a = actual["totals"][name]
        if Decimal(a["amount"]) != e["amount"] or sorted(a["item_ids"]) != sorted(e["item_ids"]):
            return f"total {name}: amount or contributing IDs differ"
    ranking = build_supplier_ranking(report)
    if ranking.get("status") != "ok":
        return f"supplier ranking error: {ranking.get('error')}"
    exp_sup = expected["suppliers"]
    act_sup = ranking["suppliers"]
    if [s["gstin"] for s in exp_sup] != [s["gstin"] for s in act_sup]:
        return "supplier ordering/set differs from oracle"
    for es, ac in zip(exp_sup, act_sup, strict=True):
        if (
            Decimal(ac["itc_at_risk"]) != es["itc_at_risk"]
            or Decimal(ac["itc_held"]) != es["itc_held"]
            or ac["invoices"] != es["invoices"]
            or ac["problems"] != es["problems"]
        ):
            return f"supplier {es['gstin']} mismatch vs oracle"
    if Decimal(ranking["totals"]["itc_at_risk"]) != Decimal(actual["totals"]["at_risk"]["amount"]):
        return "supplier totals.itc_at_risk != report totals.at_risk"
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rows = []

    def check(group, label, paths, edits=()):
        try:
            discrepancy = compare(paths)
        except Exception as err:
            discrepancy = f"{type(err).__name__}: {err}"
        rows.append(dict(group=group, case=label, edits=list(edits), difference=discrepancy))

    for parent in ("cases", "outputs/heldout", "tests/blind_heldout", "tests/generated"):
        for case in sorted((ROOT / parent).glob("*/purchase_register.csv")):
            check(parent, case.parent.name, (case, case.with_name("gstr2b.csv")))
    for name in EDGES + EDITS:
        with TemporaryDirectory() as tmp:
            check("edge" if name in EDGES else "edit", name, inputs(tmp, [name]), [name])
    from qa.excel_cases import PAIRS

    for i, pair in enumerate(PAIRS, 1):
        for kind, edits in zip(("normal", "hard"), pair, strict=True):
            with TemporaryDirectory() as tmp:
                check("reserved", f"pair{i}_{kind}", inputs(tmp, edits, 7110 + i), edits)
    for seed in range(300):
        rng = random.Random(seed)
        edits = rng.sample(EDITS, rng.randint(2, 7))
        with TemporaryDirectory() as tmp:
            check("fuzz", str(seed), inputs(tmp, edits, seed), edits)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    for group in sorted({r["group"] for r in rows}):
        block = [r for r in rows if r["group"] == group]
        print(group, sum(r["difference"] is None for r in block), "/", len(block))
    differences = Counter(r["difference"] for r in rows if r["difference"])
    for message, count in differences.most_common(12):
        print(count, message)
    return int(bool(differences))


if __name__ == "__main__":
    raise SystemExit(main())
