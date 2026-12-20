"""`python -m app.wait_for_db`: block until Postgres accepts connections (used by the entrypoint).

Compose already waits for the db healthcheck, but a container can also be restarted while
the database is down or recovering; without this the entrypoint's migration would fail
at once and the container would exit.
"""
import os
import sys
import time

from sqlalchemy import text


def wait_for_database(timeout: float, interval: float = 1.0, engine=None, sleep=time.sleep) -> bool:
    """True as soon as `SELECT 1` works; False if `timeout` seconds pass first."""
    if engine is None:
        from app.database import engine as default_engine

        engine = default_engine
    deadline = time.monotonic() + timeout
    while True:
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        except Exception as e:  # noqa: BLE001  any connection problem means "not ready yet"
            if time.monotonic() >= deadline:
                print(f"database still not reachable after {timeout:.0f}s: {type(e).__name__}", file=sys.stderr, flush=True)
                return False
            print(f"waiting for the database ({type(e).__name__})...", flush=True)
            sleep(interval)


if __name__ == "__main__":
    ok = wait_for_database(float(os.environ.get("DB_WAIT_SECONDS", "60")))
    sys.exit(0 if ok else 1)
