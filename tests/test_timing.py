"""500 + 500 rows must reconcile in under 1 second (Phase 2 requirement)."""

import time

from helpers import load_gen_case, write_pair

from itc_guard.engine import run

LIMIT_SECONDS = 1.0


def test_500_by_500_rows_under_one_second(tmp_path):
    gen = load_gen_case()
    faults = {"dup": 5, "taxhead": 5, "value": 8, "typo": 4, "missing2b": 6, "missingbooks": 6, "invalid": 6}
    faults |= {"inject": 2, "formats": 120}
    register_csv, gstr2b_csv, _ = gen.build_case(500, 113, faults)
    reg, g2b = write_pair(tmp_path, register_csv, gstr2b_csv)
    assert register_csv.count(b"\n") - 1 == 500 and gstr2b_csv.count(b"\n") - 1 >= 495

    timings = []
    for _ in range(3):
        start = time.perf_counter()
        report = run(reg, g2b)
        timings.append(time.perf_counter() - start)
    assert report.status == "ok"
    print(f"\n500x{report.row_counts['gstr2b']} rows: " + ", ".join(f"{t * 1000:.0f} ms" for t in timings))
    assert max(timings) < LIMIT_SECONDS
