# TrueForge upstream PR prep

No PR was opened or posted. The local branch is `refs/trueforge` → `fix/iteration-limit-per-turn`.

## Candidate title

`fix(core): enforce iteration_limit across approval pauses`

## Issue text

`iteration_limit` is described as a per-turn safety cap, but the iteration counter is cleared when a turn pauses for tool approval. A model that repeatedly calls an approval-gated tool can therefore continue across pauses without reaching the configured limit. In our Ollama Qwen Coder Tools 7B spike, the agent reached 157 approval pauses in one turn with `iteration_limit: 10`.

## Reproduction and regression test

The test drives a model that repeatedly calls an approval-gated `write_note` tool, approves each call, and sets `iteration_limit` to 2. It expects two approvals followed by the iteration-limit error. Current behavior reaches a third pause before the test's cleanup cancellation.

- Test: `TurnHandle.send() full-approval resume (agent-session e2e) › enforces iteration_limit across repeated approval pauses`
- Upstream test files changed: `packages/trueforge-core/tests/agent-session/turnResume.test.ts`, `packages/trueforge-core/tests/orchestration/helpers/helpers.ts`
- Command: `pnpm --filter @truefoundry/trueforge-core test --runInBand tests/agent-session/turnResume.test.ts -t "enforces iteration_limit across repeated approval pauses"`
- Output: **1 test failed** as intended; `Expected: 2`, `Received: 3` for approval pauses. The focused Jest run completed in 4.21 seconds. The full unit suite was not run because the source comment below makes the per-phase reset an explicit design reading; this work stopped after adding and running the failing regression test.

## Finding and competing readings

The implementation resets the counter on every pause:

```ts
if (event.transition.status === 'paused') {
  orchestrator.resetRunningPhaseMetrics();
}
```

`AgentThread.resetRunningPhaseMetrics()` says, “Drop this running phase's totals. The next one starts from zero.” It resets `this.iterations = 0` along with the phase metrics.

The API table in `docs/create-agent/overview.mdx` promises: “Max agent-loop iterations per turn (1–1024). A safety stop for runaway loops.”

The two readings are therefore:

1. **Per-turn contract:** the docs are correct; approval pauses must not reset the iteration limit, and the counter should span all resumed segments.
2. **Per-phase behavior:** the reset is intentional; `iteration_limit` applies separately to each running segment, and the docs overstate it as a per-turn cap.

This change does not choose between them. The upstream runtime fix and full unit suite remain outstanding until the lead resolves that contract ambiguity.

## Separate documentation default mismatch

`docs/create-agent/overview.mdx` also gives two defaults for `iteration_limit`:

- At line 136: “default 100.”
- In the config table at line 419: “Default: 512.”

`packages/trueforge-core/src/agent-session/schemas/agentSpec.ts` sets `DEFAULT_AGENT_CONFIG_ITERATION_LIMIT = 512`. Align the prose default of 100 with the current 512 default as a separate small documentation item.

## PR description draft

The proposed regression test reproduces an iteration-limit overrun when an agent repeatedly calls an approval-gated tool. With a limit of 2, the current implementation reaches a third approval pause because the iteration counter is reset when each pause is persisted. A TrueForge/Ollama 7B spike reached 157 approval pauses with a limit of 10.

The docs describe the cap as applying per turn, while the pause path resets running-phase metrics and iterations. Runtime changes are on hold pending a decision about whether the intended contract is per turn or per running phase. The focused regression test currently fails against the existing behavior. No runtime fix or full unit-suite result is included yet.

Files currently changed on the local upstream branch are the regression test and its tool-call fixture. No PR was opened or posted; the branch remains local.
