# Mini Workflow Engine

A small workflow engine for long-running business processes (hours or days) that survives crashes.
Processes are JSON files, not code. The loan request is the reference process; `expense_refund` is a second one.
Python 3.12, FastAPI, SQLAlchemy 2 (sync) + Alembic, PostgreSQL 16. No workflow engine, no queue: the `work_items` table is the queue.

- Limitations and failure modes (read these): [docs/FAILURES.md](docs/FAILURES.md)
- How AI was used: [docs/AI_USAGE.md](docs/AI_USAGE.md)

## Run it

```
docker compose up --build
```

This starts `db` (Postgres), `api` (http://localhost:8000, interactive docs at `/docs`), `worker` (same image, runs timers and service calls) and `credit-stub` (a flaky demo credit service on port 8001). Migrations and definition loading happen on startup. No manual steps. Postgres is published on host port **5433** (not 5432, to avoid clashing with a local Postgres).

Handy variants (all read from your shell):

```
ESCALATION_SECONDS=5 docker compose up --build        # every human-task timeout becomes 5 s instead of 24 h
FAIL_FIRST_N=2 docker compose up --build              # credit stub: the first 2 calls fail (watch the retries)
DELAY_SECONDS=5 RETRY_INITIAL_SECONDS=1 docker compose up --build   # slow service, 1 s retry backoff
docker compose kill worker && docker compose up -d worker           # crash the worker, bring it back
```

### A loan, end to end

```
# 1. Start a loan (latest version of the process; the version is pinned on the instance)
curl -s -X POST localhost:8000/instances -H 'content-type: application/json' \
  -d '{"process":"loan_request","variables":{"amount":2000000}}'
# -> {"id":"<instance-id>","status":"running","node_states":{"start":"done","manager_approval":"waiting"},...}

# 2. The manager's open task
curl -s 'localhost:8000/tasks?role=manager'

# 3. Complete it (decision approve|reject; a reject REQUIRES a comment)
curl -s -X POST localhost:8000/tasks/<task-id>/complete -H 'content-type: application/json' \
  -d '{"decision":"approve","actor":"alice","comment":"looks fine","variables":{"employer":"ACME"}}'

# 4. The engine now runs the credit check by itself (worker -> credit-stub) while the document review waits
curl -s 'localhost:8000/tasks?role=reviewer'        # complete it like step 3 (role reviewer)
# 5. amount > the version's limit -> a committee task appears (v2: 500,000; v1: 1,000,000)
curl -s 'localhost:8000/tasks?role=committee'       # complete it like step 3

# 6. Status and the full timeline: what happened, when, why
curl -s localhost:8000/instances/<instance-id>
curl -s localhost:8000/instances/<instance-id>/history
```

## API

| Method + path | Purpose | Errors |
|---|---|---|
| `POST /instances` | Start `{process, variables?, version?}`. Latest version if `version` is omitted. Returns 201 with the instance. | 404 unknown process/version, 422 bad input (including a gateway condition that cannot be evaluated) |
| `GET /instances/{id}` | Status, variables, node_states, outcome_reason, pinned version | 404 |
| `GET /instances/{id}/history` | The whole timeline, ordered by `id`: `event_type`, `node_id`, `details` (the "why"), `actor`, `at` | 404 |
| `GET /tasks?role=&status=open` | List human tasks (`status` is `open`, `completed`, `escalated` or `cancelled`) | 422 bad status |
| `POST /tasks/{id}/complete` | `{decision: approve\|reject, actor, comment?, variables?}` | 404 unknown task, 409 task not open (nothing changes), 422 bad body / reject without comment |
| `POST /definitions` | Upload a definition (same validation as at startup). 201 new, 200 identical re-upload | 409 same name+version with different content, 422 invalid |
| `GET /health` | Liveness (does not touch the database) | |

Every 4xx/5xx has a JSON `detail`. A database outage is 503 (retry); invalid input is always 4xx, never 500. `GET /openapi.json` has the machine-readable contract.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | local Postgres on 5433 | Compose sets it to the `db` service |
| `ESCALATION_SECONDS` | unset | If set, overrides EVERY human-task `timeout` (seconds). For tests/demos |
| `RETRY_INITIAL_SECONDS` | unset | If set, overrides every service_call `retry.initial` (seconds) |
| `POLL_INTERVAL_MS` | 500 | Worker polling interval |
| `LEASE_SECONDS` | 30 | How long a claimed work item belongs to a worker before another may take it |
| `SERVICE_TIMEOUT_SECONDS` | 10 | HTTP timeout of a service call (keep below the lease) |
| `DEFINITIONS_DIR` | `definitions` | Folder of definition files loaded at API startup |
| `DB_WAIT_SECONDS` | 60 | How long a container waits for Postgres at startup |
| `FAIL_FIRST_N`, `FAIL_RATE`, `DELAY_SECONDS` | 0, 0, 1 (compose) | Credit stub: first N calls fail / random failure probability / per-call delay |
| `TEST_DATABASE_URL` | local `workflow_test` | Database the tests use (never the dev database) |

## Process definitions

One JSON file per process (name + version) in `definitions/`:

```json
{ "name": "loan_request", "version": 1, "start": "start", "nodes": { "<id>": { "type": "...", "...": "..." } } }
```

| Type | Config | Behaviour |
|---|---|---|
| `start` | `next` | Entry point |
| `end` | `outcome` (`approved`/`rejected`) | Finishes the instance and records the outcome and reason |
| `human_task` | `role`, `timeout?`, `on_timeout? {escalate_to}`, `on_reject` (an `end` node), `next` | Opens a task for the role. After `timeout` with no answer it is escalated once to `escalate_to`. Reject goes to `on_reject` |
| `service_call` | `url`, `method?` (POST), `retry {max_attempts, backoff: exponential, initial}`, `on_failure` (an `end` node), `next` | HTTP call by the worker, retried with backoff. A JSON-object answer is merged into the variables |
| `parallel_split` | `next: [ids]` (at least 2) | Starts all branches |
| `join` | `wait_for: [ids]`, `next` | Continues once, when ALL `wait_for` nodes are done |
| `exclusive_gateway` | `branches: [{when, next}]`, `default` | First branch whose condition is true, else `default` |
| `timer` | `duration`, `next` | Waits, then continues |

Durations: `"24h"`, `"30m"`, `"5s"` (positive whole numbers; no days, decimals or zero). Conditions: comparisons (`== != < <= > >=`), `and`, `or`, `not`, parentheses, numbers, quoted strings, `true`/`false` and variable names, parsed by a small safe parser (never `eval`). Example: `amount > 1000000 and not blacklisted`.

**Validated at load, never mid-instance:** unknown node type or extra field, missing/unknown `next`/`wait_for`/`on_reject`/`on_failure` targets, `on_reject`/`on_failure` not an `end` node, no `start`, no reachable `end`, bad duration or condition, `timeout` without `on_timeout` (or the reverse), a join `wait_for` node that cannot reach it, and any loop. Not supported: loops, sub-processes, message events, compensation, a join after an exclusive gateway, moving running instances to a new version.

**Shipped processes**
- `loan_request` v1 and v2: manager approval (24 h, escalates to `senior_manager`) -> parallel [credit check (service call, 3 attempts, 2 s backoff) + document review] -> join -> gateway: `amount` above the limit -> committee, else approved. v1 limit 1,000,000; v2 limit 500,000. Any rejection ends it as `rejected` with the actor's comment; credit failure after 3 attempts ends it as `rejected` too.
- `expense_refund` v1: gateway first (`amount <= 50 and receipt_attached` skips the manager) -> [line manager review, 48 h, escalates to `finance_director`] -> risk check (service call, **5** attempts, 1 s backoff) -> **cooling-off timer** (10 min) -> approved. No parallelism: it uses the same node types differently from the loan.

**Versions.** `POST /instances` without `version` starts the latest and PINS it on the instance forever; every later step (task completion, timers, service calls) loads that exact version. Deploying v2 (add a file and restart, or `POST /definitions`) never affects running instances. Old versions can still be started with `"version": 1`. Stored definitions are immutable: same name+version with different content is refused (409 / startup failure).

## How it works

An **instance** is one run of a process, for its whole life, even with parallel branches. Four tables carry it: `instances` (`variables` = business data, `node_states` = progress map written by the engine only), `human_tasks` (what the API lists/completes), `work_items` (the scheduler: every timer, retry and external call is a row with a `due_at`, nothing waits in memory) and `history` (append-only audit log, written in the SAME transaction as the change it describes).

**Push model.** When a node finishes its handler says which nodes to activate next. Instant nodes (`start`, `end`, `parallel_split`, `join`, `exclusive_gateway`, and `human_task`, which only opens a task) run inline in the transaction that activated them. Work items exist only for timers (escalation, `timer` node) and service-call attempts.

**Transactions: one door at a time per instance.** Every change takes the instance row lock first (`SELECT ... FOR UPDATE`), then changes node states, work items and history together.

| # | Transaction | Locks | Dies before COMMIT | Dies after COMMIT |
|---|---|---|---|---|
| 1 | `start_instance` (API): insert + history + run inline nodes to the first wait | its own new row | nothing exists; a retry creates a NEW instance (see FAILURES) | instance exists, up to its first wait point |
| 2 | `complete_task` (API): task, variables, history, next nodes, cancel its timer | instance | task still `open`, retry works | task `completed`; a retry gets 409 |
| 3 | `claim_next` (worker): `pending -> claimed` + lease | the work item row only (`SKIP LOCKED`) | item still `pending` | item `claimed`; if the worker dies the lease expires and any worker claims it again |
| 4 | `_finish_work_item` (worker): act, record the result, item `done` | instance | item stays `claimed`, lease expires, runs again from scratch | item `done`; a repeat sees that under the lock and does nothing |

A service call makes its HTTP request between 3 and 4 with **no transaction and no lock open**. A crash in that window repeats the call with the same idempotency key (`<instance_id>:<node_id>:<attempt>`): delivery is **at-least-once**, never claimed to be exactly-once. Reads take no lock. Transactions 2 and 4 lock the instance first and touch work items after; 3 never takes an instance lock, so they cannot deadlock.

**Timers and escalation.** A task with a `timeout` inserts one `timer` work item when it opens. When it fires the worker re-checks (under the lock) that the task is still open at level 0, then marks it `escalated` and opens a level-1 task for `escalate_to`, with no new timer. Completing or rejecting a task cancels its timer; a timer already claimed is ignored by the same re-check.

**Retries.** A failed attempt `n` (< `max_attempts`) inserts attempt `n+1` with `due_at = now() + initial * 2^(n-1)` (2 s, 4 s). After the last failure the node is `failed` and the instance goes to `on_failure` as `rejected` with reason `<node> failed after N attempts`; open tasks and pending work items are cancelled. A result that arrives for an instance that is no longer running is discarded and recorded (`work_item_discarded`).

**Parallel branches and the join.** `parallel_split` activates all targets. The join runs each time one incoming branch finishes: if some `wait_for` node is not `done` it records `join_waiting` and stops; the activation that finds them all done records `join_ready` and continues. Because each activation holds the instance lock, two branches finishing at the same moment are processed one after the other, so the join fires exactly once (tested with simultaneous threads). A rejection in one branch ends the instance and cancels the other branch.

**Error handling.** Wrong types and malformed JSON are 422 with the location, message and type of each error (the rejected value is not echoed). Values the types allow but Postgres cannot store (a NUL character, NaN/Infinity, an id or version beyond the column's range) are refused by the database, rolled back, and answered as 422 `a value was rejected by the database`; they never become a 500. A task id that does not exist, including `0` or a negative one, is 404. A database outage is 503 and the api/worker survive it. A gateway condition that cannot be evaluated (e.g. a missing variable) rolls back the action that triggered it (422): the task stays open and the same call can be retried with the missing `variables`. On start a container waits up to `DB_WAIT_SECONDS` for Postgres; api and worker restart up to 5 times after a real crash (`restart: on-failure:5`).

### Golden rules and where each is enforced

| Rule | Enforced by |
|---|---|
| 1 Lock the instance row first | the only two callers of `get_for_update` are `complete_task` and `_finish_work_item` (`test_golden_rules.py`); simultaneous-completion and join race tests |
| 2 State + work items + history in one transaction | one `database.transaction()` per door; rollback tests |
| 3 No in-memory timers | all waiting is a `work_items` row; `test_golden_rules.py` bans `sleep`/`Timer` in `app/`; crash test B |
| 4 Database clock only | `database.now()` / `func.now()`; `test_golden_rules.py` bans `datetime.now`, `time.time` |
| 5 JSONB reassigned, never mutated in place | `test_golden_rules.py` (AST check) |
| 6 No lock during a slow HTTP call | `_prepare_call` closes its transaction before `handler.call`; "reject is not blocked by the in-flight call" test |
| 7 Late results discarded, timers guarded | `_finish_work_item` and the handlers' guards; timer and service-call tests |
| 8 Completing a non-open task = 409, nothing changes | `test_api_errors.py`, `test_human_tasks.py`, crash test E |
| 9 No `eval`/`exec` | `services/conditions.py` parser; `test_golden_rules.py` |
| 10 Definitions immutable | insert-only CRUD (`ON CONFLICT DO NOTHING` + body compare); `test_golden_rules.py`, `test_definitions.py` |
| 11 Claim with `SKIP LOCKED`, expired leases too | `crud/work_items.claim_due`; two-claimers test, lease tests, crash tests A/C/D |
| 12 At-least-once, said honestly | FAILURES.md; crash test D shows the repeated call and the single recorded effect |

## Tests

```
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements-dev.txt
docker compose up -d db          # the tests need Postgres on localhost:5433
pytest                           # about 2 minutes (real timers, real waits)
pytest tests/unit                # no database needed
```

Or inside the Python 3.12 image: `docker compose run --rm -e TEST_DATABASE_URL=postgresql+psycopg://workflow:workflow@db:5432/workflow_test api sh -c "pip install -q -r requirements-dev.txt && pytest"`.

Tests use a separate database `workflow_test` (created automatically). Time is real: short durations through `ESCALATION_SECONDS`/`RETRY_INITIAL_SECONDS`, no mocked clocks.

- `tests/unit`: durations, conditions, definition validation, handlers (fake session), DB wait, and the mechanically checkable golden rules.
- `tests/integration` (real Postgres, real worker thread, real credit stub): happy and reject paths, parallel join incl. a simultaneous-completion race, timers and escalation (fires once, not when completed in time), retries (exact attempts and backoff), the gateway at 1,000,000 and 1,000,001, both full loan flows with an event-by-event expected history, versioning (v1 and v2 side by side), the second process, and the status code for every kind of mistake.
- `tests/crash` (the worker and API run as separate OS processes and are killed with SIGKILL while really busy): mid HTTP call, after claiming but before acting, after the service answered but before the result was recorded, timers coming due during an outage, the API blocked inside its transaction, and Postgres itself killed and restarted. Each requires the EXACT history an undisturbed run produces. The Postgres-kill test only runs against the compose `db` container and is skipped if `TEST_DATABASE_URL` is set.

## Assumptions and decisions

Defaults agreed in the design notes:
- **Rejection:** any `reject` ends the instance as `rejected`; `outcome_reason` is the actor's comment; all open tasks become `cancelled`, all pending work items `cancelled`. A comment is required on reject (422 otherwise).
- **Escalation:** the timer starts when the task opens; on fire the old task becomes `escalated` and a new level-1 task for `escalate_to` opens, with no new timer. If the senior also does not answer, nothing further happens.
- **Retries:** exponential, `initial * 2^(attempt-1)`, no jitter; after the last failure the instance is `rejected` with reason `<node> failed after N attempts`.
- **Completion body:** `{decision, actor, comment?, variables?}`; `variables` are shallow-merged under the lock, then the engine writes `<node_id>_decision` (which always wins).
- **Starting:** `{process, variables, version?}`; latest version if omitted; pinned forever.
- **Workers:** several are safe by design (`SKIP LOCKED`); compose runs one. Lease 30 s, poll 500 ms, both configurable.
- **Auth is out of scope:** `actor` is a trusted free-text string; any caller can complete any task.
- **Time in tests:** short real durations through configuration, not mocked clocks.

Decisions made while building (the brief was silent):
- `on_reject` and `on_failure` must point at `end` nodes; `timeout` and `on_timeout` come together; `parallel_split` needs 2+ targets; loops are rejected at load; durations are `<int><s|m|h>`.
- Conditions: a bool never equals a number; ordering needs two numbers or two strings; a variable missing at evaluation time is an error (not checked at load). `amount > 1000000` means exactly 1,000,000 does NOT go to the committee.
- Definitions load all-or-nothing in one transaction at API startup; changing a file needs a rebuild/restart. Stored `body` is the file as written.
- `ESCALATION_SECONDS` affects human-task timeouts only; a `timer` node keeps its own duration. `RETRY_INITIAL_SECONDS` overrides `retry.initial`.
- A service answer must be a JSON object; it is shallow-merged into the variables (same-named variables are overwritten). Any other outcome is a failed attempt (including 4xx: all failures are retried alike).
- The credit score is stored in `variables.credit_score`, but no rule acts on it (the brief names none). Adding one is a gateway in the definition, no code change.
- History `at` is the database transaction start time, so events of one transaction share an instant; order is `history.id`. Default end reason: `reached end node '<id>'`.
- The engine never runs a node that is already `done` (records `node_skipped`), a second safety net behind the join guarantee.
- Deviations from the layout in the design notes: `FAILURES.md` and `AI_USAGE.md` live in `docs/`; Postgres is published on host port 5433; the unused `CREDIT_URL` setting was removed (the URL is in the definition); `httpx` is a runtime dependency; tests need a local venv (the image has no test tools).
- The risk check of `expense_refund` reuses the credit stub's `/score`, the only external service we run.

## Project layout

```
app/            main.py (FastAPI + startup), worker.py (polling loop), config.py, database.py (engine, transaction(), now())
  routers/      HTTP only          schemas/   request/response + definition validation
  services/     engine_service.py (the engine, owns transactions), definition_loader.py, conditions.py, durations.py
  handlers/     one file per node type (no HTTP, no commits)      crud/   queries only, never commit
  models/       the 5 tables       wait_for_db.py   startup helper
definitions/    loan_request.json (v1), loan_request_v2.json, expense_refund.json
credit_stub/    flaky demo service (fail first N, failure rate, delay, honours the idempotency key)
alembic/        the one migration    tests/   unit, integration, crash    docs/   FAILURES.md, AI_USAGE.md, PLAN.md
```
