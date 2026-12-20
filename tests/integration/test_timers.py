"""Timers, escalation and the worker. Real short durations, no mocked clocks."""
import threading
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import config
from app.database import engine
from app.services import engine_service
from app.services.definition_loader import register_definition
from app.worker import run_loop

ESC = 3  # ESCALATION_SECONDS for these tests

ESCALATING = {
    "name": "escalating", "version": 1, "start": "start",
    "nodes": {
        "start": {"type": "start", "next": "review"},
        "review": {"type": "human_task", "role": "manager", "timeout": "24h",
                   "on_timeout": {"escalate_to": "senior_manager"}, "on_reject": "rejected", "next": "approved"},
        "approved": {"type": "end", "outcome": "approved"},
        "rejected": {"type": "end", "outcome": "rejected"},
    },
}
DELAYED = {
    "name": "delayed", "version": 1, "start": "start",
    "nodes": {
        "start": {"type": "start", "next": "cool_off"},
        "cool_off": {"type": "timer", "duration": "2s", "next": "approved"},
        "approved": {"type": "end", "outcome": "approved"},
    },
}


@pytest.fixture(autouse=True)
def short_escalation(monkeypatch):
    monkeypatch.setattr(config, "ESCALATION_SECONDS", ESC)


@pytest.fixture
def client():
    from app.main import app
    with TestClient(app) as c:
        register_definition(ESCALATING)
        register_definition(DELAYED)
        yield c


@pytest.fixture
def worker():
    stop = threading.Event()
    t = threading.Thread(target=run_loop, args=(stop, "test-worker", 0.1), daemon=True)
    t.start()
    yield
    stop.set()
    t.join(timeout=5)


def wait_for(fn, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError("condition not reached in time")


def q(sql, **p):
    with engine.connect() as c:
        return c.execute(text(sql), p).scalar()


def start(client, process):
    return client.post("/instances", json={"process": process}).json()


def event_types(client, iid):
    return [h["event_type"] for h in client.get(f"/instances/{iid}/history").json()]


def make_due(iid):
    with engine.begin() as c:
        c.execute(text("UPDATE work_items SET due_at = now() WHERE instance_id = :i AND state = 'pending'"), {"i": iid})


# ---- escalation -------------------------------------------------------------

def test_escalation_fires_once_and_escalated_task_can_finish_the_process(client, worker):
    inst = start(client, "escalating")
    iid = inst["id"]
    assert q("SELECT state FROM work_items WHERE instance_id = :i", i=iid) == "pending"
    assert client.get("/tasks", params={"role": "senior_manager"}).json() == []  # not yet

    senior = wait_for(lambda: client.get("/tasks", params={"role": "senior_manager"}).json())
    assert len(senior) == 1 and senior[0]["escalation_level"] == 1 and senior[0]["status"] == "open"
    original = client.get("/tasks", params={"status": "escalated"}).json()
    assert len(original) == 1 and original[0]["role"] == "manager" and original[0]["escalation_level"] == 0
    assert client.get("/tasks", params={"role": "manager"}).json() == []  # no longer open

    time.sleep(ESC + 1)  # a second escalation would have shown up by now
    types = event_types(client, iid)
    assert types.count("task_escalated") == 1 and types.count("timer_fired") == 1
    assert len(client.get("/tasks", params={"role": "senior_manager"}).json()) == 1
    assert q("SELECT count(*) FROM work_items WHERE instance_id = :i", i=iid) == 1
    assert q("SELECT state FROM work_items WHERE instance_id = :i", i=iid) == "done"
    got = client.get(f"/instances/{iid}").json()
    assert got["status"] == "running" and got["node_states"]["review"] == "waiting"

    # the replaced task can no longer be completed; the escalated one can
    assert client.post(f"/tasks/{original[0]['id']}/complete", json={"decision": "approve", "actor": "m"}).status_code == 409
    assert client.post(f"/tasks/{senior[0]['id']}/complete", json={"decision": "approve", "actor": "s"}).status_code == 200
    assert client.get(f"/instances/{iid}").json()["status"] == "approved"


def test_no_escalation_when_completed_in_time(client, worker):
    inst = start(client, "escalating")
    iid = inst["id"]
    task = client.get("/tasks", params={"role": "manager"}).json()[0]
    assert client.post(f"/tasks/{task['id']}/complete", json={"decision": "approve", "actor": "m"}).status_code == 200
    assert q("SELECT state FROM work_items WHERE instance_id = :i", i=iid) == "cancelled"

    time.sleep(ESC + 2)  # the timer would have fired by now
    assert client.get("/tasks", params={"role": "senior_manager"}).json() == []
    types = event_types(client, iid)
    assert "task_escalated" not in types and "timer_fired" not in types
    assert types.count("work_item_cancelled") == 1
    assert client.get(f"/instances/{iid}").json()["status"] == "approved"


def test_reject_in_time_also_cancels_the_timer(client, worker):
    inst = start(client, "escalating")
    task = client.get("/tasks").json()[0]
    client.post(f"/tasks/{task['id']}/complete", json={"decision": "reject", "actor": "m", "comment": "no"})
    assert q("SELECT state FROM work_items WHERE instance_id = :i", i=inst["id"]) == "cancelled"
    time.sleep(ESC + 1)
    assert "task_escalated" not in event_types(client, inst["id"])


def test_timer_claimed_before_completion_is_discarded_not_acted_on(client):
    # Worker claimed the timer, then the manager completed the task, then the worker
    # carries on: the guards must stop the escalation (golden rule 7). No worker thread:
    # we drive the two phases by hand to control the interleaving.
    inst = start(client, "escalating")
    iid = inst["id"]
    make_due(iid)
    item_id = engine_service.claim_next("w1")
    assert item_id is not None
    task = client.get("/tasks").json()[0]
    client.post(f"/tasks/{task['id']}/complete", json={"decision": "approve", "actor": "m"})
    assert q("SELECT state FROM work_items WHERE id = :i", i=item_id) == "claimed"  # cancel skips claimed items

    engine_service.run_work_item(item_id, "w1")
    assert q("SELECT state FROM work_items WHERE id = :i", i=item_id) == "cancelled"
    types = event_types(client, iid)
    assert "work_item_discarded" in types and "task_escalated" not in types
    assert client.get("/tasks", params={"role": "senior_manager"}).json() == []


def test_timer_fire_with_task_already_completed_but_instance_running_is_ignored(client):
    # Instance still running (second step open) but the timer's own task is gone: ignore.
    inst = start(client, "escalating")
    iid = inst["id"]
    make_due(iid)
    item_id = engine_service.claim_next("w1")
    with engine.begin() as c:  # simulate: task no longer open, node no longer waiting
        c.execute(text("UPDATE human_tasks SET status='completed' WHERE instance_id=:i"), {"i": iid})
    engine_service.run_work_item(item_id, "w1")
    assert "task_escalated" not in event_types(client, iid)
    ignored = [h for h in client.get(f"/instances/{iid}/history").json() if h["event_type"] == "timer_fired"]
    assert ignored[0]["details"]["action"] == "ignored"
    assert q("SELECT state FROM work_items WHERE id = :i", i=item_id) == "done"


# ---- timer node -------------------------------------------------------------

def test_timer_node_waits_then_continues(client, worker):
    inst = start(client, "delayed")
    iid = inst["id"]
    assert inst["status"] == "running" and inst["node_states"]["cool_off"] == "waiting"
    assert q("SELECT count(*) FROM work_items WHERE instance_id=:i AND state='pending'", i=iid) == 1
    time.sleep(1)
    assert client.get(f"/instances/{iid}").json()["status"] == "running"  # 2s not over yet
    wait_for(lambda: client.get(f"/instances/{iid}").json()["status"] == "approved")
    got = client.get(f"/instances/{iid}").json()
    assert got["node_states"] == {"start": "done", "cool_off": "done", "approved": "done"}
    assert event_types(client, iid) == [
        "instance_started", "node_done", "timer_scheduled", "timer_fired", "node_done", "node_done",
        "instance_finished",
    ]


def test_timer_node_not_affected_by_escalation_override(client):
    inst = start(client, "delayed")
    due = q("SELECT extract(epoch FROM due_at - created_at) FROM work_items WHERE instance_id=:i", i=inst["id"])
    assert 1.5 < float(due) < 2.5  # 2s from the definition, not ESC=3


# ---- claiming ---------------------------------------------------------------

def test_nothing_due_means_nothing_claimed(client):
    start(client, "delayed")  # due in 2s
    assert engine_service.claim_next("w1") is None


def test_expired_lease_is_reclaimed_and_stale_worker_is_ignored(client):
    inst = start(client, "delayed")
    iid = inst["id"]
    make_due(iid)
    item_id = engine_service.claim_next("dead-worker", lease_seconds=1)
    assert item_id is not None
    assert engine_service.claim_next("w2") is None  # lease still valid
    time.sleep(1.3)
    assert engine_service.claim_next("w2") == item_id  # lease expired: reclaimed
    assert q("SELECT claimed_by FROM work_items WHERE id=:i", i=item_id) == "w2"

    engine_service.run_work_item(item_id, "dead-worker")  # stale worker wakes up: must do nothing
    assert client.get(f"/instances/{iid}").json()["status"] == "running"
    engine_service.run_work_item(item_id, "w2")
    assert client.get(f"/instances/{iid}").json()["status"] == "approved"
    engine_service.run_work_item(item_id, "w2")  # replay after completion: still exactly once
    assert event_types(client, iid).count("timer_fired") == 1


def test_skip_locked_two_claimers_one_item(client):
    from app.crud import work_items as wi
    from app.database import transaction
    inst = start(client, "delayed")
    make_due(inst["id"])
    with transaction() as s1:
        first = wi.claim_due(s1, "a", 30)
        with transaction() as s2:  # runs while s1 still holds the row lock
            second = wi.claim_due(s2, "b", 30)
    assert first is not None and second is None
