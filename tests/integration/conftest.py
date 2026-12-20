from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from tests.conftest import TEST_DATABASE_URL

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session", autouse=True)
def _schema():
    """Create the test database if missing and migrate it to head."""
    url = make_url(TEST_DATABASE_URL)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        if not c.execute(text("SELECT 1 FROM pg_database WHERE datname=:n"), {"n": url.database}).first():
            c.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")


@pytest.fixture(autouse=True)
def _clean(_schema):
    from app.database import engine

    with engine.begin() as c:
        c.execute(text(
            "TRUNCATE history, human_tasks, work_items, instances, process_definitions RESTART IDENTITY CASCADE"
        ))
    yield


@pytest.fixture
def stub():
    """The real credit-stub app served on a free local port. Yields (state, url)."""
    import socket
    import threading
    import time

    import uvicorn

    from credit_stub.main import app as stub_app
    from credit_stub.main import state

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(stub_app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    state.reset()
    yield state, f"http://127.0.0.1:{port}/score"
    server.should_exit = True
    thread.join(timeout=5)
