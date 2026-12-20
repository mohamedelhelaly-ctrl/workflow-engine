import subprocess
import sys
from pathlib import Path

from sqlalchemy.exc import OperationalError

from app.wait_for_db import wait_for_database

ROOT = Path(__file__).resolve().parents[2]


class FakeEngine:
    """Fails `failures` times, then connects."""

    def __init__(self, failures):
        self.failures = failures
        self.attempts = 0

    def connect(self):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise OperationalError("connect", {}, Exception("connection refused"))
        return FakeConnection()


class FakeConnection:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, *a, **k):
        return None


def test_returns_at_once_when_the_database_is_up():
    engine = FakeEngine(0)
    assert wait_for_database(5, engine=engine, sleep=lambda s: None) is True
    assert engine.attempts == 1


def test_keeps_trying_until_the_database_comes_up():
    engine, pauses = FakeEngine(3), []
    assert wait_for_database(30, interval=0.5, engine=engine, sleep=pauses.append) is True
    assert engine.attempts == 4 and pauses == [0.5, 0.5, 0.5]


def test_gives_up_after_the_timeout():
    engine = FakeEngine(10**9)
    assert wait_for_database(0, engine=engine, sleep=lambda s: None) is False
    assert engine.attempts == 1


def test_as_a_program_it_exits_1_when_nothing_listens():
    r = subprocess.run(
        [sys.executable, "-m", "app.wait_for_db"], capture_output=True, text=True, timeout=30,
        env={"DATABASE_URL": "postgresql+psycopg://x:x@127.0.0.1:9/x", "DB_WAIT_SECONDS": "1", "PATH": "/usr/bin"},
        cwd=ROOT,
    )
    assert r.returncode == 1
    assert "waiting for the database" in r.stdout and "still not reachable" in r.stderr
