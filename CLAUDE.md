# CLAUDE.md — Mini Workflow Engine (ADS Task 2)

Read this file fully before every session. Then read `PLAN.md` and work on the current step only.

## 1. What we are building

A small workflow engine that runs long-lived business processes (hours or days) and survives crashes.
Processes are defined as JSON files, not hard-coded. The loan request is the reference process.

Must do:
- Read process definitions from files (our own JSON format). Loan process expressed in it.
- HTTP API: start instances, list open human tasks, complete tasks.
- Timers (24h escalation, shortened by config), retries with backoff, parallel branches with a join.
- Full history of every instance: what happened, when, why.
- Crash at any point -> restart -> every instance continues exactly where it was. No step runs twice, none is skipped.
- New version of a definition while old-version instances still run.
- `docker compose up` brings up everything.

Hard rules from the brief:
- NO workflow/booking engines (Camunda, Temporal, Zeebe, Flowable, Conductor, and similar). PostgreSQL is fine. No Celery, no Redis queue: the `work_items` table is the queue.
- Small and correct beats large and wrong. No features beyond the brief. No UI.
- Everything must be defensible line by line in a live review.
- Honesty counts: limitations go in `FAILURES.md`, not hidden.

Deliverables: source + meaningful git history, `docker-compose.yml`, `definitions/loan_request.json` + one more process of our own,
automated tests (parallel join, timer, crash recovery), `README.md`, `FAILURES.md` (1-2 pages), `AI_USAGE.md`.

## 2. Working agreement (how Claude Code works in this repo)

1. Work on ONE step of `docs/PLAN.md` at a time. Do not start the next step until the current "Done when" checks pass.
2. After each step: run the tests, then wait for me to review and commit, provide me with commit title. Never commit yourself
3. Never rewrite git history. Commits are read by reviewers.
4. After each step, give a short explanation: what changed, which transaction boundaries exist, and what happens if the process crashes at each point. I must be able to explain every line live.
5. If a decision here seems wrong or the brief is silent, STOP and ask. Do not silently deviate. Record every new assumption in `README.md` under "Assumptions and decisions".
6. Add to `docs/FAILURES.md` as you go (it is not an end-of-project task), and add one line per AI-assisted area to `AI_USAGE.md`.
7. No speculative abstractions. If a feature is not in the plan, do not build it.
8. config.py must read from .env file
8. All work must be in a python .venv
## 3. Stack

- Python 3.12, FastAPI, Pydantic v2
- SQLAlchemy 2.0 (SYNC, not async) with psycopg 3, Alembic for migrations
- PostgreSQL 16
- pytest, httpx
- Docker Compose services: `db`, `api`, `worker` (same image as api, different command), `credit-stub`

## 4. Repository layout

```
app/
  main.py            FastAPI app; loads definitions on startup
  worker.py          second entrypoint: `python -m app.worker` (polling loop)
  config.py          env settings
  database.py        engine, session factory, transaction helper, now()
  models/            process_definition.py instance.py work_item.py human_task.py history.py
  schemas/           API request/response models + definition validation schema
  crud/              queries only: definitions.py instances.py work_items.py human_tasks.py history.py
  routers/           instances.py tasks.py definitions.py health.py
  services/          engine_service.py  definition_loader.py  conditions.py  durations.py
  handlers/          base.py registry.py start.py end.py human_task.py service_call.py
                     parallel_split.py join.py exclusive_gateway.py timer.py
definitions/         loan_request.json  expense_refund.json
credit_stub/         tiny flaky service (configurable failure rate + "fail first N calls" mode)
alembic/
tests/               unit/  integration/  crash/
docker-compose.yml  Dockerfile  docker-entrypoint.sh
.env.example  requirements.txt  requirements-dev.txt
README.md  FAILURES.md  AI_USAGE.md  PLAN.md  CLAUDE.md
```

### Layering
```
routers -> services -> crud -> models
              |
           handlers
```
- Routers: HTTP only. No queries, no business rules.
- Services: business logic. They OWN the transaction (open session, lock instance, call handlers and crud, commit). They know nothing about HTTP.
- Handlers: one file per node type, part of the service layer. No HTTP, no commits.
- CRUD: queries only. **CRUD NEVER COMMITS.**

## 5. Core design (Option B: status map + row lock)

An instance is one run of a process (one customer request = one row), for its whole life, even with parallel branches.

- `variables` (jsonb): the instance's shared data bag (amount, credit_score, ...). Business data.
- `node_states` (jsonb): progress map `{node_id: state}`. Written by the engine only.
  Node states: `pending` (or absent) / `ready` / `waiting` / `done` / `failed` / `cancelled`.
- `work_items`: the scheduler. Every timer, retry and external call is a row with `due_at`. Nothing waits in memory.
- `human_tasks`: what the API lists and completes.
- `history`: append-only audit log, written in the SAME transaction as the change it describes.

### Activation (push model)
When a node finishes, its handler returns which node(s) to activate next:
- normal node: its `next`
- `parallel_split`: all targets
- `exclusive_gateway`: the branch whose `when` matches, else `default` (untaken branches are never touched)
- `join`: when activated, becomes ready only if ALL `wait_for` nodes are `done`; otherwise stays `pending`

### Inline vs scheduled execution
- INSTANT nodes run inline, inside the same transaction that activated them: `start`, `end`, `parallel_split`, `join`, `exclusive_gateway`, and `human_task` (it just opens the task and inserts the escalation timer).
- Work items exist ONLY for: timers (escalation, `timer` node), `service_call` attempts (including retries).

## 6. Golden rules (never break these)

1. Every change to an instance happens in ONE transaction that first locks the instance row (`SELECT ... FOR UPDATE`). Both doors follow it: the API (`start_instance`, `complete_task`) and the worker (`run_work_item`).
2. `node_states` change + new work items + history rows are written together, in that same transaction.
3. No in-memory state or timers (`setTimeout`, `sleep`-based timers, schedulers). All waiting is a row with `due_at`.
4. Use the database clock (`now()`), never Python time, for `due_at`, leases and comparisons.
5. JSONB mutation: SQLAlchemy does not detect in-place changes. Always reassign a new dict (or use `MutableDict`). Never `inst.node_states["x"] = ...` in place.
6. Never hold a row lock during a slow HTTP call. `service_call` runs in 3 phases:
   - Tx 1: claim the work item (`state=claimed`, `claimed_until=now()+lease`), commit.
   - No transaction: call the external service with idempotency key `<instance_id>:<node_id>:<attempt>`.
   - Tx 2: lock instance, record result, schedule the next step, commit.
7. A late result for an instance whose `status != running` is discarded (and recorded in history). Guards on every timer: re-check the task/node is still open before acting.
8. Idempotent completion: completing a task that is not `open` returns 409 and changes nothing.
9. Conditions are evaluated by `services/conditions.py` (a tiny safe parser: comparisons, `and`, `or`, `not`, variable names, numbers, strings). NEVER use `eval`/`exec`.
10. Definition rows are immutable. Same (name, version) with different content -> refuse with a clear error.
11. Claim work with `FOR UPDATE SKIP LOCKED`. Claim query also picks `state='claimed' AND claimed_until < now()` (expired leases).
12. Delivery semantics are honest: external calls are AT-LEAST-ONCE with an idempotency key. State this in `FAILURES.md`. Do not claim exactly-once.

## 7. Database models (source of truth)

Primary keys / types as shown. Statuses are text with a CHECK constraint.

### process_definitions
| Column | Type | Why |
|---|---|---|
| name | text | Identifies the process (e.g. loan_request). |
| version | int | Lets v1 and v2 coexist, so old instances keep running on v1. |
| body | jsonb | The full definition, so the engine reads it with no code changes. |
| created_at | timestamptz | Audit trail of when each version was deployed. |

PK `(name, version)`. Rows are never updated. Same-version content check = compare `body` (jsonb equality).

### instances
| Column | Type | Why |
|---|---|---|
| id | uuid | Public handle used everywhere. |
| process_name | text | Which process this instance runs. |
| process_version | int | Pins the version at start. |
| status | text (running/approved/rejected/failed/cancelled) | Filter + guard against late results. |
| variables | jsonb | Business data conditions and nodes read and write. |
| node_states | jsonb | Progress map `{node_id: state}`. |
| outcome_reason | text | "approved or rejected, with the reason recorded". |
| created_at | timestamptz | When it started. |
| completed_at | timestamptz | When it finished. |

FK `(process_name, process_version)` -> process_definitions. Index on `status`.

### work_items
| Column | Type | Why |
|---|---|---|
| id | bigserial | Row identity. |
| instance_id | uuid (FK) | Which instance. |
| node_id | text | Which node to run or time out. |
| kind | text (run/timer) | How the worker handles it. A retry is a `run` with attempt > 1. |
| attempt | int | Retry counter (max 3) and backoff input. |
| due_at | timestamptz | When it becomes eligible; makes timers/backoff survive restarts. |
| state | text (pending/claimed/done/cancelled) | Lifecycle. |
| claimed_by | text | Which worker took it (debugging). |
| claimed_until | timestamptz | Lease; expired lease = reclaimable after a crash. |
| last_error | text | Why the last attempt failed. |
| created_at | timestamptz | Ordering and debugging. |

`UNIQUE (instance_id, node_id, kind, attempt)`. Partial index `(due_at) WHERE state='pending'`; index `(claimed_until) WHERE state='claimed'`.

### human_tasks
| Column | Type | Why |
|---|---|---|
| id | bigserial | Used in `POST /tasks/{id}/complete`. |
| instance_id | uuid (FK) | Which instance is waiting. |
| node_id | text | Which node completion advances. |
| role | text | Who may act (manager, senior_manager, reviewer, committee). |
| status | text (open/completed/escalated/cancelled) | `escalated` = replaced by a new task; `cancelled` = sibling rejected. |
| escalation_level | int | 0 = original, 1 = escalated; prevents escalating twice. |
| decision | text (approve/reject) | Drives the branch taken. |
| decided_by | text | Who acted (free-text `actor`; no auth). |
| comment | text | The reason given. |
| created_at | timestamptz | When it appeared. |
| completed_at | timestamptz | When it was resolved. |

Index `(status, role)`.

### history
| Column | Type | Why |
|---|---|---|
| id | bigserial | Strict ordering. |
| instance_id | uuid (FK) | Per-instance timeline. |
| at | timestamptz | When (db `now()`). |
| event_type | text | e.g. instance_started, node_done, task_opened, task_completed, task_escalated, timer_fired, service_failed, retry_scheduled, service_succeeded, join_ready, gateway_chose, instance_finished. |
| node_id | text | Which step. |
| details | jsonb | The "why": error, attempt, decision, condition result. |
| actor | text | `engine` or the user's `actor` string. |

Index `(instance_id, id)`. Never updated or deleted.

## 8. Process definition format

One JSON file per process in `definitions/`:
```json
{ "name": "loan_request", "version": 1, "start": "start", "nodes": { "<id>": { "type": "...", ... } } }
```

| Type | Config | Behaviour |
|---|---|---|
| start | next | Entry point. |
| end | outcome (approved/rejected) | Finishes the instance; records outcome + reason. |
| human_task | role, timeout?, on_timeout? {escalate_to}, on_reject, next | Opens a task; optional escalation timer; reject goes to `on_reject` (an `end` node). |
| service_call | url, method?, retry {max_attempts, backoff, initial}, on_failure, next | Calls external service via work items; retry with backoff. |
| parallel_split | next: [ids] | Activates all targets. |
| join | wait_for: [ids], next | Ready only when all `wait_for` are done. |
| exclusive_gateway | branches: [{when, next}], default | First matching branch; else default. |
| timer | duration, next | Waits a fixed time, then continues. |

- Durations: `"24h"`, `"30m"`, `"5s"` parsed by `services/durations.py`.
- `ESCALATION_SECONDS` env var overrides EVERY human_task timeout (for tests).
- Validation at load time: unknown node type; missing/unknown `next`/`wait_for`/`on_reject` targets; no `start`; no reachable `end`; unparsable duration/condition; join `wait_for` node that cannot reach it. A broken definition fails at load, never mid-instance.
- Not supported (document in README/FAILURES): loops/back-edges, sub-processes, message events, compensation, join after an exclusive gateway, migrating running instances to a new version.

## 9. Behavioural decisions (agreed defaults)

- Rejection: any `reject` ends the instance as `rejected`, `outcome_reason` = the actor's comment; all open tasks -> `cancelled`, all pending work items -> `cancelled`. A comment is REQUIRED on reject (422 otherwise).
- Escalation: timer starts when the task opens. On fire (after re-checking the task is still `open` and `escalation_level=0`): old task -> `escalated`, new task for `escalate_to` role with `escalation_level=1`, NO new timer. If the senior manager also does not respond, nothing further happens (documented limitation).
- Retries: exponential backoff `initial * 2^(attempt-1)` (2s, 4s), no jitter, configurable via env for tests. After the max attempts fail: instance ends `rejected`, reason "<node> failed after N attempts", open sibling tasks cancelled.
- Task completion body: `{decision, actor, comment?, variables?}`. Optional `variables` are shallow-merged into the instance under the lock. The engine also writes `variables["<node_id>_decision"]`.
- Starting: `{process, variables, version?}`; latest version if omitted. Version is pinned on the instance forever.
- Workers: design supports several (SKIP LOCKED); compose runs one. Lease 30s, poll 500ms, both configurable.
- Auth is out of scope: `actor` is a trusted free-text string; any caller can complete any task. Say so in README/FAILURES.
- Time in tests: use short real durations via config, not mocked clocks.

## 10. API contract

| Method + path | Purpose | Errors |
|---|---|---|
| POST /instances | Start an instance `{process, variables, version?}` | 404 unknown process, 422 bad input |
| GET /instances/{id} | Status, variables, node_states, outcome_reason | 404 |
| GET /instances/{id}/history | Full timeline ordered by history.id | 404 |
| GET /tasks?role=&status=open | List human tasks | |
| POST /tasks/{id}/complete | `{decision, actor, comment?, variables?}` | 404, 409 not open, 422 |
| POST /definitions | (optional) upload a definition | 409 same version different content, 422 invalid |
| GET /health | Liveness | |

Document in README (or serve FastAPI's `/openapi.json`).

## 11. Test strategy

- unit: durations, conditions, definition validation, handler logic.
- integration (run against real Postgres): happy path; reject path; parallel join incl. a race (two completions at once -> join fires once); timer escalation (fires once; does not fire if completed in time); retries (exactly 3 attempts, backoff, then rejection); gateway > and <= 1,000,000; versioning.
- crash: start instances, `kill -9`/`docker kill` the worker at different points (after claim, mid-service-call, while waiting on timer), restart, assert final history has no duplicated and no missing steps.
- credit-stub has a deterministic mode ("fail first N calls") so tests are repeatable.

## 12. Commands

```
docker compose up --build                  # everything: db, api, worker, credit-stub (migrations + definitions load on start)
docker compose kill worker && docker compose up -d worker   # crash simulation
FAIL_FIRST_N=2 docker compose up --build   # credit stub fails its first 2 calls (retries)
ESCALATION_SECONDS=5 docker compose up --build   # every human-task timeout becomes 5 s

# tests (local venv; they need Postgres on localhost:5433 and use their own database `workflow_test`)
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements-dev.txt
docker compose up -d db && pytest          # or: pytest tests/unit | tests/integration | tests/crash

# tests inside the Python 3.12 image
docker compose run --rm -e TEST_DATABASE_URL=postgresql+psycopg://workflow:workflow@db:5432/workflow_test api \
  sh -c "pip install -q -r requirements-dev.txt && pytest"
```

## 13. Definition of done (final checklist)

- [x] Clean clone -> `docker compose up` works with no manual steps
- [x] Loan process runs end to end from JSON (both amount branches, rejection at each human step)
- [x] Second process uses at least one feature differently
- [x] Tests exist and pass: parallel join, timer, crash recovery
- [x] Crash at any point -> restart -> instance continues correctly
- [x] Old-version instances still run while v2 is deployed
- [x] History complete: what, when, why
- [x] README: how to run, API, every assumption/decision
- [x] FAILURES.md (1-2 pages, honest) and AI_USAGE.md
- [ ] Commit history is meaningful and never rewritten