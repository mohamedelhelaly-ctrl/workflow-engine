import threading
import time

from sqlalchemy import text

from app.database import engine


def wait_for(fn, timeout=15.0):
    """Poll `fn` until it returns something truthy (real time, no mocked clocks)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("condition not reached in time")


def q(sql, **params):
    with engine.connect() as c:
        return c.execute(text(sql), params).scalar()


def rows(sql, **params):
    with engine.connect() as c:
        return [tuple(r) for r in c.execute(text(sql), params)]


class WorkerThread:
    """Runs the real worker loop in a thread."""

    def __init__(self, worker_id="test-worker", poll=0.05):
        from app.worker import run_loop

        self.stop = threading.Event()
        self.thread = threading.Thread(target=run_loop, args=(self.stop, worker_id, poll), daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(timeout=10)


# ---- the exact history of an undisturbed loan (amount <= 1,000,000), as (event, node, actor) ----
# Shared by the loan scenarios and the crash tests: a crash must not change a single entry.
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
LOAN_APPROVED_TRACE = (
    START + MANAGER_APPROVED + CREDIT_OK + DOCS_APPROVED_TO_GATEWAY
    + [("node_done", "approved", "engine"), ("instance_finished", None, "engine")])


def trace_of(instance_id):
    return rows("SELECT event_type, node_id, actor FROM history WHERE instance_id = :i ORDER BY id", i=str(instance_id))
