# TrueForge upstream PR prep — Phase 4D

No PR was opened, and nothing was posted or pushed. The implementation is committed on the local branch `refs/trueforge` → `fix/iteration-limit-per-turn`.

## PR title

`feat(core): add opt-in turn-wide iteration limit`

## Issue and reproduction

`iteration_limit` resets when an agent pauses for approval or a user question. With a model that repeatedly requests an approval-gated tool, the limit therefore applies to each resumed phase rather than the whole turn. In the Ollama 7B spike, the agent reached 157 approval pauses in one turn with `iteration_limit: 10`.

The regression fixture uses a model that keeps calling an approval-gated tool, with each call approved. Before the fix, `iteration_limit: 2` allowed the flow to reach a third pause because the count restarted when the first two phases ended.

## Finding and the two readings

The docs had promised a turn-wide cap:

> “Max agent-loop iterations per turn (1–1024). A safety stop for runaway loops.”

The pause path instead reset the running phase. Its source comment says:

> “Drop this running phase's totals. The next one starts from zero.”

`AgentThread.resetRunningPhaseMetrics()` also sets `this.iterations = 0`, and `TurnHandle` calls it after a pause. These support two readings:

1. **Turn-wide contract:** the docs describe the intended safety cap, so the iteration count should span approval and question pauses.
2. **Per-phase contract:** the reset is intentional, so `iteration_limit` applies to each running phase and the docs overstated its scope.

This PR preserves the existing per-phase behavior by default and adds an explicit opt-in for the first reading. That keeps existing agents compatible while allowing callers that need a whole-turn bound to configure one.

## PR description

An approval or question pause starts a new agent phase, and `iteration_limit` currently resets with that phase. This can let a turn exceed the configured count when a model repeatedly requests gated actions; our Ollama 7B spike reached 157 approval pauses with `iteration_limit: 10`.

The docs previously described `iteration_limit` as applying per turn, while the pause code resets the phase counter. The code comment and runtime behavior support a per-phase reading, so this change keeps that behavior as the default and adds the opt-in `turn_iteration_limit` for users who need a cap across the full turn.

The new field is validated as a positive integer up to 1024, documented in the agent config, and enforced with a counter that persists through approval/question pauses and turn rebuilds. Reaching it ends the turn through the existing iteration-limit path. The docs now say that `iteration_limit` applies per resumed phase and use the source constant's default of 512. No SDK or `openapi.json` generation was run, and no generated SDK or OpenAPI files are included, as fork PRs should change source only.

## Files changed

The branch changes these 40 files:

- `.changeset/quiet-tigers-turn.md`
- `docs/create-agent/overview.mdx`
- `packages/trueforge-core/src/agent-session/SessionHandle.ts`
- `packages/trueforge-core/src/agent-session/TurnHandle.ts`
- `packages/trueforge-core/src/agent-session/TurnResourceResolver.ts`
- `packages/trueforge-core/src/agent-session/models/TurnRecord.ts`
- `packages/trueforge-core/src/agent-session/schemas/agentSpec.ts`
- `packages/trueforge-core/src/agent-session/store/ISessionStore.ts`
- `packages/trueforge-core/src/agent-session/store/InMemorySessionStore.ts`
- `packages/trueforge-core/src/core/runtime/AgentDefinition.ts`
- `packages/trueforge-core/src/core/runtime/AgentThread.ts`
- `packages/trueforge-core/src/core/runtime/AgentThread.types.ts`
- `packages/trueforge-core/src/core/runtime/AgentThreadOrchestrator.ts`
- `packages/trueforge-core/src/core/runtime/TurnIterationCounter.ts`
- `packages/trueforge-core/tests/agent-session/agentSpecDefaults.test.ts`
- `packages/trueforge-core/tests/agent-session/autoModel.test.ts`
- `packages/trueforge-core/tests/agent-session/capabilityState.test.ts`
- `packages/trueforge-core/tests/agent-session/resolveAgentSpec.test.ts`
- `packages/trueforge-core/tests/agent-session/store/storeContractSuite.ts`
- `packages/trueforge-core/tests/agent-session/testHelpers.ts`
- `packages/trueforge-core/tests/agent-session/turnResume.test.ts`
- `packages/trueforge-core/tests/core/llm/toOpenAIChatMessage.test.ts`
- `packages/trueforge-core/tests/core/runtime/deferredLoading.test.ts`
- `packages/trueforge-core/tests/core/runtime/finishReasonError.test.ts`
- `packages/trueforge-core/tests/core/runtime/modelMessageReasoningContent.test.ts`
- `packages/trueforge-core/tests/core/runtime/unknownToolLogging.test.ts`
- `packages/trueforge-core/tests/orchestration/helpers/helpers.ts`
- `packages/trueforge-core/tests/orchestration/orchestration.test.ts`
- `packages/trueforge-core/tests/orchestration/orchestrationApproval.test.ts`
- `packages/trueforge-core/tests/orchestration/orchestrationMcpAuth.test.ts`
- `packages/trueforge-core/tests/orchestration/orchestrationUserMessageReset.test.ts`
- `packages/trueforge-core/tests/orchestration/orchestrationWithTools.test.ts`
- `packages/trueforge/src/db/postgres/session-store/queries/turns.ts`
- `packages/trueforge/src/db/postgres/types.ts`
- `packages/trueforge/src/db/sqlite/session-store/queries/turns.ts`
- `packages/trueforge/src/db/sqlite/types.ts`
- `packages/trueforge/tests/db/memoryIngestStoreContractSuite.ts`
- `packages/trueforge/tests/unit/apis/sessions.test.ts`
- `packages/trueforge/tests/unit/apis/turnSendOwnership.test.ts`
- `packages/trueforge/tests/unit/apis/turns.test.ts`

Diff from upstream base `7b47961`: **40 files changed, 287 insertions(+), 11 deletions(-)**.

## Tests and checks

New/updated regression coverage:

- `resets iteration_limit for each resumed phase by default` — passed.
- `enforces turn_iteration_limit across repeated approval pauses` — passed.
- `validates the optional turn-wide iteration limit` — passed.
- `writes paused state and turn iteration count atomically without terminal metrics` — passed in the shared store contract.

Validation results:

- `pnpm test` — passed across the full monorepo: **4,767 passed, 1 skipped, 0 failed** (core 849 passed/1 skipped; assistant UI runtime 326; TrueForge UI 2,526; server 1,048; frontend 18).
- `pnpm typecheck` — passed; `pnpm --filter @truefoundry/trueforge typecheck` — passed.
- `pnpm lint:ci --no-cache` — passed; `pnpm format:check` — passed.
- `pnpm test:store:local` — passed: **275 passed, 1 skipped** across the local store suite.
- `pnpm build` — passed with a 4 GiB Node heap.

The unit/typecheck scripts may create ignored local build or declaration outputs as part of their normal tasks. No generated SDK or OpenAPI source files were changed.

## Separate docs default mismatch

The old `iteration_limit` prose default said **100**, while the config table and `DEFAULT_AGENT_CONFIG_ITERATION_LIMIT` source constant said **512**. The docs now use **512**. This default correction is independent of the new opt-in field.
