# TrueForge upstream contribution — status (Phase 7 follow-up, 2026-12-10)

Posted on `truefoundry/trueforge` from the fork `Sivaguru-2008/trueforge`.

| Item | Status | Link |
|------|--------|------|
| Issue | Open, no labels yet | https://github.com/truefoundry/trueforge/issues/1642 |
| Issue comment (links) | Posted | https://github.com/truefoundry/trueforge/issues/1642#issuecomment-7580340120 |
| PR 1 — docs | **Merged** (`cdcf5b2`) | https://github.com/truefoundry/trueforge/pull/1643 |
| Issue comment (ask PR 2) | Posted (after #1643 merged) | https://github.com/truefoundry/trueforge/issues/1642#issuecomment-7591685051 |
| PR 2 — feature | **Not opened** (held for maintainer approval) | Fork branch: https://github.com/truefoundry/trueforge/compare/main...Sivaguru-2008:trueforge:fix/iteration-limit-per-turn |

## Contribution #2 (2026-12-12)

Posted on `truefoundry/trueforge` from the fork `Sivaguru-2008/trueforge` (branched from upstream `main` `55d0481`).

| Item | Status | Link |
|------|--------|------|
| Docs PR — MCP server API registration & MCP sign-in pause note | **Open** (branch `Sivaguru-2008:docs/mcp-servers-api-registration`, commit `c2d7615`) | https://github.com/truefoundry/trueforge/pull/1690 |
| Issue — `reasoning_content` replayed to OpenAI-compatible providers | **Open** | https://github.com/truefoundry/trueforge/issues/1691 |

### Duplicate check (#2)

- Searched upstream issues and PRs (open + closed) for `reasoning_content`, `reasoning`, `groq`, `openai-compatible`, `VercelAILLM`, `is unsupported`, `mcp-servers.mdx`, `create_or_update`, `mcp server api`, `register mcp`, `Register a server`, and `iteration_limit`.
- Related items found (not duplicates): `#1347` / PR `#1424` (the inverse: `truefoundry` gateway missing `reasoning_signature` / `thinking_blocks` on Bedrock), `#1385` (Gemini 3 `thought_signature` dropped on `custom` providers), `#1643` / `#1029` (`iteration_limit` docs). No issue or PR covered `reasoning_content` rejection on OpenAI-compatible providers or API MCP-server registration in `docs/mcp-servers.mdx`.

### Local checks (#2)

- `pnpm format:check`: passed (`All matched files use Prettier code style!`; `.prettierignore` excludes `*.mdx`, diff reviewed by hand).
- `pnpm --filter @truefoundry/trueforge-sdk exec tsc --noEmit --target es2022 --module esnext --moduleResolution bundler -p tsconfig.esm.json`: passed.
- Python SDK live verification against local TrueForge (`0.189.0`) + ephemeral MCP server: `client.settings.mcp_servers.create_or_update(...)` succeeded twice idempotently (`not_required`) and `client.mcp_servers.list_tools(name=...)` returned `['get_order']` (deleted afterward).
- Issue repro: verified end-to-end against Groq (`custom` provider, `openai/gpt-oss-120b`, `reasoning_effort: "low"`) on `0.189.0` (`[Model Error] Request failed (400): 'messages.2' : for 'role:assistant' the following must be satisfied[('messages.2' : property 'reasoning_content' is unsupported)]`) and on `origin/main` (`55d0481`) via `toAssistantModelMessage` + `convertToOpenAICompatibleChatMessages` (`reasoning_content` emitted on outbound assistant message).

**Why PR 2 is held.** Upstream `CONTRIBUTING.md` says: "Please only submit pull requests for an issue when you have received approval from a maintainer." Docs clarifications are "always welcome", and non-trivial changes should start with an issue. The lead decided: post the issue and the docs PR first, and once #1643 merged, ask on #1642 whether maintainers want PR 2 opened before creating it.

## Duplicate check

Upstream issues and PRs (open and closed) were searched for `iteration_limit`, `iteration limit`, `resetRunningPhaseMetrics`, `turn_iteration_limit`, `approval pause iterations` and `iterations reset resume`. Nobody had reported or fixed the reset on pause. Two related items are cited instead:

- #1029 (open PR by another contributor): also changes the accordion's "default 100" to "default 512" and adds a wrap-up nudge. It doesn't cover the per-phase reset. PR 1 notes the overlap.
- #375 (open issue): shared execution budgets across root and sub-agents. It's broader, and the issue links to it.

## Upstream rules followed

- No DCO, CLA or sign-off requirement (checked `CONTRIBUTING.md`, `AGENTS.md`, `CLAUDE.md`, the PR template and `.github`).
- PR template sections were used. The docs PR says exactly which checks ran.
- PR 2 has a `.changeset` entry (`@truefoundry/trueforge-core`: patch). The SDK and OpenAPI files were not regenerated (fork PRs change source only).
- Issue labels: the bug template's `bug` / `needs-maintainer-attention` labels can't be applied by a non-maintainer through `gh`, so the issue was created without labels.
- Branches were pushed only to the fork, with `--force-with-lease`. Nothing was pushed to upstream.

## CI status (read at 2026-12-10 08:44 UTC)

PR 1 (#1643, head `c98d2fc`):

| Check | Result |
|-------|--------|
| GitHub Actions `CI` (run 48507309629) | `action_required`: fork PR workflows need a maintainer to approve the run. It hasn't started, and nothing on our side can start it. |
| Veria AI - PR Review | success |
| Mintlify Preview (fork) | neutral |
| Qodex review | neutral |
| Cursor Bugbot | in progress |

PR 2: no PR, so no CI.

---

## PR 1 — Docs: `iteration_limit` default and per-phase semantics (merged as #1643)

- **Branch:** `Sivaguru-2008:docs/iteration-limit-semantics`, commit `c98d2fc` (merged into upstream `main` as `cdcf5b2` at `2026-12-10T12:00:02Z`).
- **Title:** `docs: clarify per-phase iteration_limit semantics and default 512`
- **Diff:** `docs/create-agent/overview.mdx | 4 ++--` (accordion: default 512, counted per resumed phase; `config` table row: "per resumed phase").
- **Body:** as posted on #1643: summary, overlap note for #1029, `Refs #1642`, changes, testing, checklist.
- **Local check:** `pnpm format:check` passed. `.prettierignore` excludes `*.mdx`, so the diff was also reviewed by hand.

---

## PR 2 — Feature: opt-in `turn_iteration_limit` (ready on the fork, not opened)

- **Branch:** `Sivaguru-2008:fix/iteration-limit-per-turn`, head `ccad60a`, rebased onto upstream `0b0a4d3` (includes merged `#1643` `cdcf5b2`). Commits:
  - `9e9fbc6` feat(core): add opt-in turn-wide iteration limit (rebased onto `0b0a4d3`; resolved `docs/create-agent/overview.mdx` keeping the merged `#1643` per-phase wording and adding only the `turn_iteration_limit` lines)
  - `ccad60a` fix(core): label turn-limit stops and track turn_iterations only when set
- **Title:** `feat(core): add opt-in turn-wide iteration limit`
- **Diff (`origin/main..HEAD`):** `16 files changed, 336 insertions(+), 5 deletions(-)` (`docs/create-agent/overview.mdx` keeps `#1643`'s per-phase text and adds 3 lines for `turn_iteration_limit`).

### Polish since Phase 4E (`ccad60a`, originally `13c21a6`)

1. A turn-limit stop is recorded as its own harness-limit label: `'turn_iteration_limit'` was added to `HarnessLimit` (`packages/trueforge-core/src/core/observability/operationMetrics.ts`), and `AgentThread` records it instead of `'iteration_limit'`.
2. The counter and `metrics.turn_iterations` are incremented **only when `turn_iteration_limit` is set** (`AgentThread.ts`, an `if (this.turnIterationCounter !== null)` block). Turns without the limit persist exactly what they did before. The default-behaviour test now asserts `turn_iterations` is undefined when the limit is unset.
3. The docs line for `turn_iteration_limit` now says sub-agent iterations count toward the same cap, and that it's set through the API only. The table row says "including resumed phases and sub-agents". This was verified in code: dynamic sub-agents resolve from the same spec and get the same `TurnIterationCounter` in `SessionHandle`.

### Local checks on `ccad60a` (Windows, Node 24.13.0, pnpm 11.16.0 via corepack)

- `pnpm format:check`: passed
- `pnpm typecheck`: passed (all 5 packages)
- `pnpm lint:ci --no-cache`: passed
- `pnpm test:trueforge-core`: passed (73 suites; 951 passed, 4 skipped)
- `pnpm test:store:sqlite`: passed (15 suites; 275 passed, 1 skipped)
- `pnpm test:store:local` (Postgres): not run, because the Docker engine wasn't running. This suite runs in upstream CI.

Local environment fixes (in `refs/trueforge` only, nothing committed): the husky pre-commit hook needs `pnpm` on PATH, so a corepack shim was used and the hook ran normally (lint-staged + Prettier). `pnpm install` initially failed with `EACCES` on 11 dangling WSL symlinks to Linux-only platform binaries (`@esbuild/linux-x64` and similar) in `node_modules/.pnpm`. Those links were deleted and dependencies were reinstalled.

### PR 2 body (ready to post with `gh pr create --repo truefoundry/trueforge --base main --head Sivaguru-2008:fix/iteration-limit-per-turn`)

Title: `feat(core): add opt-in turn-wide iteration limit`

````markdown
## Summary

`iteration_limit` resets whenever a turn pauses for a tool approval or a user question (`TurnHandle` calls `orchestrator.resetRunningPhaseMetrics()` on pause, and `AgentThread.resetRunningPhaseMetrics()` sets `this.iterations = 0`). It therefore bounds each resumed phase, not the turn. A model that keeps requesting an approval-gated tool can run for as long as approvals keep coming.

There are two reasonable readings: turn-wide (what the docs say) or per-phase (what the code does, where each approval is a human control point). Changing the default would end some existing approved long-running turns early, so this PR keeps per-phase `iteration_limit` as the default and adds an **opt-in** `config.turn_iteration_limit` (1–1024, unset by default) that counts across pauses, turn rebuilds and sub-agents.

Refs #1642

## Changes

- `RuntimeConfigSchema` gains `turn_iteration_limit: z.number().int().positive().max(1024).optional()`; `TurnResourceResolver` passes it to `AgentDefinition.turnIterationLimit`.
- New `TurnIterationCounter`, created in `SessionHandle` only when `turn_iteration_limit` is set and shared by the main thread and dynamic sub-agents for the turn. It starts at 0 for a new turn and at the persisted `turn_iterations` when a turn resumes or is rebuilt.
- `AgentThread` increments the counter (and `metrics.turn_iterations`) after each LLM call **only when the limit is set**, so turns without it persist exactly what they did before. Before each LLM call, a thread whose shared counter has reached the limit stops with `You have reached turn iteration limit of N, please request again`; on the main thread this ends the turn with an error.
- A turn-limit stop is recorded as its own harness-limit label, `turn_iteration_limit` (added to `HarnessLimit`), separate from `iteration_limit`.
- `turn_iterations` rides in the existing `AgentThreadMetrics` (summed by `addAgentThreadMetrics`), so the existing turn-metrics fold in the Postgres, SQLite and in-memory stores carries it across pause, resume and terminal transitions. There are no new store columns or queries, and `TurnMetrics`/`TurnState` are unchanged.
- Docs: `turn_iteration_limit` in the **Iteration limit** accordion (sub-agent iterations count toward the same cap; API only) and in the `config` table.
- Changeset: `@truefoundry/trueforge-core` patch.

Rebased onto `main` after docs PR #1643 merged, preserving #1643's per-phase `iteration_limit` wording and adding only `turn_iteration_limit`.

The SDK and OpenAPI files were not regenerated (fork PRs change source only, per CONTRIBUTING); the new optional `RuntimeConfig` field will appear after maintainers regenerate. No UI field was added; the setting is API-only.

## How was this tested?

New and updated tests:

- `agentSpecDefaults.test.ts`: `validates the optional turn-wide iteration limit`. Unset by default; 0, 1025, 1.5 and `'2'` are rejected.
- `turnResume.test.ts`:
  - `resets iteration_limit for each resumed phase by default`: documents current behaviour (3 pauses, 4 LLM calls, `done`) and checks that `turn_iterations` is not recorded when the limit is unset.
  - `enforces turn_iteration_limit across repeated approval pauses`: with a limit of 2, the turn errors after 2 LLM calls and 2 pauses.
  - `persists turn_iterations across rebuildTurn and starts a new turn at zero`
- `storeContractSuite.ts`: `turn_iterations` folds across pauses in the store snapshot.

Local results (Windows, Node 24, on `ccad60a` rebased onto `0b0a4d3`):

- `pnpm format:check`: passed
- `pnpm typecheck`: passed (all 5 packages)
- `pnpm lint:ci --no-cache`: passed
- `pnpm test:trueforge-core`: passed (73 suites; 951 passed, 4 skipped)
- `pnpm test:store:sqlite`: passed (15 suites; 275 passed, 1 skipped)

`pnpm test:store:local` (Postgres) was not run locally because Docker was not available; the Postgres store suite runs in CI.

## Checklist

- [x] I have read the [contributing guidelines](https://github.com/truefoundry/trueforge/blob/main/CONTRIBUTING.md)
- [ ] `pnpm build`, `pnpm test`, `pnpm typecheck`, `pnpm lint:ci`, and `pnpm format:check` pass locally (see above for exactly which ran)
- [x] Tests added/updated where it makes sense
- [x] No hand-edits to generated code (`packages/trueforge-sdk`, `python/trueforge_sdk`, `.github/fern/openapi/openapi.json`, `docs/openapi.json`) — fork PRs omit SDK regen; maintainers regenerate after merge
- [x] Docs / `.env.example` updated if configuration or behavior changed
````
