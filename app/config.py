"""Environment settings. Read once at import; no hidden defaults elsewhere."""
import os


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


DATABASE_URL: str = os.environ.get(
    "DATABASE_URL", "postgresql+psycopg://workflow:workflow@localhost:5432/workflow"
)
# If set, overrides EVERY human_task timeout (seconds). Used by tests.
_esc = os.environ.get("ESCALATION_SECONDS")
ESCALATION_SECONDS: int | None = int(_esc) if _esc else None
POLL_INTERVAL_MS: int = _int("POLL_INTERVAL_MS", 500)
LEASE_SECONDS: int = _int("LEASE_SECONDS", 30)
CREDIT_URL: str = os.environ.get("CREDIT_URL", "http://credit-stub:8001/score")
RETRY_INITIAL_SECONDS: int = _int("RETRY_INITIAL_SECONDS", 2)
