"""Kill -9 the worker / API at awkward moments, restart, and require the exact history an
undisturbed run would have produced: nothing missing, nothing duplicated.

Crash points (all real, none simulated inside the app):
  A  worker killed while an HTTP call to the credit service is in flight
  B  worker killed while instances wait on timers; timers come due during the outage
  C  worker killed after it CLAIMED a timer item, before it acted on it
  D  worker killed after the service call succeeded, before the result was recorded
  E  API killed in the middle of a request (blocked inside its transaction)
  F  the database killed and restarted while the worker and the API keep running
"""
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text

from app import config
from app.database import engine
from app.services import engine_service
from app.services.definition_loader import register_definition
from tests.crash.conftest import ROOT, free_port
from tests.integration.helpers import LOAN_APPROVED_TRACE, q, rows, trace_of, wait_for

# ---- processes ---------------------------------------------------------------

LOAN = json.loads((ROOT / "definitions" / "loan_request.json").read_text())
REVIEW = {
    "name": "review", "version": 1, "start": "start",
    "nodes": {
        "start": {"type": "start", "next": "review"},
        "review": {"type": "human_task", "role": "manager", "on_reject": "rejected", "next": "approved"},
        "approved": {"type": "end", "outcome": "approved"},
        "rejected": {"type": "end", "outcome": "rejected"},
    },
}
DELAYED = {
    "name": "delayed", "version": 1, "start": "start",
    "nodes": {
        "start": {"type": "start", "next": "cool_off"},
        "cool_off": {"type": "timer", "duration": "4s", "next": "approved"},
        "approved": {"type": "end", "outcome": "approved"},
    },
}
DELAYED_TRACE = [
    ("instance_started", None, "engine"), ("node_done", "start", "engine"), ("timer_scheduled", "cool_off", "engine"),
    ("timer_fired", "cool_off", "engine"), ("node_done", "cool_off", "engine"), ("node_done", "approved", "engine"),
    ("instance_finished", None, "engine")]
REVIEW_TRACE = [
    ("instance_started", None, "engine"), ("node_done", "start", "engine"), ("task_opened", "review", "engine"),
    ("task_completed", "review", "alice"), ("node_done", "review", "engine"), ("node_done", "approved", "engine"),
    ("instance_finished", None, "engine")]


def register_loan(stub_url):
    """The shipped loan graph, but pointing at the local credit stub (the worker is a separate process)."""
    loan = json.loads(json.dumps(LOAN))
    loan["name"] = "loan_crash"
    loan["nodes"]["credit_check"]["url"] = stub_url
    register_definition(loan)


def start_loan(amount=500):
    return str(engine_service.start_instance("loan_crash", {"amount": amount}).id)


def open_task_id(iid, node):
    return q("SELECT id FROM human_tasks WHERE instance_id=:i AND node_id=:n AND status='open'", i=iid, n=node)


def complete(iid, node, actor="alice"):
    engine_service.complete_task(open_task_id(iid, node), "approve", actor, None, {})


def status(iid):
    return q("SELECT status FROM instances WHERE id=:i", i=iid)


def node_state(iid, node):
    return q("SELECT node_states->>:n FROM instances WHERE id=:i", i=iid, n=node)


def assert_nothing_left_in_the_queue(*iids):
    for iid in iids:
        assert q("SELECT count(*) FROM work_items WHERE instance_id=:i AND state NOT IN ('done','cancelled')", i=iid) == 0


def hold_instance_lock(iid):
    """Another transaction holding the instance row lock, so a worker blocks inside its own transaction."""
    conn = engine.connect()
    conn.execute(text("SELECT id FROM instances WHERE id = :i FOR UPDATE"), {"i": iid})
    return conn


def release(conn):
    conn.rollback()
    conn.close()


# ---- A: killed during the HTTP call -------------------------------------------

def test_a_worker_killed_during_service_calls_loses_nothing(stub, procs):
    state, url = stub
    state.reset(delay_seconds=1.5)  # a slow credit service: calls stay in flight long enough to kill
    register_loan(url)
    iids = [start_loan() for _ in range(4)]
    for iid in iids:
        complete(iid, "manager_approval")  # each approval schedules a credit call

    first = procs.start_worker()
    wait_for(lambda: len(state.calls) >= 1)  # a call is in flight: the item is claimed, the answer not recorded
    procs.kill9(first)
    assert all(node_state(i, "credit_check") == "waiting" for i in iids)  # nothing was recorded by the dead worker

    procs.start_worker()
    for iid in iids:
        wait_for(lambda: node_state(iid, "credit_check") == "done", timeout=40)
    for iid in iids:
        complete(iid, "document_review", "bob")

    for iid in iids:
        assert status(iid) == "approved"
        assert trace_of(iid) == LOAN_APPROVED_TRACE, f"history of {iid} differs from an undisturbed run"
    assert_nothing_left_in_the_queue(*iids)
    # At-least-once, visible: a key may appear twice, but the repeat is a replay of the same key.
    by_key = {}
    for c in state.calls:
        by_key.setdefault(c["key"], []).append(c)
    assert set(by_key) == {f"{i}:credit_check:1" for i in iids}
    for calls in by_key.values():
        assert len(calls) <= 2 and all(c["replay"] for c in calls[1:])


# ---- B: killed while waiting on timers ---------------------------------------------

def test_b_timers_that_come_due_while_the_worker_is_dead_fire_once_after_restart(procs, monkeypatch):
    monkeypatch.setattr(config, "ESCALATION_SECONDS", 3)
    register_definition(LOAN)
    register_definition(DELAYED)
    worker = procs.start_worker()
    time.sleep(1)  # worker idle and polling
    loans = [str(engine_service.start_instance("loan_request", {"amount": 5}, 1).id) for _ in range(3)]
    delayed = [str(engine_service.start_instance("delayed", {}).id) for _ in range(3)]
    time.sleep(0.5)
    procs.kill9(worker)  # timers (3s escalation, 4s delay) are still in the future

    time.sleep(5)  # ...and now all of them are overdue while nobody is running
    assert all(status(i) == "running" for i in loans + delayed)
    assert q("SELECT count(*) FROM work_items WHERE state = 'pending' AND due_at < now()") == 6

    procs.start_worker()
    for iid in delayed:
        wait_for(lambda: status(iid) == "approved", timeout=30)
    for iid in loans:
        wait_for(lambda: tasks_for(iid, "senior_manager"), timeout=30)
    time.sleep(3)  # a duplicate firing would have shown up by now

    for iid in delayed:
        assert trace_of(iid) == DELAYED_TRACE
    for iid in loans:
        events = [t[0] for t in trace_of(iid)]
        assert events.count("timer_fired") == 1 and events.count("task_escalated") == 1
        assert len(tasks_for(iid, "senior_manager")) == 1 and tasks_for(iid, "manager") == []
        assert status(iid) == "running"
    assert_nothing_left_in_the_queue(*loans, *delayed)


def tasks_for(iid, role):
    return rows("SELECT id FROM human_tasks WHERE instance_id=:i AND role=:r AND status='open'", i=iid, r=role)


# ---- C: killed after claiming, before acting ------------------------------------------

def test_c_worker_killed_after_claiming_a_timer_before_acting_on_it(procs, monkeypatch):
    monkeypatch.setattr(config, "ESCALATION_SECONDS", 1)
    register_definition(LOAN)
    iid = str(engine_service.start_instance("loan_request", {"amount": 5}, 1).id)
    lock = hold_instance_lock(iid)  # the worker will claim the due timer, then wait for this lock

    first = procs.start_worker()
    claimed_by = wait_for(lambda: q("SELECT claimed_by FROM work_items WHERE instance_id=:i AND state='claimed'", i=iid))
    procs.kill9(first)  # claimed, lease running, nothing done
    release(lock)
    assert q("SELECT state FROM work_items WHERE instance_id=:i", i=iid) == "claimed"
    assert tasks_for(iid, "senior_manager") == []

    procs.start_worker()  # after the lease expires the item is claimed again and processed
    wait_for(lambda: tasks_for(iid, "senior_manager"), timeout=30)
    time.sleep(3)
    events = [t[0] for t in trace_of(iid)]
    assert events.count("timer_fired") == 1 and events.count("task_escalated") == 1
    assert q("SELECT state FROM work_items WHERE instance_id=:i", i=iid) == "done"
    assert q("SELECT claimed_by FROM work_items WHERE instance_id=:i", i=iid) != claimed_by  # a different worker finished it


# ---- D: killed after the call, before recording the result ------------------------------

def test_d_worker_killed_after_the_service_answered_repeats_the_call_but_records_once(stub, procs):
    state, url = stub
    register_loan(url)
    iid = start_loan()
    complete(iid, "manager_approval")  # credit item is now due
    key = f"{iid}:credit_check:1"
    lock = hold_instance_lock(iid)  # the worker will call the service, then block before recording

    first = procs.start_worker()
    wait_for(lambda: len(state.calls) == 1)
    wait_for(lambda: q("SELECT state FROM work_items WHERE instance_id=:i AND node_id='credit_check'", i=iid) == "claimed")
    procs.kill9(first)  # the service HAS answered; we never recorded it
    release(lock)
    assert node_state(iid, "credit_check") == "waiting" and "service_succeeded" not in [t[0] for t in trace_of(iid)]

    procs.start_worker()
    wait_for(lambda: node_state(iid, "credit_check") == "done", timeout=30)
    complete(iid, "document_review", "bob")

    assert [(c["key"], c["replay"]) for c in state.calls] == [(key, False), (key, True)]  # same key twice
    assert status(iid) == "approved"
    assert trace_of(iid) == LOAN_APPROVED_TRACE  # the effect was recorded once
    assert q("SELECT variables->>'credit_score' FROM instances WHERE id=:i", i=iid) == str(state.results[key])
    assert_nothing_left_in_the_queue(iid)


# ---- E: API killed mid-request -----------------------------------------------------------

def test_e_api_killed_in_the_middle_of_a_request_changes_nothing_and_a_retry_works(procs):
    register_definition(REVIEW)
    port = free_port()
    api = procs.start_api(port)
    base = f"http://127.0.0.1:{port}"
    iid = httpx.post(f"{base}/instances", json={"process": "review"}).json()["id"]
    task_id = open_task_id(iid, "review")

    def snapshot():
        return (rows("SELECT status, variables::text, node_states::text FROM instances WHERE id=:i", i=iid),
                rows("SELECT id, event_type FROM history WHERE instance_id=:i ORDER BY id", i=iid),
                rows("SELECT id, status, decision FROM human_tasks WHERE instance_id=:i", i=iid))

    before = snapshot()
    lock = hold_instance_lock(iid)
    outcome = {}

    def request():
        try:
            outcome["status"] = httpx.post(f"{base}/tasks/{task_id}/complete",
                                           json={"decision": "approve", "actor": "alice"}, timeout=30).status_code
        except httpx.HTTPError as e:
            outcome["error"] = type(e).__name__

    t = threading.Thread(target=request)
    t.start()
    wait_for(lambda: q("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'") >= 1)  # blocked inside its transaction
    procs.kill9(api)
    t.join(timeout=10)
    assert "error" in outcome and "status" not in outcome  # the caller sees a failure, not a success
    release(lock)

    assert snapshot() == before  # not one row changed

    api = procs.start_api(port)
    assert httpx.post(f"{base}/tasks/{task_id}/complete", json={"decision": "approve", "actor": "alice"}).status_code == 200
    assert httpx.post(f"{base}/tasks/{task_id}/complete", json={"decision": "approve", "actor": "alice"}).status_code == 409
    assert status(iid) == "approved"
    assert trace_of(iid) == REVIEW_TRACE


# ---- F: the database killed and restarted ----------------------------------------------------

def compose(*args):
    return subprocess.run(["docker", "compose", *args], cwd=ROOT, capture_output=True, text=True)


def compose_db_running():
    if os.environ.get("TEST_DATABASE_URL"):
        return False  # not the compose database: we must not kill it
    try:
        r = compose("ps", "--status", "running", "-q", "db")
    except FileNotFoundError:
        return False
    return r.returncode == 0 and bool(r.stdout.strip())


def test_f_database_killed_and_restarted_while_the_worker_and_the_api_keep_running(procs):
    if not compose_db_running():
        pytest.skip("needs the compose db container (docker compose up -d db)")
    register_definition(DELAYED)
    port = free_port()
    api = procs.start_api(port)
    base = f"http://127.0.0.1:{port}"
    worker = procs.start_worker()
    iids = [str(engine_service.start_instance("delayed", {}).id) for _ in range(3)]
    assert httpx.get(f"{base}/instances/{iids[0]}").status_code == 200  # a pooled connection now exists
    time.sleep(1)

    assert compose("kill", "db").returncode == 0  # SIGKILL to Postgres: a real crash, WAL recovery on restart
    time.sleep(5)  # longer than the 4s timers: they come due while there is no database
    assert worker.poll() is None and api.poll() is None  # neither process died
    # While the database is gone the API stays up and answers honestly, quickly, without a traceback.
    assert httpx.get(f"{base}/health", timeout=5).status_code == 200  # liveness does not need the database
    t0 = time.monotonic()
    down = httpx.get(f"{base}/instances/{iids[0]}", timeout=20)
    assert down.status_code == 503 and down.json() == {"detail": "database unavailable, please retry"}
    assert httpx.post(f"{base}/instances", json={"process": "delayed"}, timeout=20).status_code == 503
    assert time.monotonic() - t0 < 15
    assert compose("up", "-d", "db").returncode == 0

    engine.dispose()  # drop the dead connections of this test process
    end = time.monotonic() + 60
    while True:
        try:
            with engine.connect() as c:
                c.execute(text("SELECT 1"))
            break
        except Exception:
            assert time.monotonic() < end, "database did not come back"
            time.sleep(0.5)

    wait_for(lambda: httpx.get(f"{base}/instances/{iids[0]}", timeout=20).status_code == 200, timeout=40)
    assert api.poll() is None  # the same API process serves again, with no restart
    for iid in iids:
        wait_for(lambda: status(iid) == "approved", timeout=40)
    assert worker.poll() is None  # the same worker process finished the job
    for iid in iids:
        assert trace_of(iid) == DELAYED_TRACE
    assert_nothing_left_in_the_queue(*iids)
