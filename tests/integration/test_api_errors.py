"""Every endpoint: which status code for which mistake, and that a refused request changes nothing."""
import json
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import DataError, OperationalError

from app.services import engine_service
from app.services.definition_loader import register_definition
from tests.integration.helpers import q, rows

REVIEW = {
    "name": "review", "version": 1, "start": "start",
    "nodes": {
        "start": {"type": "start", "next": "review"},
        "review": {"type": "human_task", "role": "manager", "on_reject": "rejected", "next": "approved"},
        "approved": {"type": "end", "outcome": "approved"},
        "rejected": {"type": "end", "outcome": "rejected"},
    },
}
JSON = {"content-type": "application/json"}


@pytest.fixture
def client():
    from app.main import app
    with TestClient(app, raise_server_exceptions=False) as c:
        register_definition(REVIEW)
        yield c


def raw(client, method, url, body):
    """Send exactly this text as the JSON body (so NaN and NUL can be sent at all)."""
    return client.request(method, url, content=body if isinstance(body, str) else json.dumps(body), headers=JSON)


def state():
    return (q("SELECT count(*) FROM instances"), q("SELECT count(*) FROM history"),
            rows("SELECT id, status FROM human_tasks ORDER BY id"), q("SELECT count(*) FROM work_items"))


def started(client):
    r = client.post("/instances", json={"process": "review"})
    assert r.status_code == 201
    return r.json()["id"], client.get("/tasks").json()[-1]["id"]


# ---- POST /instances ---------------------------------------------------------------

@pytest.mark.parametrize("body,expected", [
    ({"process": "review"}, 201),
    ({"process": "nope"}, 404),
    ({"process": "review", "version": 9}, 404),
    ({"process": "review", "version": 99999999999}, 422),   # beyond a database integer
    ({"process": "review", "version": 0}, 422),
    ({"process": "review", "version": "x"}, 422),
    ({"process": "review", "version": 1.5}, 422),
    ({"process": ""}, 422),
    ({}, 422),
    ({"process": 5}, 422),
    ({"process": "review", "variables": [1]}, 422),
    ({"process": "review", "variables": {"k": "a\u0000b"}}, 422),
    ({"process": "re\u0000view"}, 422),
    ('{"process":"review","variables":{"k":NaN}}', 422),
    ('{"process":"review","variables":{"k":Infinity}}', 422),
    ('{not json', 422),
    ('[]', 422),
])
def test_start_instance_status_codes(client, body, expected):
    before = state()
    r = raw(client, "POST", "/instances", body)
    assert r.status_code == expected, r.text
    if expected != 201:
        assert state() == before  # a refused start stores nothing
        assert r.headers["content-type"] == "application/json"


def test_a_value_the_database_refuses_is_a_clean_422_that_does_not_echo_it(client):
    # Plain types let a NUL character through validation; Postgres refuses it and the
    # DataError handler turns that into a 422 (the transaction was rolled back).
    r = raw(client, "POST", "/instances", {"process": "review", "variables": {"k": "a\u0000b"}})
    assert r.status_code == 422
    assert r.json() == {"detail": "a value was rejected by the database"}
    assert "a\\u0000b" not in r.text and "a\x00b" not in r.text  # the offending VALUE is not echoed back


def test_a_malformed_body_is_a_422_with_location_message_and_type_only(client):
    r = raw(client, "POST", "/instances", {"process": ""})
    assert r.status_code == 422
    assert set(r.json()["detail"][0]) == {"loc", "msg", "type"}  # FastAPI's `input` is not echoed


def test_a_big_but_valid_variable_set_is_fine(client):
    big = {f"k{i}": "x" * 100 for i in range(500)}
    assert raw(client, "POST", "/instances", {"process": "review", "variables": big}).status_code == 201


# ---- GET -------------------------------------------------------------------------------

@pytest.mark.parametrize("url,expected", [
    (f"/instances/{uuid.uuid4()}", 404),
    (f"/instances/{uuid.uuid4()}/history", 404),
    ("/instances/not-a-uuid", 422),
    ("/instances/1", 422),
    ("/instances/", 405),  # that path exists, for POST only
    ("/tasks?status=bogus", 422),
    ("/tasks?status=", 422),
    ("/tasks?role=%00", 422),
    ("/tasks?role=nobody", 200),
    ("/tasks?role=", 200),
    ("/tasks?status=cancelled", 200),
    ("/nope", 404),
    ("/health", 200),
])
def test_get_status_codes(client, url, expected):
    assert client.get(url).status_code == expected


def test_wrong_method_is_405(client):
    assert client.put("/instances").status_code == 405
    assert client.delete("/tasks/1/complete").status_code == 405
    assert client.get("/tasks/1/complete").status_code == 405


# ---- POST /tasks/{id}/complete -----------------------------------------------------------

@pytest.mark.parametrize("task_id,expected", [
    ("999999", 404), ("0", 404), ("-3", 404), ("abc", 422), ("1.5", 422),
    ("99999999999999999999", 422),     # beyond a database bigint: the database refuses it, handled as 422
])
def test_complete_with_bad_task_ids(client, task_id, expected):
    r = client.post(f"/tasks/{task_id}/complete", json={"decision": "approve", "actor": "a"})
    assert r.status_code == expected


@pytest.mark.parametrize("body", [
    {}, {"decision": "approve"}, {"actor": "a"}, {"decision": "maybe", "actor": "a"}, {"decision": "APPROVE", "actor": "a"},
    {"decision": "approve", "actor": ""}, {"decision": "approve", "actor": 5},
    {"decision": "approve", "actor": "a", "variables": [1]}, {"decision": "approve", "actor": "a", "variables": "x"},
    {"decision": "approve", "actor": "a", "comment": 5},
    {"decision": "reject", "actor": "a"}, {"decision": "reject", "actor": "a", "comment": ""},
    {"decision": "reject", "actor": "a", "comment": "   "}, {"decision": "reject", "actor": "a", "comment": None},
    {"decision": "approve", "actor": "a\u0000"}, {"decision": "reject", "actor": "a", "comment": "x\u0000"},
    {"decision": "approve", "actor": "a", "variables": {"k": "\u0000"}},
    '{"decision":"approve","actor":"a","variables":{"k":NaN}}', '{bad', 'null', '"approve"',
])
def test_complete_with_bad_bodies_is_422_and_changes_nothing(client, body):
    _, task_id = started(client)
    before = state()
    assert raw(client, "POST", f"/tasks/{task_id}/complete", body).status_code == 422
    assert state() == before
    assert client.post(f"/tasks/{task_id}/complete", json={"decision": "approve", "actor": "a"}).status_code == 200  # still open


def test_extra_fields_in_the_body_are_ignored(client):
    _, task_id = started(client)
    r = client.post(f"/tasks/{task_id}/complete", json={"decision": "approve", "actor": "a", "surprise": 1})
    assert r.status_code == 200


# ---- 409: tasks that are not open -----------------------------------------------------------

def test_completing_twice_is_409_for_approve_and_for_reject(client):
    _, t1 = started(client)
    _, t2 = started(client)
    assert client.post(f"/tasks/{t1}/complete", json={"decision": "approve", "actor": "a"}).status_code == 200
    assert client.post(f"/tasks/{t2}/complete", json={"decision": "reject", "actor": "a", "comment": "no"}).status_code == 200
    for t, decision in ((t1, "approve"), (t1, "reject"), (t2, "approve"), (t2, "reject")):
        before = state()
        r = client.post(f"/tasks/{t}/complete", json={"decision": decision, "actor": "b", "comment": "again"})
        assert r.status_code == 409 and "not open" in r.json()["detail"]
        assert state() == before


def test_a_409_beats_nothing_but_a_422_comes_first(client):
    _, t = started(client)
    client.post(f"/tasks/{t}/complete", json={"decision": "approve", "actor": "a"})
    # A malformed body is refused as 422 even for a task that is no longer open.
    assert client.post(f"/tasks/{t}/complete", json={"decision": "reject", "actor": "a"}).status_code == 422


def test_task_of_an_instance_that_ended_by_other_means_is_409(client):
    # Cancel the task the way a finishing instance does, then try to complete it.
    iid, t = started(client)
    with __import__("app.database", fromlist=["x"]).engine.begin() as c:
        c.execute(__import__("sqlalchemy").text("UPDATE human_tasks SET status='cancelled' WHERE id=:t"), {"t": t})
        c.execute(__import__("sqlalchemy").text("UPDATE instances SET status='rejected' WHERE id=:i"), {"i": iid})
    r = client.post(f"/tasks/{t}/complete", json={"decision": "approve", "actor": "a"})
    assert r.status_code == 409 and "cancelled" in r.json()["detail"]


# ---- POST /definitions -----------------------------------------------------------------------

def test_definition_status_codes(client):
    ok = {"name": "d", "version": 1, "start": "s", "nodes": {"s": {"type": "start", "next": "e"}, "e": {"type": "end", "outcome": "approved"}}}
    assert client.post("/definitions", json=ok).status_code == 201
    assert client.post("/definitions", json=ok).status_code == 200
    assert client.post("/definitions", json={**ok, "nodes": {**ok["nodes"], "e": {"type": "end", "outcome": "rejected"}}}).status_code == 409
    assert client.post("/definitions", json={**ok, "name": "n2", "version": 99999999999}).status_code == 422
    assert raw(client, "POST", "/definitions", {**ok, "name": "x\u0000"}).status_code == 422
    assert client.post("/definitions", json={"name": "d"}).status_code == 422
    assert client.post("/definitions", json=[]).status_code == 422
    assert raw(client, "POST", "/definitions", "{bad").status_code == 422
    assert q("SELECT count(*) FROM process_definitions WHERE name IN ('d','n2','x')") == 1


# ---- database trouble ---------------------------------------------------------------------------

def test_database_unavailable_is_503_not_a_traceback(client, monkeypatch):
    def boom(*a, **k):
        raise OperationalError("SELECT 1", {}, Exception("server closed the connection unexpectedly"))

    monkeypatch.setattr(engine_service, "get_instance", boom)
    r = client.get(f"/instances/{uuid.uuid4()}")
    assert r.status_code == 503 and r.json() == {"detail": "database unavailable, please retry"}
    assert "closed the connection" not in r.text  # no internals leaked


def test_a_value_the_database_refuses_is_422_not_500(client, monkeypatch):
    def boom(*a, **k):
        raise DataError("INSERT", {}, Exception("invalid input"))

    monkeypatch.setattr(engine_service, "start_instance", boom)
    assert client.post("/instances", json={"process": "review"}).status_code == 422
