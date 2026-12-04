# ITC Guard

A TrueForge agent that reconciles one GSTIN's GSTR-2B (B2B) against its purchase register for one
month, reports input tax credit that is claimable, at risk, or needs review — every figure traced to
`file:row` — and, only after human approval, emails vendors (mock outbox) and posts hold/reversal
entries (mock ledger).

Work in progress for the TrueFoundry Forge-a-thon finale. The full specification is in
[AGENTS.md](AGENTS.md); platform API notes are in [docs/PLATFORM_NOTES.md](docs/PLATFORM_NOTES.md).

All data in this repository is synthetic.
