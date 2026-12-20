import copy
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from app.config import DATABASE_URL
from app.crud import instances as instances_crud
from app.database import engine, transaction
from app.services import engine_service
from app.services.definition_loader import register_definition

# Temporary test process: start -> end
TINY = {
    "name": "tiny", "version": 1, "start": "s",
    "nodes": {"s": {"type": "start", "next": "e"}, "e": {"type": "end", "outcome": "approved"}},
}


@pytest.fixture
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c


def scalar(sql):
    with engine.connect() as c:
        return c.execute(text(sql)).scalar()


def test_tiny_process_finishes_with_correct_history(client):
    register_definition(TINY)
    r = client.post("/instances", json={"process": "tiny", "variables": {"amount": 5}})
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "approved"
    assert body["node_states"] == {"s": "done", "e": "done"}
    assert body["variables"] == {"amount": 5}
    assert body["process_name"] == "tiny" and body["process_version"] == 1
    assert body["outcome_reason"] == "reached end node 'e'"
    assert body["completed_at"] is not None

    got = client.get(f"/instances/{body['id']}").json()
    assert got == body

    hist = client.get(f"/instances/{body['id']}/history").json()
    assert [(h["event_type"], h["node_id"]) for h in hist] == [
        ("instance_started", None), ("node_done", "s"), ("node_done", "e"), ("instance_finished", None),
    ]
    assert [h["id"] for h in hist] == sorted(h["id"] for h in hist)
    assert hist[0]["details"] == {"process": "tiny", "version": 1, "variables": {"amount": 5}}
    assert hist[-1]["details"] == {"status": "approved", "reason": "reached end node 'e'"}
    assert all(h["actor"] == "engine" for h in hist)


def test_latest_version_by_default_and_explicit_version_pinned(client):
    register_definition(TINY)
    v2 = copy.deepcopy(TINY)
    v2["version"] = 2
    v2["nodes"]["e"]["outcome"] = "rejected"
    register_definition(v2)
    assert client.post("/instances", json={"process": "tiny"}).json()["process_version"] == 2
    r = client.post("/instances", json={"process": "tiny", "version": 1}).json()
    assert r["process_version"] == 1 and r["status"] == "approved"


def test_unknown_process_and_version_are_404(client):
    register_definition(TINY)
    assert client.post("/instances", json={"process": "nope"}).status_code == 404
    assert client.post("/instances", json={"process": "tiny", "version": 9}).status_code == 404
    assert scalar("SELECT count(*) FROM instances") == 0


@pytest.mark.parametrize("body", [
    {}, {"process": ""}, {"process": "tiny", "variables": [1]}, {"process": "tiny", "version": 0},
    {"process": "tiny", "version": "x"},
])
def test_bad_start_body_is_422(client, body):
    assert client.post("/instances", json=body).status_code == 422


def test_get_unknown_instance_404_and_bad_uuid_422(client):
    missing = uuid.uuid4()
    assert client.get(f"/instances/{missing}").status_code == 404
    assert client.get(f"/instances/{missing}/history").status_code == 404
    assert client.get("/instances/not-a-uuid").status_code == 422


def test_failure_mid_activation_rolls_everything_back(monkeypatch):
    # A handler that blows up AFTER the instance row, the instance_started event and the
    # start node were written in the transaction: everything must roll back.
    from app.handlers import registry
    from app.handlers.base import Handler

    class Exploding(Handler):
        def run(self, ctx):
            raise RuntimeError("boom")

    monkeypatch.setitem(registry.HANDLERS, "end", Exploding())
    register_definition(TINY)
    with pytest.raises(RuntimeError, match="boom"):
        engine_service.start_instance("tiny", {})
    assert scalar("SELECT count(*) FROM instances") == 0
    assert scalar("SELECT count(*) FROM history") == 0


def test_node_type_without_handler_is_a_clear_error(monkeypatch):
    from app.handlers import registry
    monkeypatch.delitem(registry.HANDLERS, "end")
    register_definition(TINY)
    with pytest.raises(registry.UnsupportedNodeType, match="no handler registered for node type 'end'"):
        engine_service.start_instance("tiny", {})
    assert scalar("SELECT count(*) FROM instances") == 0


def test_get_for_update_takes_the_row_lock():
    register_definition(TINY)
    inst = engine_service.start_instance("tiny", {})
    other = create_engine(DATABASE_URL)
    with transaction() as s1:
        assert instances_crud.get_for_update(s1, inst.id) is not None
        with other.connect() as c2:
            with pytest.raises(OperationalError, match="could not obtain lock"):
                c2.execute(
                    text("SELECT id FROM instances WHERE id = :i FOR UPDATE NOWAIT"), {"i": inst.id}
                )
    with other.connect() as c2:  # lock released after the first transaction ended
        assert c2.execute(
            text("SELECT id FROM instances WHERE id = :i FOR UPDATE NOWAIT"), {"i": inst.id}
        ).first()
    other.dispose()
