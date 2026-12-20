"""Crash tests run the real worker / API as separate OS processes and kill them with SIGKILL.

No hooks inside the app: a process is killed from outside while it is really in the
middle of something (an HTTP call, waiting for a row lock, waiting for a timer).
"""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.conftest import TEST_DATABASE_URL
from tests.integration.conftest import _clean, _schema, stub  # noqa: F401  (shared fixtures)

ROOT = Path(__file__).resolve().parents[2]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Procs:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.all: list[subprocess.Popen] = []

    def _env(self, **extra):
        env = {**os.environ, "DATABASE_URL": TEST_DATABASE_URL, "PYTHONPATH": str(ROOT),
               "LEASE_SECONDS": "2", "POLL_INTERVAL_MS": "100", "RETRY_INITIAL_SECONDS": "1",
               "ESCALATION_SECONDS": "", "DEFINITIONS_DIR": str(self.tmp_path / "no_definitions")}
        env.update({k: str(v) for k, v in extra.items()})
        return env

    def _spawn(self, args, name, **env):
        log = open(self.tmp_path / f"{name}-{len(self.all)}.log", "w")
        p = subprocess.Popen([sys.executable, *args], cwd=ROOT, env=self._env(**env), stdout=log, stderr=log)
        self.all.append(p)
        return p

    def start_worker(self, **env) -> subprocess.Popen:
        return self._spawn(["-m", "app.worker"], "worker", **env)

    def start_api(self, port: int, **env) -> subprocess.Popen:
        p = self._spawn(["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)], "api", **env)
        end = time.monotonic() + 30
        while time.monotonic() < end:
            try:
                if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                    return p
            except httpx.HTTPError:
                time.sleep(0.1)
        raise AssertionError("api did not come up")

    @staticmethod
    def kill9(p: subprocess.Popen) -> None:
        p.kill()  # SIGKILL: no handlers, no cleanup, exactly like a crashed container
        p.wait()

    def cleanup(self):
        for p in self.all:
            if p.poll() is None:
                p.kill()
                p.wait()


@pytest.fixture
def procs(tmp_path):
    p = Procs(tmp_path)
    yield p
    p.cleanup()
