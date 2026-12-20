"""Second entrypoint: `python -m app.worker`. Polls work_items and runs what is due.

The loop's sleep is only the polling pause. Nothing waits in memory: every timer and
retry is a row with due_at, so a restarted worker simply continues.
"""
import logging
import signal
import threading
import uuid

from app import config
from app.services import engine_service

log = logging.getLogger("worker")


def run_loop(stop: threading.Event, worker_id: str, poll_seconds: float) -> None:
    while not stop.is_set():
        try:
            item_id = engine_service.claim_next(worker_id)
            if item_id is not None:
                engine_service.run_work_item(item_id, worker_id)
                continue  # there may be more due: do not sleep
        except Exception:
            # A failing item stays `claimed`; its lease expires and it is retried.
            log.exception("work item iteration failed")
        stop.wait(poll_seconds)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    worker_id = f"worker-{uuid.uuid4().hex[:8]}"
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())  # finish the current item, then exit
    log.info("%s started (poll %sms, lease %ss)", worker_id, config.POLL_INTERVAL_MS, config.LEASE_SECONDS)
    run_loop(stop, worker_id, config.POLL_INTERVAL_MS / 1000)
    log.info("%s stopped", worker_id)


if __name__ == "__main__":
    main()
