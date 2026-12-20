"""definitions/expense_refund.json: a second process using the node types differently.

Compared with the loan: no parallel branches or join, the gateway comes FIRST and uses
`and` with a boolean, two paths converge on the same service_call, the service_call allows
5 attempts (the loan: 3), and a `timer` node is a cooling-off delay before approval.

Only two fields of the shipped file are changed for the tests: the credit-stub URL (the
file names the compose host) and the cooling-off (10m -> 2s). A check proves nothing else differs.
"""
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from tests.integration.helpers import WorkerThread, q, rows, trace_of, wait_for

SHIPPED = Path(__file__).resolve().parents[2] / "definitions" / "expense_refund.json"
COOLING_OFF = 2  # seconds, in the tests

GATEWAY_AUTO = [("instance_started", None, "engine"), ("node_done", "start", "engine"),
                ("gateway_chose", "size_gateway", "engine"), ("node_done", "size_gateway", "engine")]
GATEWAY_REVIEW = GATEWAY_AUTO + [
    ("task_opened", "line_manager_review", "engine"), ("timer_scheduled", "line_manager_review", "engine")]
RISK_OK_THEN_COOLING_OFF = [
    ("service_succeeded", "risk_check", "engine"), ("node_done", "risk_check", "engine"),
    ("timer_scheduled", "cooling_off", "engine"), ("timer_fired", "cooling_off", "engine"),
    ("node_done", "cooling_off", "engine"), ("node_done", "approved", "engine"),
    ("instance_finished", None, "engine")]


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(config, "RETRY_INITIAL_SECONDS", 1)


@pytest.fixture
def refund(stub, tmp_path, monkeypatch):
    state, url = stub
    shipped = json.loads(SHIPPED.read_text())
    test_copy = json.loads(SHIPPED.read_text())
    test_copy["nodes"]["risk_check"]["url"] = url
    test_copy["nodes"]["cooling_off"]["duration"] = f"{COOLING_OFF}s"
    # Nothing but those two fields may differ from what ships.
    assert shipped["nodes"]["risk_check"]["url"] == "http://credit-stub:8001/score"
    assert shipped["nodes"]["cooling_off"]["duration"] == "10m"
    for path, node in (("risk_check", "url"), ("cooling_off", "duration")):
        shipped["nodes"][path][node] = test_copy["nodes"][path][node]
    assert shipped == test_copy

    (tmp_path / "expense_refund.json").write_text(json.dumps(test_copy))
    monkeypatch.setattr("app.main.DEFINITIONS_DIR", tmp_path)
    from app.main import app
    with TestClient(app) as client, WorkerThread():
        client.stub = state
        yield client


def start(client, amount, receipt_attached=True):
    r = client.post("/instances", json={"process": "expense_refund",
                                        "variables": {"amount": amount, "receipt_attached": receipt_attached}})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def get(client, iid):
    return client.get(f"/instances/{iid}").json()


def history(client, iid):
    return client.get(f"/instances/{iid}/history").json()


def open_task(client, role):
    tasks = client.get("/tasks", params={"role": role}).json()
    assert len(tasks) == 1
    return tasks[0]


def complete(client, role, decision="approve", actor="mia", comment=None):
    body = {"decision": decision, "actor": actor, **({"comment": comment} if comment else {})}
    r = client.post(f"/tasks/{open_task(client, role)['id']}/complete", json=body)
    assert r.status_code == 200, r.text


def finished(client, iid, status="approved"):
    wait_for(lambda: get(client, iid)["status"] == status, timeout=30)
    return get(client, iid)


# ---- the two ways through ----------------------------------------------------------

@pytest.mark.parametrize("amount", [10, 50])  # 50 is the boundary: still automatic
def test_small_claim_with_receipt_needs_no_human(refund, amount):
    iid = start(refund, amount)
    assert get(refund, iid)["status"] == "running"
    assert refund.get("/tasks").json() == []  # nobody has to do anything

    done = finished(refund, iid)
    assert done["outcome_reason"] == "reached end node 'approved'"
    assert done["node_states"] == {"start": "done", "size_gateway": "done", "risk_check": "done",
                                   "cooling_off": "done", "approved": "done"}
    assert "line_manager_review" not in done["node_states"]  # the untaken branch is never touched
    assert 500 <= done["variables"]["credit_score"] < 800
    assert trace_of(iid) == (
        GATEWAY_AUTO + [("service_call_scheduled", "risk_check", "engine")] + RISK_OK_THEN_COOLING_OFF)
    gw = next(h for h in history(refund, iid) if h["event_type"] == "gateway_chose")
    assert gw["details"] == {"evaluated": [{"when": "amount <= 50 and receipt_attached", "result": True}],
                             "chosen": "amount <= 50 and receipt_attached", "next": "risk_check"}


@pytest.mark.parametrize("amount,receipt", [(51, True), (500, True), (10, False)])
def test_other_claims_go_to_the_line_manager_first(refund, amount, receipt):
    iid = start(refund, amount, receipt)
    mid = get(refund, iid)
    assert mid["status"] == "running" and mid["node_states"]["line_manager_review"] == "waiting"
    assert "risk_check" not in mid["node_states"]  # no external call before a human agrees
    assert refund.stub.calls == []

    complete(refund, "line_manager", actor="mia")
    done = finished(refund, iid)
    assert done["variables"]["line_manager_review_decision"] == "approve"
    assert trace_of(iid) == (
        GATEWAY_REVIEW + [
            ("task_completed", "line_manager_review", "mia"), ("work_item_cancelled", "line_manager_review", "engine"),
            ("node_done", "line_manager_review", "engine"), ("service_call_scheduled", "risk_check", "engine")]
        + RISK_OK_THEN_COOLING_OFF)
    gw = next(h for h in history(refund, iid) if h["event_type"] == "gateway_chose")
    assert gw["details"]["chosen"] == "default" and gw["details"]["next"] == "line_manager_review"


def test_the_cooling_off_really_delays_the_approval(refund):
    iid = start(refund, 10)
    wait_for(lambda: get(refund, iid)["node_states"].get("cooling_off") == "waiting", timeout=15)
    waited_from = time.monotonic()
    assert get(refund, iid)["status"] == "running"
    finished(refund, iid)
    assert time.monotonic() - waited_from >= COOLING_OFF - 0.3
    due = q("SELECT extract(epoch FROM due_at - created_at) FROM work_items WHERE instance_id=:i AND node_id='cooling_off'", i=iid)
    assert float(due) == COOLING_OFF


# ---- rejections ---------------------------------------------------------------------

def test_manager_rejection_ends_the_claim_before_any_service_call_or_cooling_off(refund):
    iid = start(refund, 200)
    complete(refund, "line_manager", "reject", actor="mia", comment="not a business expense")
    got = get(refund, iid)
    assert got["status"] == "rejected" and got["outcome_reason"] == "not a business expense"
    assert got["node_states"] == {"start": "done", "size_gateway": "done", "line_manager_review": "done", "rejected": "done"}
    assert refund.stub.calls == [] and rows("SELECT 1 FROM work_items WHERE instance_id=:i AND node_id='cooling_off'", i=iid) == []
    assert trace_of(iid) == GATEWAY_REVIEW + [
        ("task_completed", "line_manager_review", "mia"), ("work_item_cancelled", "line_manager_review", "engine"),
        ("node_done", "line_manager_review", "engine"), ("node_done", "rejected", "engine"),
        ("instance_finished", None, "engine")]


# ---- the retry policy that differs from the loan ----------------------------------------

def test_risk_check_survives_three_failures_because_it_allows_five_attempts(refund):
    refund.stub.reset(fail_first_n=3)  # the loan would have given up here (3 attempts)
    iid = start(refund, 10)
    done = finished(refund, iid)
    assert done["status"] == "approved"
    assert [(c["key"], c["status"]) for c in refund.stub.calls] == [
        (f"{iid}:risk_check:1", 500), (f"{iid}:risk_check:2", 500), (f"{iid}:risk_check:3", 500),
        (f"{iid}:risk_check:4", 200)]
    retries = [h["details"] for h in history(refund, iid) if h["event_type"] == "retry_scheduled"]
    assert [(d["attempt"], d["backoff_seconds"]) for d in retries] == [(2, 1), (3, 2), (4, 4)]
    failed = [h["details"] for h in history(refund, iid) if h["event_type"] == "service_failed"]
    assert all(d["max_attempts"] == 5 for d in failed)


# ---- escalation and bad input -----------------------------------------------------------

def test_unanswered_review_escalates_to_the_finance_director(refund, monkeypatch):
    monkeypatch.setattr(config, "ESCALATION_SECONDS", 2)  # instead of 48h
    iid = start(refund, 500)
    wait_for(lambda: refund.get("/tasks", params={"role": "finance_director"}).json(), timeout=15)
    assert refund.get("/tasks", params={"role": "line_manager"}).json() == []
    complete(refund, "finance_director", actor="dora")
    finished(refund, iid)
    events = [t[0] for t in trace_of(iid)]
    assert events.count("task_escalated") == 1
    assert next(t for t in trace_of(iid) if t[0] == "task_completed")[2] == "dora"


@pytest.mark.parametrize("variables", [{}, {"amount": 10}, {"receipt_attached": True}, {"amount": "ten", "receipt_attached": True}])
def test_bad_claim_data_is_rejected_at_start_and_nothing_is_stored(refund, variables):
    r = refund.post("/instances", json={"process": "expense_refund", "variables": variables})
    assert r.status_code == 422 and "size_gateway" in r.json()["detail"]
    assert q("SELECT count(*) FROM instances") == 0 and q("SELECT count(*) FROM work_items") == 0
