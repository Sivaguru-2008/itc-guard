# TrueForge upstream PR prep — Phase 4E (split PRs)

No PR was opened, and nothing was posted or pushed. Both branches live locally in `refs/trueforge`, rebased onto upstream base `7b47961` (`Add list_artifacts tool (#1568)`).

---

## PR 1 — Docs: `iteration_limit` default and per-phase semantics

- **Local branch:** `refs/trueforge` → `docs/iteration-limit-semantics` (commit `d0df073`, base `7b47961`)

### PR title

`docs: clarify per-phase iteration_limit semantics and default 512`

### PR description

`docs/create-agent/overview.mdx` previously stated in the **Iteration limit** accordion that `iteration_limit` defaults to `100` and limits a single turn, while the `config` table below already lists `512` (matching `DEFAULT_AGENT_CONFIG_ITERATION_LIMIT` in source) and the runtime resets `this.iterations` after approval or question pauses (`AgentThread.resetRunningPhaseMetrics()`).

This docs-only PR updates `docs/create-agent/overview.mdx` so both sections agree on:

1. The default value of `512`.
2. `iteration_limit` counting per resumed phase, because approval and question pauses start a new phase.

### Diff stat

```text
 docs/create-agent/overview.mdx | 4 ++--
 1 file changed, 2 insertions(+), 2 deletions(-)
```

### Checks

- `pnpm format:check` — passed (`All matched files use Prettier code style!`; note `.prettierignore` excludes `*.mdx`, so LF line endings and MDX text on `docs/create-agent/overview.mdx` were verified directly).

---

## PR 2 — Feature: opt-in `turn_iteration_limit`

- **Local branch:** `refs/trueforge` → `fix/iteration-limit-per-turn` (commit `fa54a84`, base `7b47961`)

### PR title

`feat(core): add opt-in turn-wide iteration limit`

### Issue and finding

`iteration_limit` resets when an agent pauses for approval or a user question, because `TurnHandle` calls `orchestrator.resetRunningPhaseMetrics()` on pause (`AgentThread.resetRunningPhaseMetrics()` sets `this.iterations = 0`). With a model that repeatedly requests an approval-gated tool, `iteration_limit` therefore caps each resumed phase rather than the whole turn. In our Ollama 7B spike, the agent reached 157 approval pauses in one turn with `iteration_limit: 10`.

This PR preserves the existing per-phase `iteration_limit` default for backwards compatibility and adds an opt-in `config.turn_iteration_limit` (`1–1024`, unset by default) that enforces a cap across approval/question pauses and turn rebuilds.

### PR description

- Adds `turn_iteration_limit` (`z.number().int().positive().max(1024).optional()`) to `RuntimeConfigSchema` in `packages/trueforge-core/src/agent-session/schemas/agentSpec.ts` and `turnIterationLimit` to `AgentDefinition` / `TurnResourceResolver`.
- Adds `TurnIterationCounter` shared across the main thread and sub-agents for a turn, constructed in `SessionHandle.assembleTurn()` (`0` for new turns, `input.previous?.snapshot.metrics.turn_iterations ?? 0` when `input.resuming` is true).
- Persists `turn_iterations` inside existing `AgentThreadMetrics` (`checkpoint.metrics.turn_iterations` in `TurnMetricsCheckpoint`) rather than adding new `TurnCheckpoint` / store columns or touching Postgres/SQLite turn queries and types:
  - `AgentThread.stepLLMCall()` increments `this.metrics.turn_iterations` alongside `this.iterations`, and `resetRunningPhaseMetrics()` clears the per-phase delta.
  - `addAgentThreadMetrics()` sums `turn_iterations`, so existing `foldTurnMetricsCheckpoint()` + `jsonbSetTurnMetrics()` in Postgres, SQLite, and `InMemorySessionStore` fold and persist the cumulative turn count atomically across pause, resume, and terminal transitions.
  - `toTurnMetrics()` and `recordedTurnMetrics()` keep emitting only the 7 billable fields, leaving `TurnMetrics`, `TurnState`, and `openapi.json` unchanged.
- Keeps `turnIterationCounter` optional on `AgentThreadConstructorInput` so existing callers and test fixtures require no boilerplate edits.
- Documents `turn_iteration_limit` in `docs/create-agent/overview.mdx` without duplicating PR 1's `iteration_limit` edits. No generated SDK or OpenAPI files are modified.

### Diff stat

- **Before (Phase 4D):** `40 files changed, 287 insertions(+), 11 deletions(-)`
- **After (Phase 4E):** `15 files changed, 329 insertions(+), 5 deletions(-)`

```text
 .changeset/quiet-tigers-turn.md                    |   5 +
 docs/create-agent/overview.mdx                     |   3 +
 .../src/agent-session/SessionHandle.ts             |  13 ++
 .../src/agent-session/TurnResourceResolver.ts      |   1 +
 .../src/agent-session/schemas/agentSpec.ts         |   7 +
 .../src/core/runtime/AgentDefinition.ts            |   1 +
 .../trueforge-core/src/core/runtime/AgentThread.ts |  17 ++
 .../src/core/runtime/AgentThread.types.ts          |   2 +
 .../src/core/runtime/TurnIterationCounter.ts       |  16 ++
 .../trueforge-core/src/core/runtime/metrics.ts     |   2 +
 .../tests/agent-session/agentSpecDefaults.test.ts  |  18 ++
 .../agent-session/store/storeContractSuite.ts      |  13 +-
 .../tests/agent-session/testHelpers.ts             |   1 +
 .../tests/agent-session/turnResume.test.ts         | 229 +++++++++++++++++++++
 .../tests/orchestration/helpers/helpers.ts         |   6 +-
 15 files changed, 329 insertions(+), 5 deletions(-)
```

### Checks

New/updated regression coverage:

- `validates the optional turn-wide iteration limit` (`agentSpecDefaults.test.ts`) — passed.
- `resets iteration_limit for each resumed phase by default` (`turnResume.test.ts`) — passed.
- `enforces turn_iteration_limit across repeated approval pauses` (`turnResume.test.ts`) — passed.
- `persists turn_iterations across rebuildTurn and starts a new turn at zero` (`turnResume.test.ts`) — passed.
- `adds each pause once and adds nothing on resume` (`storeContractSuite.ts`) — asserts `pausedTurn.snapshot.metrics.turn_iterations` folds across pauses without changing store inputs/queries.

Validation results on `fa54a84`:

- `pnpm format:check` — passed (`All matched files use Prettier code style!`).
- `pnpm typecheck` — passed across all 5 packages (`trueforge-core`, `assistant-ui-runtime`, `trueforge-ui`, `trueforge`, `frontend`).
- `pnpm lint:ci --no-cache` — passed.
- `pnpm test:trueforge-core` — passed: **69 suites passed, 847 passed, 4 skipped**.
- `pnpm test:assistant-ui-runtime` — passed: **27 files passed, 326 passed**.
- `pnpm test:trueforge-ui` — Vitest passed: **279 files passed, 2,526 passed**; `pnpm test:package` (`test/packageExports.smoke.mjs`) failed only because the local checkout path (`E:\itc gaurd`) contains a space and upstream's `packageExports.smoke.mjs` calls `execFileSync('pnpm', ['pack', '--pack-destination', tempDir], { shell: true })` unquoted on Windows.
- `pnpm test:trueforge` — passed: **93 suites passed, 2 skipped; 1,040 passed, 8 skipped**.
- `pnpm test:frontend` — passed: **6 suites passed, 18 passed**.
- `pnpm test:store:sqlite` — passed: **15 suites passed, 275 passed, 1 skipped**.
- `pnpm test:store:local` — failed to start the ephemeral Postgres container (`postgres:17-alpine`) because the Docker Desktop engine (`//./pipe/dockerDesktopLinuxEngine`) could not start in this environment; SQLite store suite passed as above.
