"""service_call: retries with backoff, idempotency key, late results, at-least-once."""
import pytest
from fastapi.testclient import TestClient

from app import config
from app.services import engine_service
from app.services.definition_loader import register_definition
from tests.integration.helpers import WorkerThread, q, rows, wait_for

BACKOFF_INITIAL = 1  # RETRY_INITIAL_SECONDS for tests: waits of 1s then 2s


def call_def(url):
    return {
        "name": "call", "version": 1, "start": "start",
        "nodes": {
            "start": {"type": "start", "next": "credit"},
            "credit": {"type": "service_call", "url": url,
                       "retry": {"max_attempts": 3, "backoff": "exponential", "initial": "60s"},
                       "on_failure": "rejected", "next": "approved"},
            "approved": {"type": "end", "outcome": "approved"},
            "rejected": {"type": "end", "outcome": "rejected"},
        },
    }


def parallel_def(url):
    """A service call racing a human task, joined afterwards."""
    return {
        "name": "par_call", "version": 1, "start": "start",
        "nodes": {
            "start": {"type": "start", "next": "split"},
            "split": {"type": "parallel_split", "next": ["credit", "docs"]},
            "credit": {"type": "service_call", "url": url,
                       "retry": {"max_attempts": 3, "backoff": "exponential", "initial": "60s"},
                       "on_failure": "rejected", "next": "join"},
            "docs": {"type": "human_task", "role": "reviewer", "timeout": "24h",
                     "on_timeout": {"escalate_to": "senior"}, "on_reject": "rejected", "next": "join"},
            "join": {"type": "join", "wait_for": ["credit", "docs"], "next": "approved"},
            "approved": {"type": "end", "outcome": "approved"},
            "rejected": {"type": "end", "outcome": "rejected"},
        },
    }


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch):
    # The definitions say initial=60s; the env override (like ESCALATION_SECONDS) wins.
    monkeypatch.setattr(config, "RETRY_INITIAL_SECONDS", BACKOFF_INITIAL)


@pytest.fixture
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c


def start(client, process, **variables):
    r = client.post("/instances", json={"process": process, "variables": variables})
    assert r.status_code == 201
    return r.json()


def inst(client, iid):
    return client.get(f"/instances/{iid}").json()


def hist(client, iid):
    return client.get(f"/instances/{iid}/history").json()


def kinds(client, iid, node="credit"):
    return [h["event_type"] for h in hist(client, iid) if h["node_id"] == node]


def test_success_first_try_merges_response_and_sends_idempotency_key(client, stub):
    state, url = stub
    register_definition(call_def(url))
    with WorkerThread():
        i = start(client, "call", amount=10)
        wait_for(lambda: inst(client, i["id"])["status"] == "approved")
    got = inst(client, i["id"])
    assert got["variables"]["credit_score"] == state.results[f"{i['id']}:credit:1"]
    assert got["variables"]["amount"] == 10  # existing variables kept
    assert got["node_states"] == {"start": "done", "credit": "done", "approved": "done"}
    assert kinds(client, i["id"]) == ["service_call_scheduled", "service_succeeded", "node_done"]
    assert [c["key"] for c in state.calls] == [f"{i['id']}:credit:1"]


def test_fails_twice_then_succeeds_three_attempts_with_backoff(client, stub):
    state, url = stub
    state.reset(fail_first_n=2)
    register_definition(call_def(url))
    with WorkerThread():
        i = start(client, "call")
        iid = i["id"]
        wait_for(lambda: inst(client, iid)["status"] == "approved", timeout=20)

    assert [(c["key"], c["status"]) for c in state.calls] == [
        (f"{iid}:credit:1", 500), (f"{iid}:credit:2", 500), (f"{iid}:credit:3", 200)]
    assert kinds(client, iid) == [
        "service_call_scheduled", "service_failed", "retry_scheduled",
        "service_failed", "retry_scheduled", "service_succeeded", "node_done"]
    events = hist(client, iid)
    failed = [h["details"] for h in events if h["event_type"] == "service_failed"]
    assert [(d["attempt"], d["error"]) for d in failed] == [(1, "HTTP 500"), (2, "HTTP 500")]
    retries = [h["details"] for h in events if h["event_type"] == "retry_scheduled"]
    assert [(d["attempt"], d["backoff_seconds"]) for d in retries] == [(2, 1), (3, 2)]  # initial * 2^(n-1)

    # Backoff spacing as stored: each retry's due_at is exactly backoff seconds after the failure.
    spacing = rows(
        "SELECT attempt, extract(epoch FROM due_at - created_at) FROM work_items "
        "WHERE instance_id = :i AND attempt > 1 ORDER BY attempt", i=iid)
    assert [(a, float(s)) for a, s in spacing] == [(2, 1.0), (3, 2.0)]
    # ...and the retries really waited: attempt 3 cannot have started less than 2s after attempt 2.
    started = [h["at"] for h in events if h["event_type"] in ("service_failed", "service_succeeded")]
    from datetime import datetime
    t = [datetime.fromisoformat(x.replace("Z", "+00:00")) for x in started]
    assert (t[1] - t[0]).total_seconds() >= 1.0 and (t[2] - t[1]).total_seconds() >= 2.0
    assert q("SELECT count(*) FROM work_items WHERE instance_id=:i AND state='done'", i=iid) == 3


def test_fails_three_times_instance_is_rejected_after_exactly_three_attempts(client, stub):
    state, url = stub
    state.reset(fail_first_n=99)
    register_definition(call_def(url))
    with WorkerThread():
        i = start(client, "call")
        iid = i["id"]
        wait_for(lambda: inst(client, iid)["status"] == "rejected", timeout=20)
        import time
        time.sleep(1.5)  # a 4th attempt would have been scheduled by now
    got = inst(client, iid)
    assert got["outcome_reason"] == "credit failed after 3 attempts"
    assert got["node_states"] == {"start": "done", "credit": "failed", "rejected": "done"}
    assert len(state.calls) == 3
    assert kinds(client, iid).count("service_failed") == 3 and kinds(client, iid).count("retry_scheduled") == 2
    assert q("SELECT count(*) FROM work_items WHERE instance_id=:i", i=iid) == 3
    assert q("SELECT count(*) FROM work_items WHERE instance_id=:i AND state <> 'done'", i=iid) == 0
    assert hist(client, iid)[-1]["details"]["reason"] == "credit failed after 3 attempts"


def test_retry_exhaustion_cancels_sibling_task_and_its_timer(client, stub):
    state, url = stub
    state.reset(fail_first_n=99)
    register_definition(parallel_def(url))
    with WorkerThread():
        i = start(client, "par_call")
        iid = i["id"]
        assert q("SELECT count(*) FROM human_tasks WHERE instance_id=:i AND status='open'", i=iid) == 1
        wait_for(lambda: inst(client, iid)["status"] == "rejected", timeout=20)
    got = inst(client, iid)
    assert got["node_states"]["docs"] == "cancelled" and got["node_states"]["credit"] == "failed"
    assert "join" not in got["node_states"]
    assert q("SELECT status FROM human_tasks WHERE instance_id=:i", i=iid) == "cancelled"
    assert q("SELECT count(*) FROM work_items WHERE instance_id=:i AND state='pending'", i=iid) == 0
    assert q("SELECT state FROM work_items WHERE instance_id=:i AND kind='timer'", i=iid) == "cancelled"


def test_service_success_then_human_branch_joins(client, stub):
    state, url = stub
    register_definition(parallel_def(url))
    with WorkerThread():
        i = start(client, "par_call")
        iid = i["id"]
        wait_for(lambda: inst(client, iid)["node_states"].get("credit") == "done")
        assert inst(client, iid)["status"] == "running"  # join still waits for the human branch
        task = client.get("/tasks", params={"role": "reviewer"}).json()[0]
        assert client.post(f"/tasks/{task['id']}/complete", json={"decision": "approve", "actor": "a"}).status_code == 200
    got = inst(client, iid)
    assert got["status"] == "approved" and "credit_score" in got["variables"]


def test_late_result_for_a_finished_instance_is_discarded_and_recorded(client, stub):
    state, url = stub
    state.reset(delay_seconds=1.5)  # a slow service
    register_definition(parallel_def(url))
    with WorkerThread():
        i = start(client, "par_call")
        iid = i["id"]
        wait_for(lambda: len(state.calls) == 1)  # the call is in flight right now
        task = client.get("/tasks", params={"role": "reviewer"}).json()[0]
        r = client.post(f"/tasks/{task['id']}/complete", json={"decision": "reject", "actor": "a", "comment": "stop"})
        assert r.status_code == 200  # not blocked by the in-flight call: no lock held during HTTP
        wait_for(lambda: "work_item_discarded" in [h["event_type"] for h in hist(client, iid)], timeout=10)
    got = inst(client, iid)
    assert got["status"] == "rejected" and got["outcome_reason"] == "stop"
    assert "credit_score" not in got["variables"]  # the late result was NOT applied
    d = [h["details"] for h in hist(client, iid) if h["event_type"] == "work_item_discarded"][0]
    assert d["reason"] == "instance is rejected" and d["discarded_result"]["ok"] is True
    assert q("SELECT state FROM work_items WHERE instance_id=:i AND kind='run'", i=iid) == "cancelled"
    assert "service_succeeded" not in kinds(client, iid)


class SimulatedCrash(Exception):
    pass


def test_crash_after_the_call_before_recording_repeats_the_call_with_the_same_key(client, stub, monkeypatch):
    """At-least-once, made visible: the external call happens twice, the effect is recorded once."""
    state, url = stub
    register_definition(call_def(url))
    i = start(client, "call")
    iid = i["id"]
    key = f"{iid}:credit:1"

    real_finish = engine_service._finish_work_item
    monkeypatch.setattr(engine_service, "_finish_work_item",
                        lambda *a, **k: (_ for _ in ()).throw(SimulatedCrash()))
    item_id = engine_service.claim_next("w1", lease_seconds=1)
    with pytest.raises(SimulatedCrash):
        engine_service.run_work_item(item_id, "w1")  # call done, result never recorded
    assert [c["key"] for c in state.calls] == [key]
    assert inst(client, iid)["status"] == "running" and "service_succeeded" not in kinds(client, iid)

    monkeypatch.setattr(engine_service, "_finish_work_item", real_finish)
    import time
    time.sleep(1.3)  # lease expires
    assert engine_service.claim_next("w2") == item_id
    engine_service.run_work_item(item_id, "w2")
    assert [(c["key"], c["replay"]) for c in state.calls] == [(key, False), (key, True)]  # same key twice
    engine_service.run_work_item(item_id, "w1")  # the crashed worker "comes back": must do nothing
    assert inst(client, iid)["status"] == "approved"
    assert kinds(client, iid).count("service_succeeded") == 1
    assert inst(client, iid)["variables"]["credit_score"] == state.results[key]


def test_unreachable_service_is_a_failed_attempt_not_a_crash(client):
    register_definition(call_def("http://127.0.0.1:9/score"))  # nothing listens on port 9
    i = start(client, "call")
    item_id = engine_service.claim_next("w1")
    engine_service.run_work_item(item_id, "w1")
    d = [h["details"] for h in hist(client, i["id"]) if h["event_type"] == "service_failed"][0]
    assert d["attempt"] == 1 and "ConnectError" in d["error"]
    assert q("SELECT count(*) FROM work_items WHERE instance_id=:i AND attempt=2 AND state='pending'", i=i["id"]) == 1
