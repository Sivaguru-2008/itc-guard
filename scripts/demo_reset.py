"""Phase 8 demo reset: back up the demo state, then start from an empty DB with a fresh audit chain.

  python scripts/demo_reset.py            (normally via  .\\make.ps1 demo-reset, which also restarts the viewer)

1. Copies outputs/itc.db (+ -wal / -shm) and outputs/itc.db.audit_checkpoint.json into
   outputs/backups/<UTC ts>/ and checks each copy byte-for-byte before removing anything.
2. Moves whatever is in inputs/judge_a, inputs/judge_b and loose inputs/*.csv|*.xlsx into the same
   backup folder (nothing is deleted outright), then leaves both judge folders empty.
3. Creates a new outputs/itc.db with the full schema and one audit row ``demo_reset`` (outcome ``ok``),
   so the hash chain and its external checkpoint start fresh and verify.

Never touches TrueForge's own data. Prints the backup folder; exit 1 if any step fails.
"""

from __future__ import annotations

import filecmp
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from itc_guard.audit import default_checkpoint_path, verify_chain  # noqa: E402
from itc_guard.store import ITCStore  # noqa: E402

OUTPUTS = REPO / "outputs"
INPUTS = REPO / "inputs"
LANES = ("judge_a", "judge_b")


def reset(db_path: Path = OUTPUTS / "itc.db", inputs: Path = INPUTS) -> Path:
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup = db_path.parent / "backups" / ts
    backup.mkdir(parents=True, exist_ok=False)

    state = [db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm"), default_checkpoint_path(db_path)]
    for src in state:
        if src.exists():
            dst = backup / src.name
            shutil.copy2(src, dst)
            if not filecmp.cmp(src, dst, shallow=False):
                raise RuntimeError(f"backup copy differs: {src.name}")
    for src in state:
        src.unlink(missing_ok=True)

    moved = backup / "inputs"
    for lane in LANES:
        folder = inputs / lane
        if folder.exists() and any(folder.iterdir()):
            shutil.move(str(folder), str(moved / lane))
        folder.mkdir(parents=True, exist_ok=True)
    for loose in [*inputs.glob("*.csv"), *inputs.glob("*.xlsx")]:
        (moved / "loose").mkdir(parents=True, exist_ok=True)
        shutil.move(str(loose), str(moved / "loose" / loose.name))

    store = ITCStore(db_path)
    backup_ref = backup.relative_to(REPO).as_posix() if backup.is_relative_to(REPO) else backup.as_posix()
    store.log_audit("demo_reset", {"backup": backup_ref}, "ok")
    del store
    return backup


def main() -> int:
    backup = reset()
    db = OUTPUTS / "itc.db"
    ok, rows, msg = verify_chain(db)
    st = ITCStore(db)
    counts = {t: st.count_rows(t) for t in ("datasets", "action_executions", "outbox", "ledger")}
    lanes = {lane: sorted(p.name for p in (INPUTS / lane).iterdir()) for lane in LANES}
    print(f"backup: {backup.relative_to(REPO).as_posix()}")
    print(f"new db: {db.relative_to(REPO).as_posix()} " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    print(f"audit:  {msg}")
    print("inputs: " + ", ".join(f"{k}={len(v)} files" for k, v in lanes.items()))
    clean = ok and rows == 1 and not any(counts.values()) and not any(lanes.values())
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
