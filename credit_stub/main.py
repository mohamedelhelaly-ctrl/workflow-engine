"""Tiny flaky credit-score service for demos and tests.

POST /score        -> {"credit_score": N} or HTTP 500 (simulated failure)
GET  /calls        -> every call received (for tests)
POST /admin/config -> {fail_first_n, fail_rate, delay_seconds}; also resets counters

Failure modes (env at start, or /admin/config at runtime):
  FAIL_FIRST_N   deterministic: the first N calls fail, later ones succeed
  FAIL_RATE      random: each call fails with this probability (0..1)
  DELAY_SECONDS  every call sleeps this long first (a "slow" service)

It honours the Idempotency-Key header: a key that already succeeded returns the same
score again without counting as a new call, which is how a real service would make a
repeated (at-least-once) request harmless.
"""
import os
import random
import threading
import time
import zlib

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset(
            fail_first_n=int(os.environ.get("FAIL_FIRST_N", "0") or 0),
            fail_rate=float(os.environ.get("FAIL_RATE", "0") or 0),
            delay_seconds=float(os.environ.get("DELAY_SECONDS", "0") or 0),
        )

    def reset(self, fail_first_n: int = 0, fail_rate: float = 0.0, delay_seconds: float = 0.0):
        self.fail_first_n = fail_first_n
        self.fail_rate = fail_rate
        self.delay_seconds = delay_seconds
        self.calls: list[dict] = []
        self.results: dict[str, int] = {}  # idempotency key -> score of a successful call
        self.counted = 0  # calls that were not idempotent replays


state = State()
app = FastAPI(title="credit-stub")


class Config(BaseModel):
    fail_first_n: int = 0
    fail_rate: float = 0.0
    delay_seconds: float = 0.0


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/calls")
def calls():
    return state.calls


@app.post("/admin/config")
def configure(cfg: Config):
    with state.lock:
        state.reset(cfg.fail_first_n, cfg.fail_rate, cfg.delay_seconds)
    return cfg


@app.post("/score")
def score(idempotency_key: str | None = Header(default=None)):
    with state.lock:
        replay = idempotency_key is not None and idempotency_key in state.results
        entry = {"key": idempotency_key, "replay": replay, "status": None}
        state.calls.append(entry)
        if not replay:
            state.counted += 1
        n = state.counted
    time.sleep(state.delay_seconds)
    if replay:
        entry["status"] = 200
        return {"credit_score": state.results[idempotency_key]}
    if n <= state.fail_first_n or random.random() < state.fail_rate:
        entry["status"] = 500
        return JSONResponse(status_code=500, content={"error": "simulated failure"})
    value = 500 + zlib.crc32((idempotency_key or str(n)).encode()) % 300
    if idempotency_key is not None:
        with state.lock:
            state.results[idempotency_key] = value
    entry["status"] = 200
    return {"credit_score": value}
