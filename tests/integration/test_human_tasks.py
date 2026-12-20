import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import engine
from app.services import engine_service
from app.services.definition_loader import register_definition

# Temporary test process: start -> human_task(review) -> end
REVIEW = {
    "name": "review", "version": 1, "start": "start",
    "nodes": {
        "start": {"type": "start", "next": "review"},
        "review": {"type": "human_task", "role": "manager", "on_reject": "rejected", "next": "approved"},
        "approved": {"type": "end", "outcome": "approved"},
        "rejected": {"type": "end", "outcome": "rejected"},
    },
}


@pytest.fixture
def client():
    from app.main import app
    with TestClient(app) as c:
        register_definition(REVIEW)
        yield c


def start(client, **variables):
    r = client.post("/instances", json={"process": "review", "variables": variables})
    assert r.status_code == 201
    return r.json()


def open_task(client, role="manager"):
    tasks = client.get("/tasks", params={"role": role}).json()
    assert len(tasks) == 1
    return tasks[0]


def events(client, iid):
    return [(h["event_type"], h["node_id"]) for h in client.get(f"/instances/{iid}/history").json()]


def q(sql, **p):
    with engine.connect() as c:
        return c.execute(text(sql), p).scalar()


def test_start_opens_a_task_and_waits(client):
    inst = start(client, amount=10)
    assert inst["status"] == "running"
    assert inst["node_states"] == {"start": "done", "review": "waiting"}
    task = open_task(client)
    assert (task["instance_id"], task["node_id"], task["role"], task["status"], task["escalation_level"]) == (
        inst["id"], "review", "manager", "open", 0)
    assert events(client, inst["id"]) == [
        ("instance_started", None), ("node_done", "start"), ("task_opened", "review")]


def test_approve_path(client):
    inst = start(client, amount=10)
    task = open_task(client)
    r = client.post(f"/tasks/{task['id']}/complete", json={
        "decision": "approve", "actor": "alice", "comment": "fine", "variables": {"score": 7, "amount": 11}})
    assert r.status_code == 200
    done = r.json()
    assert (done["status"], done["decision"], done["decided_by"], done["comment"]) == (
        "completed", "approve", "alice", "fine")
    assert done["completed_at"] is not None

    got = client.get(f"/instances/{inst['id']}").json()
    assert got["status"] == "approved"
    assert got["node_states"] == {"start": "done", "review": "done", "approved": "done"}
    # shallow merge: new key added, existing key overwritten, engine decision key written
    assert got["variables"] == {"amount": 11, "score": 7, "review_decision": "approve"}

    hist = client.get(f"/instances/{inst['id']}/history").json()
    assert [(h["event_type"], h["node_id"], h["actor"]) for h in hist] == [
        ("instance_started", None, "engine"), ("node_done", "start", "engine"),
        ("task_opened", "review", "engine"), ("task_completed", "review", "alice"),
        ("node_done", "review", "engine"), ("node_done", "approved", "engine"),
        ("instance_finished", None, "engine"),
    ]
    tc = hist[3]["details"]
    assert tc["decision"] == "approve" and tc["comment"] == "fine" and tc["variables"] == {"score": 7, "amount": 11}
    assert client.get("/tasks").json() == []  # no open tasks left


def test_reject_path_records_reason(client):
    inst = start(client)
    task = open_task(client)
    r = client.post(f"/tasks/{task['id']}/complete", json={
        "decision": "reject", "actor": "bob", "comment": "income too low"})
    assert r.status_code == 200
    got = client.get(f"/instances/{inst['id']}").json()
    assert got["status"] == "rejected"
    assert got["outcome_reason"] == "income too low"
    assert got["completed_at"] is not None
    assert got["node_states"] == {"start": "done", "review": "done", "rejected": "done"}
    assert got["variables"] == {"review_decision": "reject"}
    assert events(client, inst["id"])[-3:] == [
        ("node_done", "review"), ("node_done", "rejected"), ("instance_finished", None)]
    last = client.get(f"/instances/{inst['id']}/history").json()[-1]
    assert last["details"] == {"status": "rejected", "reason": "income too low"}


@pytest.mark.parametrize("comment", [None, "", "   "])
def test_reject_without_comment_is_422_and_changes_nothing(client, comment):
    inst = start(client)
    task = open_task(client)
    body = {"decision": "reject", "actor": "bob"}
    if comment is not None:
        body["comment"] = comment
    assert client.post(f"/tasks/{task['id']}/complete", json=body).status_code == 422
    assert client.get(f"/instances/{inst['id']}").json()["status"] == "running"
    assert open_task(client)["id"] == task["id"]


@pytest.mark.parametrize("body", [
    {}, {"decision": "maybe", "actor": "a"}, {"decision": "approve"}, {"decision": "approve", "actor": ""},
    {"decision": "approve", "actor": "a", "variables": [1]},
])
def test_bad_completion_body_is_422(client, body):
    start(client)
    assert client.post(f"/tasks/{open_task(client)['id']}/complete", json=body).status_code == 422


def test_double_complete_is_409_and_changes_nothing(client):
    inst = start(client)
    task = open_task(client)
    url = f"/tasks/{task['id']}/complete"
    assert client.post(url, json={"decision": "approve", "actor": "alice"}).status_code == 200
    before = (client.get(f"/instances/{inst['id']}").json(), client.get(f"/instances/{inst['id']}/history").json())
    r = client.post(url, json={"decision": "reject", "actor": "mallory", "comment": "late"})
    assert r.status_code == 409
    after = (client.get(f"/instances/{inst['id']}").json(), client.get(f"/instances/{inst['id']}/history").json())
    assert before == after
    done = client.get("/tasks", params={"status": "completed"}).json()[0]
    assert (done["decision"], done["decided_by"]) == ("approve", "alice")


def test_complete_unknown_task_is_404(client):
    r = client.post("/tasks/99999/complete", json={"decision": "approve", "actor": "a"})
    assert r.status_code == 404


def test_task_of_finished_instance_cannot_be_completed(client):
    start(client)
    first = open_task(client)
    client.post(f"/tasks/{first['id']}/complete", json={"decision": "reject", "actor": "a", "comment": "no"})
    assert client.post(f"/tasks/{first['id']}/complete", json={"decision": "approve", "actor": "a"}).status_code == 409


def test_list_filters(client):
    a, b = start(client), start(client)
    assert len(client.get("/tasks").json()) == 2
    assert len(client.get("/tasks", params={"role": "manager", "status": "open"}).json()) == 2
    assert client.get("/tasks", params={"role": "committee"}).json() == []
    first = client.get("/tasks").json()[0]
    client.post(f"/tasks/{first['id']}/complete", json={"decision": "approve", "actor": "a"})
    assert len(client.get("/tasks").json()) == 1
    assert [t["id"] for t in client.get("/tasks", params={"status": "completed"}).json()] == [first["id"]]
    assert client.get("/tasks", params={"status": "bogus"}).status_code == 422
    assert a["id"] != b["id"]


def test_reject_cancels_sibling_tasks_and_pending_work_items(client):
    # Real parallel branches arrive in Step 7. Here we plant what a sibling branch would
    # leave behind (an open task, a pending and a claimed work item) and check the cleanup.
    inst = start(client)
    iid = inst["id"]
    with engine.begin() as c:
        c.execute(text("INSERT INTO human_tasks (instance_id, node_id, role) VALUES (:i, 'sibling', 'reviewer')"), {"i": iid})
        c.execute(text("INSERT INTO work_items (instance_id, node_id, kind, attempt, due_at) "
                       "VALUES (:i, 'sibling', 'timer', 1, now() + interval '1 hour')"), {"i": iid})
        c.execute(text("INSERT INTO work_items (instance_id, node_id, kind, attempt, due_at, state) "
                       "VALUES (:i, 'svc', 'run', 1, now(), 'claimed')"), {"i": iid})
        c.execute(text("UPDATE instances SET node_states = node_states || '{\"sibling\": \"waiting\"}' WHERE id = :i"), {"i": iid})
    task = open_task(client, "manager")
    assert client.post(f"/tasks/{task['id']}/complete",
                       json={"decision": "reject", "actor": "a", "comment": "nope"}).status_code == 200

    assert q("SELECT status FROM human_tasks WHERE node_id='sibling'") == "cancelled"
    assert q("SELECT completed_at IS NOT NULL FROM human_tasks WHERE node_id='sibling'")
    assert q("SELECT state FROM work_items WHERE node_id='sibling'") == "cancelled"
    assert q("SELECT state FROM work_items WHERE node_id='svc'") == "claimed"  # in flight: left to its worker
    got = client.get(f"/instances/{iid}").json()
    assert got["node_states"]["sibling"] == "cancelled"
    types = [e[0] for e in events(client, iid)]
    assert "task_cancelled" in types and "work_item_cancelled" in types
    assert types[-1] == "instance_finished"


def test_two_simultaneous_completions_exactly_one_wins(client):
    inst = start(client)
    task = open_task(client)
    barrier = threading.Barrier(2)
    outcomes = []

    def attempt(actor):
        barrier.wait()
        try:
            engine_service.complete_task(task["id"], "approve", actor, None, {})
            outcomes.append("ok")
        except engine_service.TaskNotOpen:
            outcomes.append("409")

    threads = [threading.Thread(target=attempt, args=(n,)) for n in ("a", "b")]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(outcomes) == ["409", "ok"]
    types = [e[0] for e in events(client, inst["id"])]
    assert types.count("task_completed") == 1 and types.count("instance_finished") == 1
