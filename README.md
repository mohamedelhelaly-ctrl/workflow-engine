# Mini Workflow Engine

(Stub. Filled in at Step 14.)

## Assumptions and decisions
- Compose publishes Postgres on host port 5433 (not 5432) to avoid clashing with a local Postgres. Inside compose the port is still 5432.
- FAILURES.md and AI_USAGE.md live in `docs/` (where they already existed), not the repo root.
