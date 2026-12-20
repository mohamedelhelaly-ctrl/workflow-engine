import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import engine
from app.services import engine_service
from app.services.definition_loader import register_definition

# start -> split -> [docs (reviewer), legal (legal, with escalation timer)] -> join
#       -> gateway: amount > 1,000,000 -> committee -> approved ; else approved
PAR = {
    "name": "par", "version": 1, "start": "start",
    "nodes": {
        "start": {"type": "start", "next": "split"},
        "split": {"type": "parallel_split", "next": ["docs", "legal"]},
        "docs": {"type": "human_task", "role": "reviewer", "on_reject": "rejected", "next": "join"},
        "legal": {"type": "human_task", "role": "legal", "timeout": "24h",
                  "on_timeout": {"escalate_to": "senior_legal"}, "on_reject": "rejected", "next": "join"},
        "join": {"type": "join", "wait_for": ["docs", "legal"], "next": "gw"},
        "gw": {"type": "exclusive_gateway",
               "branches": [{"when": "amount > 1000000", "next": "committee"}], "default": "approved"},
        "committee": {"type": "human_task", "role": "committee", "on_reject": "rejected", "next": "approved"},
        "approved": {"type": "end", "outcome": "approved"},
        "rejected": {"type": "end", "outcome": "rejected"},
    },
}


@pytest.fixture
def client():
    from app.main import app
    with TestClient(app) as c:
        register_definition(PAR)
        yield c


def start(client, **variables):
    r = client.post("/instances", json={"process": "par", "variables": variables})
    assert r.status_code == 201
    return r.json()


def task_of(client, role, status="open"):
    ts = client.get("/tasks", params={"role": role, "status": status}).json()
    return ts[0] if ts else None


def complete(client, task, decision="approve", **extra):
    body = {"decision": decision, "actor": "tester", **extra}
    if decision == "reject":
        body.setdefault("comment", "no")
    return client.post(f"/tasks/{task['id']}/complete", json=body)


def inst(client, iid):
    return client.get(f"/instances/{iid}").json()


def types(client, iid, node=None):
    return [h["event_type"] for h in client.get(f"/instances/{iid}/history").json()
            if node is None or h["node_id"] == node]


def q(sql, **p):
    with engine.connect() as c:
        return c.execute(text(sql), p).scalar()


def test_split_opens_both_branches(client):
    i = start(client, amount=5)
    assert i["status"] == "running"
    assert i["node_states"] == {"start": "done", "split": "done", "docs": "waiting", "legal": "waiting"}
    assert task_of(client, "reviewer") and task_of(client, "legal")
    assert "join" not in i["node_states"]


@pytest.mark.parametrize("order", [("reviewer", "legal"), ("legal", "reviewer")])
def test_join_fires_once_in_either_order(client, order):
    i = start(client, amount=5)
    iid = i["id"]
    first, second = (task_of(client, r) for r in order)
    assert complete(client, first).status_code == 200
    mid = inst(client, iid)
    assert mid["status"] == "running" and mid["node_states"]["join"] == "pending"
    assert "gw" not in mid["node_states"]
    assert types(client, iid, "join") == ["join_waiting"]

    assert complete(client, second).status_code == 200
    done = inst(client, iid)
    assert done["status"] == "approved"
    assert done["node_states"] == {
        "start": "done", "split": "done", "docs": "done", "legal": "done", "join": "done", "gw": "done", "approved": "done"}
    t = types(client, iid)
    assert t.count("join_ready") == 1 and t.count("gateway_chose") == 1 and t.count("instance_finished") == 1
    assert types(client, iid, "join") == ["join_waiting", "join_ready", "node_done"]


def test_simultaneous_completions_join_fires_exactly_once(client):
    # Repeat with fresh instances: if the instance lock were missing, two threads would
    # both see "the other branch is not done yet" (or both see "all done") sooner or later.
    for _ in range(15):
        i = start(client, amount=2_000_000)  # big: join must open exactly one committee task
        iid = i["id"]
        docs, legal = task_of_by_instance(iid, "docs"), task_of_by_instance(iid, "legal")
        barrier = threading.Barrier(2)
        errors = []

        def go(t):
            barrier.wait()
            try:
                engine_service.complete_task(t, "approve", "x", None, {})
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        ths = [threading.Thread(target=go, args=(t,)) for t in (docs, legal)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        assert errors == []
        ev = types(client, iid)
        assert ev.count("join_ready") == 1 and ev.count("join_waiting") == 1
        assert ev.count("gateway_chose") == 1
        assert q("SELECT count(*) FROM human_tasks WHERE instance_id=:i AND node_id='committee'", i=iid) == 1
        st = inst(client, iid)
        assert st["status"] == "running" and st["node_states"]["join"] == "done"
        assert st["node_states"]["committee"] == "waiting"
        assert st["variables"]["docs_decision"] == "approve" and st["variables"]["legal_decision"] == "approve"


def task_of_by_instance(iid, node):
    return q("SELECT id FROM human_tasks WHERE instance_id=:i AND node_id=:n", i=iid, n=node)


@pytest.mark.parametrize("amount,goes_to_committee", [
    (500, False), (1_000_000, False), (1_000_001, True), (5_000_000, True)])
def test_gateway_threshold(client, amount, goes_to_committee):
    i = start(client, amount=amount)
    complete(client, task_of(client, "reviewer"))
    complete(client, task_of(client, "legal"))
    got = inst(client, i["id"])
    gw = [h for h in client.get(f"/instances/{i['id']}/history").json() if h["event_type"] == "gateway_chose"][0]
    assert gw["details"]["evaluated"] == [{"when": "amount > 1000000", "result": goes_to_committee}]
    if goes_to_committee:
        assert got["status"] == "running" and got["node_states"]["committee"] == "waiting"
        assert gw["details"]["next"] == "committee"
        assert complete(client, task_of(client, "committee")).status_code == 200
        assert inst(client, i["id"])["status"] == "approved"
    else:
        assert got["status"] == "approved" and "committee" not in got["node_states"]  # never touched
        assert gw["details"]["chosen"] == "default" and gw["details"]["next"] == "approved"


def test_committee_reject_ends_rejected_with_reason(client):
    i = start(client, amount=2_000_000)
    complete(client, task_of(client, "reviewer"))
    complete(client, task_of(client, "legal"))
    assert complete(client, task_of(client, "committee"), "reject", comment="too risky").status_code == 200
    got = inst(client, i["id"])
    assert got["status"] == "rejected" and got["outcome_reason"] == "too risky"


@pytest.mark.parametrize("rejecting,other", [("reviewer", "legal"), ("legal", "reviewer")])
def test_rejection_in_one_branch_cancels_the_other(client, rejecting, other):
    i = start(client, amount=5)
    iid = i["id"]
    other_task = task_of(client, other)
    assert q("SELECT count(*) FROM work_items WHERE instance_id=:i AND state='pending'", i=iid) == 1  # legal timer
    assert complete(client, task_of(client, rejecting), "reject", comment="bad documents").status_code == 200
    got = inst(client, iid)
    assert got["status"] == "rejected" and got["outcome_reason"] == "bad documents"
    node = {"reviewer": "docs", "legal": "legal"}  # role -> node id
    assert got["node_states"][node[other]] == "cancelled" and got["node_states"][node[rejecting]] == "done"
    assert "join" not in got["node_states"] and "gw" not in got["node_states"]
    assert task_of(client, other, "cancelled")["id"] == other_task["id"]
    assert q("SELECT count(*) FROM work_items WHERE instance_id=:i AND state='pending'", i=iid) == 0
    assert complete(client, other_task).status_code == 409  # cannot complete the cancelled branch
    assert "task_cancelled" in types(client, iid)


def test_late_branch_after_rejection_cannot_continue_the_process(client):
    i = start(client, amount=5)
    docs, legal = task_of(client, "reviewer"), task_of(client, "legal")
    complete(client, docs, "reject", comment="no")
    assert complete(client, legal).status_code == 409
    assert "join_ready" not in types(client, i["id"])


def test_missing_gateway_variable_is_422_and_changes_nothing_then_retry_works(client):
    i = start(client)  # no 'amount'
    iid = i["id"]
    complete(client, task_of(client, "reviewer"))
    legal = task_of(client, "legal")
    before = client.get(f"/instances/{iid}/history").json()
    r = complete(client, legal)
    assert r.status_code == 422 and "unknown variable 'amount'" in r.json()["detail"]
    assert client.get(f"/instances/{iid}/history").json() == before  # rolled back completely
    assert task_of(client, "legal")["id"] == legal["id"]  # still open
    assert complete(client, legal, variables={"amount": 7}).status_code == 200
    assert inst(client, iid)["status"] == "approved"
