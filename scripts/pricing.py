"""Cost a live run from its token counts and docs/PRICES.md, and keep the Phase 5 spend ledger.

- ``load_prices()`` parses the price tables in ``docs/PRICES.md`` (keyed by TrueForge model FQN).
- ``run_cost()`` costs one run from TrueForge turn metrics (cache reads / writes priced separately).
- ``projected_run_cost()`` is the pre-run worst case the budget guard checks before starting a run.
- ``append_ledger()`` / ``ledger_total()`` keep a running total across invocations in
  ``outputs/runs/spend-ledger.jsonl`` (gitignored), so the per-phase cap holds across many commands.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
PRICES_PATH = REPO / "docs" / "PRICES.md"
LEDGER_PATH = REPO / "outputs" / "runs" / "spend-ledger.jsonl"
DEFAULT_PHASE = "phase5"
DEFAULT_PHASE_CAP_USD = 13.0

# Pre-run worst case, from the heaviest runs measured so far (docs/RESULTS.md §3-4):
# c12 untuned v0 = 778,658 in / 4,229 out; stop cases c08/c08b <= 10,850 in / 147 out;
# every other case <= 111,821 in / 2,350 out.
CASE_PRIOR_TOKENS: dict[str, tuple[int, int]] = {
    "c12_everything_500": (800_000, 10_000),
    "c08_stop_missing_column": (30_000, 2_000),
    "c08b_stop_empty": (30_000, 2_000),
}
DEFAULT_PRIOR_TOKENS = (150_000, 5_000)
OBSERVED_SAFETY_FACTOR = 1.5

_ROW_RE = re.compile(r"^\|\s*`(?P<fqn>[^`]+)`\s*\|\s*`(?P<gid>[^`]+)`\s*\|(?P<rest>.*)\|\s*$")
_TIER_RE = re.compile(r">=\s*[\d,]+\s*tok:\s*(?P<i>[\d.]+)\s*/\s*(?P<o>[\d.]+)")


@dataclass(frozen=True)
class Price:
    fqn: str
    gateway_id: str
    vendor: str
    input_per_m: float
    output_per_m: float
    cache_read_per_m: float
    cache_write_per_m: float
    tier_input_per_m: float | None = None
    tier_output_per_m: float | None = None


def load_prices(path: Path = PRICES_PATH) -> dict[str, Price]:
    prices: dict[str, Price] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _ROW_RE.match(line.strip())
        if not m:
            continue
        cells = [c.strip() for c in m.group("rest").split("|")]
        # vendor | input | output | cache read | cache write | context | status | tier
        if len(cells) < 8:
            continue
        tier = _TIER_RE.search(cells[7])
        prices[m.group("fqn")] = Price(
            fqn=m.group("fqn"),
            gateway_id=m.group("gid"),
            vendor=cells[0],
            input_per_m=float(cells[1]),
            output_per_m=float(cells[2]),
            cache_read_per_m=float(cells[3]),
            cache_write_per_m=float(cells[4]),
            tier_input_per_m=float(tier.group("i")) if tier else None,
            tier_output_per_m=float(tier.group("o")) if tier else None,
        )
    return prices


def price_for(model: str, prices: dict[str, Price] | None = None) -> Price:
    prices = prices if prices is not None else load_prices()
    if model not in prices:
        raise KeyError(f"no price for model {model!r} in docs/PRICES.md; add a cited row before a live run")
    return prices[model]


def run_cost(
    price: Price,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    *,
    worst_tier: bool = False,
) -> float:
    in_rate = price.tier_input_per_m if (worst_tier and price.tier_input_per_m) else price.input_per_m
    out_rate = price.tier_output_per_m if (worst_tier and price.tier_output_per_m) else price.output_per_m
    cr = max(0, int(cache_read_tokens or 0))
    cw = max(0, int(cache_write_tokens or 0))
    uncached = max(0, int(input_tokens or 0) - cr - cw)
    usd = (
        uncached * in_rate
        + cr * price.cache_read_per_m
        + cw * price.cache_write_per_m
        + max(0, int(output_tokens or 0)) * out_rate
    ) / 1_000_000
    return round(usd, 6)


def projected_run_cost(price: Price, case_name: str, observed_costs: list[float]) -> float:
    """Worst-case cost of the next run: case prior at tier rates, or 1.5x the dearest run seen so far."""
    prior_in, prior_out = CASE_PRIOR_TOKENS.get(case_name, DEFAULT_PRIOR_TOKENS)
    prior = run_cost(price, prior_in, prior_out, worst_tier=True)
    seen = max(observed_costs) * OBSERVED_SAFETY_FACTOR if observed_costs else 0.0
    return round(max(prior, seen), 6)


def charged_cost(our_cost: float, gateway_cost: float | None) -> float:
    """Budget charge for a run: the larger of our token-based cost and the gateway-reported cost."""
    if isinstance(gateway_cost, (int, float)) and gateway_cost > our_cost:
        return round(float(gateway_cost), 6)
    return round(our_cost, 6)


def phase_name() -> str:
    return os.environ.get("ITC_SPEND_PHASE", DEFAULT_PHASE).strip() or DEFAULT_PHASE


def phase_cap_usd() -> float:
    try:
        return float(os.environ.get("ITC_PHASE_CAP_USD", DEFAULT_PHASE_CAP_USD))
    except ValueError:
        return DEFAULT_PHASE_CAP_USD


def append_ledger(entry: dict[str, Any], path: Path = LEDGER_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "phase": phase_name(), **entry}
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def ledger_rows(path: Path = LEDGER_PATH, phase: str | None = None) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    phase = phase or phase_name()
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            if row.get("phase") == phase:
                rows.append(row)
    return rows


def ledger_total(path: Path = LEDGER_PATH, phase: str | None = None) -> float:
    return round(sum(float(r.get("charged_usd", 0.0)) for r in ledger_rows(path, phase)), 6)
