"""The shipped definitions/loan_request.json (v1), run end to end through the HTTP API.

Nothing is faked except where the credit service lives: the definition points at the
compose host name, so the tests re-point it at a real credit-stub on a local port.
Real worker thread, real short durations.
"""
import time

import pytest
from fastapi.testclient import TestClient

from app import config
from app.handlers.service_call import ServiceCallHandler
from tests.integration.helpers import WorkerThread, q, wait_for

COMPOSE_CREDIT_URL = "http://credit-stub:8001/score"


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(config, "RETRY_INITIAL_SECONDS", 1)  # definition says 2s: waits become 1s, 2s


@pytest.fixture
def loan(stub, monkeypatch):
    state, url = stub
    original = ServiceCallHandler.build_request

    def build_request(self, *args, **kwargs):
        request = original(self, *args, **kwargs)
        assert request.url == COMPOSE_CREDIT_URL  # the shipped definition is used unchanged
        request.url = url
        return request

    monkeypatch.setattr(ServiceCallHandler, "build_request", build_request)
    from app.main import app
    with TestClient(app) as client, WorkerThread():
        client.stub = state
        yield client


# ---- small helpers ----------------------------------------------------------

def start(loan, **variables):
    # These scenarios describe v1 (committee above 1,000,000). v2 is the default now, so pin v1.
    r = loan.post("/instances", json={"process": "loan_request", "variables": variables, "version": 1})
    assert r.status_code == 201
    return r.json()["id"]


def get(loan, iid):
    return loan.get(f"/instances/{iid}").json()


def history(loan, iid):
    return loan.get(f"/instances/{iid}/history").json()


def trace(loan, iid):
    """The whole history as (event_type, node_id, actor): what happened, to which step, by whom."""
    return [(h["event_type"], h["node_id"], h["actor"]) for h in history(loan, iid)]


def open_task(loan, role):
    tasks = loan.get("/tasks", params={"role": role}).json()
    assert len(tasks) == 1, f"expected exactly one open {role} task, got {tasks}"
    return tasks[0]


def complete(loan, role, decision="approve", actor="alice", comment=None, **extra):
    body = {"decision": decision, "actor": actor, **extra}
    if comment:
        body["comment"] = comment
    task = open_task(loan, role)
    r = loan.post(f"/tasks/{task['id']}/complete", json=body)
    assert r.status_code == 200, r.text
    return task


def credit_done(loan, iid):
    wait_for(lambda: get(loan, iid)["node_states"].get("credit_check") == "done")


START = [("instance_started", None, "engine"), ("node_done", "start", "engine"),
         ("task_opened", "manager_approval", "engine"), ("timer_scheduled", "manager_approval", "engine")]
MANAGER_APPROVED = [
    ("task_completed", "manager_approval", "alice"), ("work_item_cancelled", "manager_approval", "engine"),
    ("node_done", "manager_approval", "engine"), ("node_done", "split", "engine"),
    ("service_call_scheduled", "credit_check", "engine"), ("task_opened", "document_review", "engine")]
CREDIT_OK = [("service_succeeded", "credit_check", "engine"), ("node_done", "credit_check", "engine"),
             ("join_waiting", "join", "engine")]
DOCS_APPROVED_TO_GATEWAY = [
    ("task_completed", "document_review", "bob"), ("node_done", "document_review", "engine"),
    ("join_ready", "join", "engine"), ("node_done", "join", "engine"),
    ("gateway_chose", "amount_gateway", "engine"), ("node_done", "amount_gateway", "engine")]


# ---- approved paths ---------------------------------------------------------

@pytest.mark.parametrize("amount", [250_000, 1_000_000])  # 1,000,000 exactly is NOT above the limit
def test_amount_up_to_one_million_skips_the_committee(loan, amount):
    iid = start(loan, amount=amount)
    mid = get(loan, iid)
    assert mid["status"] == "running"
    assert mid["node_states"]["manager_approval"] == "waiting" and "split" not in mid["node_states"]

    complete(loan, "manager")
    credit_done(loan, iid)
    assert get(loan, iid)["node_states"]["join"] == "pending"  # documents still outstanding
    complete(loan, "reviewer", actor="bob")

    done = get(loan, iid)
    assert done["status"] == "approved" and done["outcome_reason"] == "reached end node 'approved'"
    assert done["node_states"] == {
        "start": "done", "manager_approval": "done", "split": "done", "credit_check": "done",
        "document_review": "done", "join": "done", "amount_gateway": "done", "approved": "done"}
    assert "committee_approval" not in done["node_states"]  # the committee branch was never touched
    assert done["variables"]["amount"] == amount
    assert done["variables"]["manager_approval_decision"] == "approve"
    assert done["variables"]["document_review_decision"] == "approve"
    assert 500 <= done["variables"]["credit_score"] < 800

    assert trace(loan, iid) == (
        START + MANAGER_APPROVED + CREDIT_OK + DOCS_APPROVED_TO_GATEWAY
        + [("node_done", "approved", "engine"), ("instance_finished", None, "engine")])
    gw = next(h for h in history(loan, iid) if h["event_type"] == "gateway_chose")
    assert gw["details"] == {"evaluated": [{"when": "amount > 1000000", "result": False}],
                             "chosen": "default", "next": "approved"}
    assert [c["key"] for c in loan.stub.calls] == [f"{iid}:credit_check:1"]
    assert q("SELECT count(*) FROM work_items WHERE instance_id=:i AND state NOT IN ('done','cancelled')", i=iid) == 0


def test_amount_over_one_million_needs_the_committee(loan):
    iid = start(loan, amount=1_000_001)
    complete(loan, "manager")
    credit_done(loan, iid)
    complete(loan, "reviewer", actor="bob")

    waiting = get(loan, iid)
    assert waiting["status"] == "running" and waiting["node_states"]["committee_approval"] == "waiting"
    assert open_task(loan, "committee")["node_id"] == "committee_approval"

    complete(loan, "committee", actor="carol")
    done = get(loan, iid)
    assert done["status"] == "approved" and done["variables"]["committee_approval_decision"] == "approve"
    assert done["node_states"]["committee_approval"] == "done"
    assert trace(loan, iid) == (
        START + MANAGER_APPROVED + CREDIT_OK + DOCS_APPROVED_TO_GATEWAY
        + [("task_opened", "committee_approval", "engine"),
           ("task_completed", "committee_approval", "carol"), ("node_done", "committee_approval", "engine"),
           ("node_done", "approved", "engine"), ("instance_finished", None, "engine")])
    gw = next(h for h in history(loan, iid) if h["event_type"] == "gateway_chose")
    assert gw["details"]["chosen"] == "amount > 1000000" and gw["details"]["next"] == "committee_approval"


# ---- rejection at each human step ------------------------------------------

def test_rejected_by_the_manager(loan):
    iid = start(loan, amount=500)
    complete(loan, "manager", "reject", actor="alice", comment="applicant not eligible")
    got = get(loan, iid)
    assert got["status"] == "rejected" and got["outcome_reason"] == "applicant not eligible"
    assert got["node_states"] == {"start": "done", "manager_approval": "done", "rejected": "done"}
    assert trace(loan, iid) == START + [
        ("task_completed", "manager_approval", "alice"), ("work_item_cancelled", "manager_approval", "engine"),
        ("node_done", "manager_approval", "engine"), ("node_done", "rejected", "engine"),
        ("instance_finished", None, "engine")]
    assert loan.stub.calls == []  # the credit check never started
    assert loan.get("/tasks").json() == []


def test_rejected_at_document_review_after_the_credit_check(loan):
    iid = start(loan, amount=500)
    complete(loan, "manager")
    credit_done(loan, iid)
    complete(loan, "reviewer", "reject", actor="bob", comment="documents are forged")
    got = get(loan, iid)
    assert got["status"] == "rejected" and got["outcome_reason"] == "documents are forged"
    assert got["node_states"]["document_review"] == "done" and got["node_states"]["credit_check"] == "done"
    assert "join" in got["node_states"] and got["node_states"]["join"] == "pending"  # never fired
    assert "amount_gateway" not in got["node_states"]
    assert trace(loan, iid) == (
        START + MANAGER_APPROVED + CREDIT_OK + [
            ("task_completed", "document_review", "bob"), ("node_done", "document_review", "engine"),
            ("node_done", "rejected", "engine"), ("instance_finished", None, "engine")])


def test_rejected_at_document_review_while_the_credit_call_is_in_flight(loan):
    loan.stub.reset(delay_seconds=1.5)  # slow credit service
    iid = start(loan, amount=500)
    complete(loan, "manager")
    wait_for(lambda: len(loan.stub.calls) == 1)  # the worker is waiting for the answer right now
    complete(loan, "reviewer", "reject", actor="bob", comment="missing payslips")  # must not block on the call
    wait_for(lambda: "work_item_discarded" in [h["event_type"] for h in history(loan, iid)], timeout=10)

    got = get(loan, iid)
    assert got["status"] == "rejected" and got["outcome_reason"] == "missing payslips"
    assert "credit_score" not in got["variables"]  # the late answer was not applied
    assert got["node_states"]["credit_check"] == "waiting"  # honest: it never completed
    discarded = next(h for h in history(loan, iid) if h["event_type"] == "work_item_discarded")
    assert discarded["node_id"] == "credit_check" and discarded["details"]["discarded_result"]["ok"] is True


def test_rejected_by_the_committee(loan):
    iid = start(loan, amount=5_000_000)
    complete(loan, "manager")
    credit_done(loan, iid)
    complete(loan, "reviewer", actor="bob")
    complete(loan, "committee", "reject", actor="carol", comment="exposure too high")
    got = get(loan, iid)
    assert got["status"] == "rejected" and got["outcome_reason"] == "exposure too high"
    assert got["node_states"]["committee_approval"] == "done" and got["node_states"]["rejected"] == "done"
    assert trace(loan, iid)[-4:] == [
        ("task_completed", "committee_approval", "carol"), ("node_done", "committee_approval", "engine"),
        ("node_done", "rejected", "engine"), ("instance_finished", None, "engine")]
    assert get(loan, iid)["variables"]["committee_approval_decision"] == "reject"


# ---- the other things that can happen to a loan ----------------------------

def test_credit_service_fails_twice_then_the_loan_still_completes(loan):
    loan.stub.reset(fail_first_n=2)
    iid = start(loan, amount=500)
    complete(loan, "manager")
    wait_for(lambda: get(loan, iid)["node_states"].get("credit_check") == "done", timeout=20)
    complete(loan, "reviewer", actor="bob")
    assert get(loan, iid)["status"] == "approved"
    credit = [h["event_type"] for h in history(loan, iid) if h["node_id"] == "credit_check"]
    assert credit == ["service_call_scheduled", "service_failed", "retry_scheduled", "service_failed",
                      "retry_scheduled", "service_succeeded", "node_done"]
    assert [c["key"] for c in loan.stub.calls] == [f"{iid}:credit_check:{n}" for n in (1, 2, 3)]


def test_credit_service_down_rejects_the_loan_and_cancels_the_document_task(loan):
    loan.stub.reset(fail_first_n=99)
    iid = start(loan, amount=500)
    complete(loan, "manager")
    wait_for(lambda: get(loan, iid)["status"] == "rejected", timeout=20)
    got = get(loan, iid)
    assert got["outcome_reason"] == "credit_check failed after 3 attempts"
    assert got["node_states"]["credit_check"] == "failed" and got["node_states"]["document_review"] == "cancelled"
    assert loan.get("/tasks").json() == []
    assert len(loan.stub.calls) == 3


def test_unanswered_manager_task_escalates_and_the_senior_manager_can_continue(loan, monkeypatch):
    monkeypatch.setattr(config, "ESCALATION_SECONDS", 2)
    iid = start(loan, amount=500)
    wait_for(lambda: loan.get("/tasks", params={"role": "senior_manager"}).json())
    assert loan.get("/tasks", params={"role": "manager"}).json() == []
    complete(loan, "senior_manager", actor="sam")
    credit_done(loan, iid)
    complete(loan, "reviewer", actor="bob")
    got = get(loan, iid)
    assert got["status"] == "approved"
    events = [h["event_type"] for h in history(loan, iid)]
    assert events.count("task_escalated") == 1 and events.count("timer_fired") == 1
    decided = next(h for h in history(loan, iid) if h["event_type"] == "task_completed")
    assert decided["actor"] == "sam" and decided["node_id"] == "manager_approval"
    time.sleep(0.5)
    assert get(loan, iid)["status"] == "approved"
