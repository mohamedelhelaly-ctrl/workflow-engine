# FAILURES: what this engine does not do, and where it can still hurt

Written to be read before the demo, not after. Each item says what happens, not what we hope happens.

## 1. Delivery guarantees (the important one)

- **External calls are AT-LEAST-ONCE, not exactly-once.** If a worker dies after the HTTP call but before recording the answer (or the call outlives the 30 s lease), the same attempt is called again with the same `Idempotency-Key` (`<instance>:<node>:<attempt>`). That is only safe if the remote service honours the key; our credit stub does, a real one must. Crash test D shows the call happening twice and the effect recorded once.
- **Different attempts have different keys.** If attempt 1 timed out on our side but succeeded remotely, attempt 2 is a new request for the service. The key protects replays of one attempt, not the whole node.
- **A service answer is trusted:** merged shallowly into the variables (same-named variables are overwritten), with no schema check. The call input is a snapshot read without a lock, so another branch can change variables while the call is in flight.
- **Starting an instance is not idempotent.** If the response to `POST /instances` is lost after the commit, a client retry creates a second instance. There is no client-supplied idempotency key.
- **Completing a task twice is 409**, so a client whose first answer was lost cannot tell "mine succeeded" from "someone else did" without reading the task or history.
- **A 503 during a database outage is best effort:** a request in flight when the database dies may return 503 although its transaction committed an instant earlier. Treat 503 like any lost response.

## 2. Single points of failure and recovery time

- **One PostgreSQL is the single point of failure.** If it is down, nothing progresses: the API answers 503, the worker logs errors and keeps polling, requests made meanwhile are lost (clients retry). Nothing is queued in memory. No replication, no failover, no backup strategy. After a hard kill Postgres recovers from its WAL (tested), and the api and worker reconnect by themselves.
- **Recovery after a worker crash takes up to one lease (30 s) plus a poll (0.5 s)** for the items it had claimed. A shorter lease recovers faster but makes a merely slow worker (a long HTTP call) more likely to be overtaken, which repeats the call.
- **Timers are only as precise as polling:** one fires between `due_at` and `due_at` + poll interval. After downtime all overdue timers fire at once on restart.
- **Poison work items.** If processing an item raises every time (a bug, or a worker-side gateway condition that cannot be evaluated), its transaction rolls back and it is retried every lease period forever. It is logged each time; there is no dead-letter state and no alert.
- **Restarts are bounded:** `restart: on-failure:5` restarts a crashed api/worker five times; a container stopped or `kill`ed on purpose stays down until an operator brings it back.
- **One worker in compose.** Several are safe by design (`SKIP LOCKED` plus checks under the instance lock), but this was only tested with two claimers inside one process, never with several worker containers under load.

## 3. Process semantics that are limited on purpose

- **Escalation is one level.** If the escalated task is not answered either, the instance waits indefinitely.
- **Not supported:** loops (rejected at load), sub-processes, message events, compensation, a join after an exclusive gateway (not detected at load: such a join would wait forever for a branch the gateway skipped), "first branch wins" parallelism. Every parallel branch must complete or the instance is rejected.
- **No migration of running instances** to a newer definition version. A flaw in an old version can only be worked around by hand.
- **Retry policy is minimal:** exponential only, no jitter, no cap, and a 400 is retried exactly like a 503.
- **A gateway needs its variables.** A missing or wrongly typed variable is detected when the gateway runs, not at load. Through the API that is a 422 and the same call can be retried with the variables; in `expense_refund` the gateway is first so it fails at start. In the loan the gateway runs after the join, so the same mistake first shows up when the last branch completes (or, if a worker triggers it, as a poison item).
- **The credit score is stored but no rule uses it.** A very low score does not reject a loan.

## 4. Security and operations

- **No authentication or authorization.** `actor` is free text, any caller can complete any task as anyone, and `POST /definitions` is open. Not safe to expose.
- **No rate limiting, request size limit or pagination.** `GET /tasks` and the history return everything. Input is validated only by type; values Postgres cannot store (NUL characters, NaN, out-of-range numbers) are caught late, by the database, as a generic 422 without a field name, and extremely deep JSON is not limited.
- **Definitions live in the image:** changing a file needs a rebuild and restart (or `POST /definitions` for a new version, which is not persisted to the files).
- **Secrets:** the Postgres password in `docker-compose.yml` and `.env.example` is a demo value.

## 5. Limits of what was tested

- The crash tests kill processes from the outside (SIGKILL at mid-call, after claim, while blocked in a transaction, with Postgres killed). They hit the interesting windows but cannot choose the exact instruction of death; for COMMIT itself we rely on Postgres atomicity.
- Tested on PostgreSQL 16 in Docker Desktop on one macOS machine; the suite also runs inside the Python 3.12 image. No load test, no long soak test, no clock-skew test (all time comes from the database clock, which is one clock here).
- Timer and retry tests use real short waits, so the suite takes about two minutes and depends on the machine not being badly overloaded.

## 6. With more time

1. Client idempotency keys for `POST /instances` and a way to read "did my completion happen".
2. A dead-letter state and a metric/alert for work items that keep failing; per-error retry rules (retry 5xx and timeouts, never 4xx), jitter and a cap.
3. Authentication, roles tied to the calling user instead of free-text `actor`, and `actor` checked against the task's role.
4. A second escalation level, and detecting "join after gateway" at load time.
5. Definition migration for running instances, with a dry-run report.
6. Several worker containers in the crash tests, and a load test.
7. Pagination, request size limits, structured logs and metrics.
