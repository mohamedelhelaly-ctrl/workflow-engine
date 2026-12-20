"""Deploying loan_request v2 while v1 instances are still running."""
import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.handlers.service_call import ServiceCallHandler
from tests.integration.helpers import WorkerThread, q, rows, wait_for

DEFINITIONS = Path(__file__).resolve().parents[2] / "definitions"
AMOUNT = 750_000  # v1: no committee (limit 1,000,000). v2: committee (limit 500,000).


@pytest.fixture
def world(stub, tmp_path, monkeypatch):
    """A running system that only knows loan_request v1 at startup; v2 is deployed later via the API."""
    state, url = stub
    original = ServiceCallHandler.build_request

    def build_request(self, *args, **kwargs):
        request = original(self, *args, **kwargs)
        request.url = url
        return request

    monkeypatch.setattr(ServiceCallHandler, "build_request", build_request)
    shutil.copy(DEFINITIONS / "loan_request.json", tmp_path / "loan_request.json")
    monkeypatch.setattr("app.main.DEFINITIONS_DIR", tmp_path)
    from app.main import app
    with TestClient(app) as client, WorkerThread():
        yield client


V2 = json.loads((DEFINITIONS / "loan_request_v2.json").read_text())


def start(client, version=None, amount=AMOUNT):
    body = {"process": "loan_request", "variables": {"amount": amount}}
    if version is not None:
        body["version"] = version
    r = client.post("/instances", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def get(client, iid):
    return client.get(f"/instances/{iid}").json()


def task(client, role):
    ts = client.get("/tasks", params={"role": role}).json()
    assert len(ts) == 1
    return ts[0]


def complete(client, task_, **kw):
    r = client.post(f"/tasks/{task_['id']}/complete", json={"decision": "approve", "actor": "a", **kw})
    assert r.status_code == 200, r.text


def tasks_of(client, iid, role):
    return [t for t in client.get("/tasks", params={"role": role}).json() if t["instance_id"] == iid]


def test_old_instance_keeps_running_on_v1_while_new_ones_use_v2(world):
    client = world
    old = start(client)
    assert old["process_version"] == 1

    # Deploy v2 while the v1 instance is waiting for its manager.
    r = client.post("/definitions", json=V2)
    assert r.status_code == 201 and r.json() == {"name": "loan_request", "version": 2, "created": True}
    assert rows("SELECT version FROM process_definitions ORDER BY version") == [(1,), (2,)]

    new = start(client)  # no version given: the latest
    assert new["process_version"] == 2
    assert get(client, old["id"])["process_version"] == 1  # pinned, unchanged by the deployment

    # Both are now in flight at the same time. Drive each one through the whole process.
    for inst in (old, new):
        iid = inst["id"]
        complete(client, tasks_of(client, iid, "manager")[0])
        wait_for(lambda: get(client, iid)["node_states"].get("credit_check") == "done")  # worker, pinned version
        complete(client, tasks_of(client, iid, "reviewer")[0])

    # v1: 750,000 <= 1,000,000 -> approved straight away.
    v1 = get(client, old["id"])
    assert v1["status"] == "approved" and "committee_approval" not in v1["node_states"]
    assert v1["process_version"] == 1

    # v2: 750,000 > 500,000 -> the committee must decide.
    v2 = get(client, new["id"])
    assert v2["status"] == "running" and v2["node_states"]["committee_approval"] == "waiting"
    assert v2["process_version"] == 2
    complete(client, tasks_of(client, new["id"], "committee")[0])
    v2 = get(client, new["id"])
    assert v2["status"] == "approved" and v2["process_version"] == 2

    # The history says which version each instance ran on and why the gateway chose what it did.
    for inst, limit, version in ((old, "amount > 1000000", 1), (new, "amount > 500000", 2)):
        events = client.get(f"/instances/{inst['id']}/history").json()
        assert events[0]["details"]["version"] == version
        gw = next(h for h in events if h["event_type"] == "gateway_chose")
        assert gw["details"]["evaluated"][0]["when"] == limit


def test_v1_can_still_be_started_explicitly_after_v2_is_deployed(world):
    client = world
    assert client.post("/definitions", json=V2).status_code == 201
    assert start(client)["process_version"] == 2
    assert start(client, version=1)["process_version"] == 1
    assert start(client, version=2)["process_version"] == 2
    r = client.post("/instances", json={"process": "loan_request", "version": 3, "variables": {}})
    assert r.status_code == 404


def test_deployed_versions_are_immutable(world):
    client = world
    assert client.post("/definitions", json=V2).status_code == 201
    assert client.post("/definitions", json=V2).status_code == 200  # same content again: fine
    changed = json.loads(json.dumps(V2))
    changed["nodes"]["amount_gateway"]["branches"][0]["when"] = "amount > 1"
    r = client.post("/definitions", json=changed)
    assert r.status_code == 409 and "bump the version" in r.json()["detail"]
    stored = q("SELECT body->'nodes'->'amount_gateway'->'branches'->0->>'when' FROM process_definitions WHERE version = 2")
    assert stored == "amount > 500000"  # untouched
    v1 = q("SELECT body->'nodes'->'amount_gateway'->'branches'->0->>'when' FROM process_definitions WHERE version = 1")
    assert v1 == "amount > 1000000"


def test_all_shipped_definitions_load_at_startup(monkeypatch):
    from app.main import app
    with TestClient(app):
        pass
    assert rows("SELECT name, version FROM process_definitions ORDER BY name, version") == [
        ("expense_refund", 1), ("loan_request", 1), ("loan_request", 2)]
    with TestClient(app):  # restart: nothing duplicated, nothing changed
        pass
    assert q("SELECT count(*) FROM process_definitions") == 3
