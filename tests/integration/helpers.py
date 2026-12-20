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
