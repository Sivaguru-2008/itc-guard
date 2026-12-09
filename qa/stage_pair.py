"""Stage two reserved cases under separate directories. Print one standard instruction per judge."""

import argparse
import shutil
from pathlib import Path

from qa.excel_cases import PAIRS, ROOT


def stage(pair):
    for lane, kind in (("judge_a", "normal"), ("judge_b", "hard")):
        dest = ROOT / "inputs" / lane / f"pair{pair}"
        case = ROOT / f"qa/judge_cases/pair{pair}_{kind}"
        files = sorted(case.iterdir())
        books = next(p for p in files if p.stem in ("purchase_register", "Purchases Sept"))
        portal = next(p for p in files if p.stem in ("gstr2b", "Supplier statement"))
        dest.mkdir(parents=True, exist_ok=True)
        for p in (books, portal):
            target = dest / p.name
            if target.exists() and target.read_bytes() != p.read_bytes():
                raise SystemExit(f"Staging conflict at {target}; existing judge input preserved")
            if not target.exists():
                shutil.copyfile(p, target)
        instruction = (ROOT / "agent/standard_instruction.txt").read_text().strip()
        for marker, p in (("purchase_register.csv", books), ("gstr2b.csv", portal)):
            instruction = instruction.replace(marker, (Path(lane) / dest.name / p.name).as_posix())
        print(lane, instruction)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("pair", type=int, choices=range(1, len(PAIRS) + 1))
    stage(parser.parse_args().pair)
