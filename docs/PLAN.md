# PLAN.md — Build plan (small steps)

Rules: one step at a time; run tests; one commit per step using the given message; do not start the next step until "Done when" passes. Re-read CLAUDE.md first. Budget is about 8 hours total.

Status key: [ ] todo, [x] done.

---

## Step 0 — Scaffold (about 30 min)
- [ ] Create the folder layout from CLAUDE.md section 4 (empty packages with `__init__.py`).
- [ ] `config.py` (env: DATABASE_URL, ESCALATION_SECONDS, POLL_INTERVAL_MS, LEASE_SECONDS, CREDIT_URL, RETRY_INITIAL_SECONDS), `database.py` (engine, session factory), `main.py` with `GET /health`.
- [ ] `Dockerfile`, `docker-entrypoint.sh`, `docker-compose.yml` (db with healthcheck, api; worker and credit-stub added later), `.env.example`, requirements files.
- [ ] Stub `README.md`, `FAILURES.md`, `AI_USAGE.md` (headings only).

Done when: `docker compose up --build` starts db + api and `GET /health` returns 200.
Commit: `chore: scaffold project, compose, health endpoint`

## Step 1 — Models and migration (about 30 min)
- [ ] SQLAlchemy models for the 5 tables exactly as in CLAUDE.md section 7 (CHECK constraints, FKs, unique constraint on work_items, indexes).
- [ ] First Alembic migration; entrypoint runs `alembic upgrade head`.
- [ ] Use `MutableDict`/reassignment for JSONB columns.

Done when: after `docker compose up`, all 5 tables, constraints and indexes exist (inspect with psql).
Commit: `feat(db): add models and initial migration`

## Step 2 — Pure helpers with unit tests (about 40 min)
- [ ] `services/durations.py`: parse "24h"/"30m"/"5s" -> seconds.
- [ ] `services/conditions.py`: safe evaluator (comparisons, and/or/not, variable lookup, numbers/strings). No eval.
- [ ] `schemas/definition.py`: Pydantic schema for the definition + graph validation (CLAUDE.md section 8 list).
- [ ] Unit tests for all three, including bad inputs.

Done when: `pytest tests/unit` passes; invalid definitions give clear errors.
Commit: `feat: durations, safe conditions, definition validation`

## Step 3 — Definition files and loader (about 30 min)
- [ ] Write `definitions/loan_request.json` (full loan process).
- [ ] `crud/definitions.py`, `services/definition_loader.py`: scan folder on startup; insert new; skip identical; error on same version + different body.
- [ ] Optional `POST /definitions` (same validation path).

Done when: starting the app loads the loan process into `process_definitions`; restarting does not duplicate; editing the file without bumping the version makes startup fail with a clear message.
Commit: `feat: load and validate process definitions`

## Step 4 — Engine core: start, end, activate (about 45 min)
- [ ] `database.py`: transaction helper; `crud/instances.py` with `get_for_update`; `crud/history.py` + helper `add_event`.
- [ ] `handlers/base.py`, `registry.py`, `start.py`, `end.py`.
- [ ] `engine_service.start_instance` and `activate()` (push model, inline instant nodes).
- [ ] `POST /instances`, `GET /instances/{id}`, `GET /instances/{id}/history`.
- [ ] Temporary tiny test definition: start -> end.

Done when: starting the tiny process returns an instance that is already finished with a correct history; test passes.
Commit: `feat(engine): start instances, activation, start/end handlers`

## Step 5 — Human tasks: approve and reject (about 50 min)
- [ ] `handlers/human_task.py`: open task, set node `waiting`, history. (Timer comes in Step 6.)
- [ ] `crud/human_tasks.py`, `GET /tasks`, `POST /tasks/{id}/complete` (lock, 409 if not open, 422 if reject without comment, merge variables).
- [ ] Reject path: instance -> `rejected`, cancel open tasks and pending work items, reason recorded.
- [ ] Update test definition: start -> human_task -> end.

Done when: tests for approve path, reject path and double-complete (409) pass.
Commit: `feat(engine): human tasks with approve/reject`

## Step 6 — Worker loop and timers (about 60 min)
- [ ] `crud/work_items.py`: insert, `claim_due` with `FOR UPDATE SKIP LOCKED` (also expired leases), cancel pending for instance/node.
- [ ] `worker.py`: poll loop (POLL_INTERVAL), `engine_service.run_work_item`. Add `worker` service to compose.
- [ ] Escalation: human_task inserts a `timer` work item (`ESCALATION_SECONDS` override); on fire, re-check task is open and level 0, then escalate. Completing a task cancels its timer.
- [ ] `handlers/timer.py` (timer node = delay then continue).
- [ ] Integration test: do not complete the task, wait, assert escalation to senior_manager once; also assert no escalation if completed in time.

Done when: timer tests pass with `ESCALATION_SECONDS=3`.
Commit: `feat(engine): worker loop, timers, escalation`

## Step 7 — Parallel split, join, gateway (about 50 min)
- [ ] `handlers/parallel_split.py`, `join.py`, `exclusive_gateway.py` (uses `conditions.py`; records `gateway_chose` with the condition result).
- [ ] Test: both branches complete in either order -> join fires exactly once.
- [ ] Race test: two completions in parallel threads -> join fires once, state consistent.
- [ ] Gateway test: amount 1,000,000 and below skip committee; above adds committee task.
- [ ] Rejection in one branch cancels the other branch.

Done when: join/gateway/rejection-in-parallel tests pass.
Commit: `feat(engine): parallel split, join, exclusive gateway`

## Step 8 — Service call, retries, credit stub (about 60 min)
- [ ] `credit_stub/`: tiny service, slow, configurable failure rate, deterministic "fail first N" mode. Add to compose.
- [ ] `handlers/service_call.py` using the 3-phase pattern (claim -> call without lock -> record). Idempotency key header.
- [ ] Retry with exponential backoff (work item attempt+1, `due_at` in the future); max 3; then the instance ends `rejected` with reason; sibling tasks cancelled.
- [ ] Late result for a non-running instance is discarded and recorded.
- [ ] Tests: fails twice then succeeds (3 attempts, backoff spacing); fails 3 times -> rejected.

Done when: retry tests pass; history shows each attempt with its error.
Commit: `feat(engine): service call with retry and backoff`

## Step 9 — Full loan process end to end (about 30 min)
- [ ] Run `loan_request.json` fully: manager -> split -> credit + documents -> join -> gateway -> committee/end.
- [ ] Tests: amount <= 1M; amount > 1M; rejection at manager, document and committee steps.

Done when: all loan scenarios pass with correct final history and outcome_reason.
Commit: `test: end-to-end loan process scenarios`

## Step 10 — Versioning (about 30 min)
- [ ] `version` optional on start; default latest; pinned on the instance.
- [ ] Engine always loads the instance's pinned version.
- [ ] Create `loan_request` v2 (e.g. a changed threshold or an extra step). Test: start instance on v1, deploy v2, start another; both finish on their own version.

Done when: versioning test passes.
Commit: `feat: definition versioning with pinned instances`

## Step 11 — Crash recovery (about 60 min)
- [ ] Verify lease reclaim works: expired `claimed` work items are re-claimed.
- [ ] `tests/crash/`: script/test that starts several instances, kills the worker (`docker compose kill worker` or `kill -9`) at: (a) right after claiming a service call, (b) while waiting on a timer, (c) between steps; then restarts and asserts every instance finishes with no duplicated and no missing steps in history.
- [ ] Also kill the API container mid-request and the DB container briefly if time allows.

Done when: crash tests pass repeatedly (run them 5 times).
Commit: `test: crash recovery scenarios`

## Step 12 — Second process (about 30 min)
- [ ] `definitions/expense_refund.json` using a feature differently (e.g. `timer` as a cooling-off delay, a service_call with a different retry policy, no parallelism).
- [ ] Test that it runs end to end.

Done when: second process test passes.
Commit: `feat: add second process definition (expense_refund)`

## Step 13 — Hardening (about 40 min)
- [ ] Review each place a crash could land; confirm transaction boundaries.
- [ ] Double-complete, completing a task of a finished instance, unknown ids, invalid bodies return correct status codes.
- [ ] Startup behaviour when the DB is not ready yet (healthcheck + retry).
- [ ] Re-read CLAUDE.md golden rules and verify each one in code.

Done when: all tests pass; checklist of golden rules reviewed.
Commit: `fix: hardening and error handling`

## Step 14 — Docs and final verification (about 45 min)
- [ ] `README.md`: how to run, env vars, API with examples, node types, definition format, "Assumptions and decisions" (every default from CLAUDE.md section 9).
- [ ] `FAILURES.md` (1-2 pages): at-least-once external calls; single DB as a single point of failure; polling latency for timers; no auth; no loops/sub-processes; no migration of running instances; escalation stops after one level; what you would do with more time.
- [ ] `AI_USAGE.md`: which AI tools were used for what.
- [ ] From a fresh clone: `docker compose up --build` and run the tests.
- [ ] Tick the Definition of done in CLAUDE.md section 13.

Done when: a clean clone works with one command and the checklist is complete.
Commit: `docs: README, FAILURES, AI_USAGE`

---

## Live-review preparation (after Step 14)
- [ ] Draw the transaction boundaries for each door (API and worker) and be able to answer "what if we crash right here?" for each.
- [ ] Be ready to explain: why one row lock per instance, why the join fires once, why timers are rows, why at-least-once, how versions are pinned.
- [ ] Rehearse a small live change: for example, a new node type (one handler plus a registry entry), a second escalation level, or a different retry policy.
- [ ] Have the stack running locally before the call.