# Model prices — TrueFoundry AI Gateway (Phase 5)

Prices used by `scripts/run_suite.py --budget-usd` / `scripts/run_heldout.py --budget-usd` to cost every
live run (`scripts/pricing.py` parses the table below; edit a row only with a new citation).

## Where these prices were read (2026-12-09)

- **Source:** TrueFoundry's public pricing catalog, the JSON that the Models page
  (<https://www.truefoundry.com/models>) loads from <https://www.truefoundry.com/models/api/models>.
  Rows below are the 36 entries with `provider: "truefoundry-managed"` (the `tfy-managed/*` models our
  gateway key can call). TrueFoundry's docs say the gateway's cost tracking uses this same catalog
  ("TrueFoundry maintains a pricing catalog that AI Gateway uses for public cost tracking … also viewable
  on the public TrueFoundry Models dashboard" — `docs/ai-gateway/cost-tracking`), and the managed-models
  page shows the per-model input/output price per million tokens in the gateway UI
  (`docs/ai-gateway/truefoundry-managed` → "Select Models").
- **Snapshot kept in the repo:** [`docs/evidence/tfy_managed_catalog_2026-12-09.json`](evidence/tfy_managed_catalog_2026-12-09.json)
  (pricing fields only).
- **Availability:** every row was also returned by `GET https://gateway.truefoundry.ai/models` with our key
  on 2026-12-09 (no spend). "Tools" = the catalog lists `function_calling` in `features`; only those
  chat models are listed here (31 of 36; the other 5 are embedding / OCR / decision models).
- **Cross-check:** TrueForge reads the gateway's own per-call `costInUSD` from the usage block
  (`refs/trueforge/packages/trueforge-core/src/core/llm/VercelAILLM.ts`, `cost_in_usd`) and reports it
  as `turn.done.state.metrics.total_cost_in_usd`. The runners log both figures and the budget guard
  charges the larger of the two.

## How a run is costed

`cost = (input − cache_read − cache_write) × input + cache_read × cache_read_rate + cache_write × cache_write_rate + output × output`,
using TrueForge's per-turn token metrics (`total_input_tokens` includes cached tokens). The **Tier**
column is the rate above a per-request context size; costs use the base rate, and the
pre-run projection uses the tier rate (worst case).

## Price table (USD per 1M tokens, cheapest input first)

| TrueForge model | Gateway model id | Vendor | Input | Output | Cache read | Cache write | Context | Catalog status | Tier (in/out) |
|---|---|---|---:|---:|---:|---:|---:|---|---|
| `tfy-gateway/openai-gpt-oss-20b` | `tfy-managed/openai-gpt-oss-20b` | OpenAI | 0.030 | 0.140 | 0.0000 | 0.0000 | 131,072 | active | — |
| `tfy-gateway/claude-haiku-5-5` | `tfy-managed/claude-haiku-5-5` | Anthropic | 0.100 | 0.500 | 0.0100 | 0.1250 | 1,000,000 | active | >=100,000 tok: 0.500/2.500 |
| `tfy-gateway/gpt-6-luna` | `tfy-managed/gpt-6-luna` | OpenAI | 0.100 | 0.500 | 0.0100 | 0.1250 | 1,050,000 | active | — |
| `tfy-gateway/deepseek-v4-flash-0731` | `tfy-managed/deepseek-v4-flash-0731` | DeepSeek | 0.140 | 0.280 | 0.0300 | 0.0000 | 1,048,576 | not listed | — |
| `tfy-gateway/mimo-v2-6-flash` | `tfy-managed/mimo-v2.6-flash` | Xiaomi | 0.140 | 0.280 | 0.0028 | 0.0000 | 1,048,576 | active | — |
| `tfy-gateway/glm-5-3-flash` | `tfy-managed/glm-5.3-flash` | Z.ai (Zhipu) | 0.150 | 0.500 | 0.0300 | 0.0000 | 1,310,720 | active | — |
| `tfy-gateway/minimax-m3-1-flash` | `tfy-managed/minimax-m3.1-flash` | MiniMax | 0.150 | 0.600 | 0.0150 | 0.0000 | 1,048,576 | active | — |
| `tfy-gateway/qwen3-8-27b` | `tfy-managed/qwen3.8-27b` | Alibaba (Qwen) | 0.150 | 1.875 | 0.0380 | 0.0000 | 262,144 | active | — |
| `tfy-gateway/nemotron-3-5-super-vl` | `tfy-managed/nemotron-3-5-super-vl` | NVIDIA | 0.200 | 0.500 | 0.0400 | 0.0000 | 1,048,576 | active | — |
| `tfy-gateway/deepseek-v4-1-flash` | `tfy-managed/deepseek-v4.1-flash` | DeepSeek | 0.300 | 1.200 | 0.0120 | 0.0000 | 1,048,576 | not listed | — |
| `tfy-gateway/gpt-oss-120b` | `tfy-managed/gpt-oss-120b` | OpenAI | 0.350 | 0.750 | 0.3500 | 0.0000 | 131,072 | active | — |
| `tfy-gateway/glm-5-4` | `tfy-managed/glm-5-4` | Z.ai (Zhipu) | 0.400 | 2.464 | 0.0744 | 0.0000 | 1,048,576 | active | — |
| `tfy-gateway/mimo-v2-6-pro` | `tfy-managed/mimo-v2.6-pro` | Xiaomi | 0.435 | 0.870 | 0.0036 | 0.0000 | 1,048,576 | active | — |
| `tfy-gateway/minimax-m3` | `tfy-managed/minimax-m3` | MiniMax | 0.600 | 2.400 | 0.0700 | 0.0000 | 1,048,576 | active | — |
| `tfy-gateway/nemotron-3-ultra` | `tfy-managed/nemotron-3-ultra` | NVIDIA | 0.600 | 3.600 | 0.2500 | 0.0000 | 1,000,000 | active | — |
| `tfy-gateway/mistral-large-4` | `tfy-managed/mistral-large-4` | Mistral | 0.700 | 2.100 | 0.0700 | 0.0000 | 1,048,576 | preview | — |
| `tfy-gateway/kimi-k2-7-code` | `tfy-managed/kimi-k2.7-code` | Moonshot (Kimi) | 0.950 | 4.000 | 0.1900 | 0.8500 | 262,144 | active | — |
| `tfy-gateway/ergo-1-0` | `tfy-managed/ergo-1-0` | Amazon | 1.000 | 3.000 | 0.0300 | 0.0000 | 1,048,568 | active | — |
| `tfy-gateway/claude-haiku-4-5` | `tfy-managed/claude-haiku-4-5-20251001` | Anthropic | 1.000 | 5.000 | 0.1000 | 1.2500 | 200,000 | active | — |
| `tfy-gateway/gpt-6-1-terra` | `tfy-managed/gpt-6.1-terra` | OpenAI | 1.000 | 5.000 | 0.0500 | 1.2500 | 1,050,000 | active | >=272,000 tok: 2.000/7.500 |
| `tfy-gateway/deepseek-v4-pro-0813` | `tfy-managed/deepseek-v4-pro-0813` | DeepSeek | 1.320 | 3.960 | 0.1300 | 0.0000 | 1,048,576 | active | — |
| `tfy-gateway/grok-4-7` | `tfy-managed/grok-4.7` | xAI | 2.000 | 6.000 | 0.5000 | 0.0000 | 500,000 | active | — |
| `tfy-gateway/qwen3-8-max` | `tfy-managed/qwen3.8-max` | Alibaba (Qwen) | 2.000 | 6.000 | 0.2500 | 2.5000 | 1,000,000 | active | — |
| `tfy-gateway/claude-sonnet-5-5` | `tfy-managed/claude-sonnet-5-5` | Anthropic | 2.000 | 10.000 | 0.1000 | 2.5000 | 1,000,000 | active | — |
| `tfy-gateway/gpt-6-1-sol` | `tfy-managed/gpt-6.1-sol` | OpenAI | 2.000 | 10.000 | 0.1000 | 2.5000 | 1,050,000 | active | — |
| `tfy-gateway/gpt-6-2-sol` | `tfy-managed/gpt-6.2-sol` | OpenAI | 2.000 | 10.000 | 0.1000 | 2.5000 | 1,050,000 | active | >=272,000 tok: 4.000/15.000 |
| `tfy-gateway/glm-5-3` | `tfy-managed/glm-5.3` | Z.ai (Zhipu) | 2.800 | 8.800 | 0.2600 | 0.0000 | 1,310,720 | not listed | — |
| `tfy-gateway/kimi-k3` | `tfy-managed/kimi-k3` | Moonshot (Kimi) | 3.000 | 15.000 | 0.3000 | 3.5625 | 1,048,576 | active | — |
| `tfy-gateway/claude-opus-5-5` | `tfy-managed/claude-opus-5-5` | Anthropic | 4.000 | 20.000 | 0.2000 | 5.0000 | 1,000,000 | active | — |
| `tfy-gateway/gpt-6-2-astra` | `tfy-managed/gpt-6.2-astra` | OpenAI | 8.000 | 40.000 | 0.4000 | 10.0000 | 1,050,000 | active | >=272,000 tok: 16.000/60.000 |
| `tfy-gateway/gpt-6-astra` | `tfy-managed/gpt-6-astra` | OpenAI | 10.000 | 50.000 | 1.0000 | 12.5000 | 1,050,000 | active | — |

## Virtual models (filled after the lead creates them in the gateway UI)

A virtual model is priced at the **more expensive** of its targets, so the budget guard can never
under-count a run that failed over. Rows are added here once `itc-guard-model` exists.

| TrueForge model | Gateway model id | Vendor | Input | Output | Cache read | Cache write | Context | Catalog status | Tier (in/out) |
|---|---|---|---:|---:|---:|---:|---:|---|---|
