"""service_call: an external HTTP call that may fail and is retried with backoff.

Three phases (golden rule 6), driven by engine_service.run_work_item:
  Tx 1  worker claims the work item (state=claimed, lease)           -> claim_next
  ----  NO transaction, NO lock: `call()` does the HTTP request
  Tx 2  lock instance, `on_work_item()` records the result           -> run_work_item
Delivery is AT-LEAST-ONCE: if the worker dies after the call but before Tx 2, the lease
expires and the same attempt is called again with the SAME idempotency key.
"""
from dataclasses import dataclass
from datetime import timedelta

import httpx

from app import config, database
from app.crud import history as history_crud
from app.crud import work_items as work_items_crud
from app.handlers.base import Context, Handler, HandlerResult
from app.services.durations import parse_duration


@dataclass
class ServiceRequest:
    method: str
    url: str
    idempotency_key: str  # <instance_id>:<node_id>:<attempt>
    body: dict


@dataclass
class CallOutcome:
    ok: bool
    data: dict | None = None
    error: str | None = None


def backoff_seconds(node, attempt: int) -> int:
    """Delay before the retry that follows failed attempt number `attempt`: initial * 2^(attempt-1)."""
    initial = config.RETRY_INITIAL_SECONDS if config.RETRY_INITIAL_SECONDS is not None else parse_duration(node.retry.initial)
    return initial * 2 ** (attempt - 1)


class ServiceCallHandler(Handler):
    def run(self, ctx: Context) -> HandlerResult:
        """Activation: schedule attempt 1 (due now) and wait. The worker does the call."""
        due_at = database.now(ctx.session)
        item = work_items_crud.insert(ctx.session, ctx.instance.id, ctx.node_id, "run", 1, due_at)
        history_crud.add_event(
            ctx.session, ctx.instance.id, "service_call_scheduled", node_id=ctx.node_id,
            details={"work_item_id": item.id, "attempt": 1, "url": ctx.node.url},
        )
        return HandlerResult(state="waiting")

    def build_request(self, node, node_id: str, instance_id, variables: dict, attempt: int) -> ServiceRequest:
        key = f"{instance_id}:{node_id}:{attempt}"
        body = {"instance_id": str(instance_id), "node_id": node_id, "attempt": attempt, "variables": variables}
        return ServiceRequest(method=node.method, url=node.url, idempotency_key=key, body=body)

    def call(self, request: ServiceRequest) -> CallOutcome:
        """The slow part. Runs with no transaction open and no row lock held."""
        try:
            response = httpx.request(
                request.method,
                request.url,
                json=request.body if request.method == "POST" else None,
                headers={"Idempotency-Key": request.idempotency_key},
                timeout=config.SERVICE_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as e:
            return CallOutcome(ok=False, error=f"{type(e).__name__}: {e}")
        if not 200 <= response.status_code < 300:
            return CallOutcome(ok=False, error=f"HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError:
            return CallOutcome(ok=False, error="response is not valid JSON")
        if not isinstance(data, dict):
            return CallOutcome(ok=False, error="response is not a JSON object")
        return CallOutcome(ok=True, data=data)

    def on_work_item(self, ctx: Context, item, outcome=None) -> HandlerResult | None:
        """Tx 2: record the result. The instance is locked and known to be running."""
        if outcome is None:  # engine bug: a run item must come with a call outcome
            raise RuntimeError(f"work item {item.id} reached on_work_item without a call outcome")
        session, inst, node, node_id = ctx.session, ctx.instance, ctx.node, ctx.node_id
        if outcome.ok:
            # Golden rule 5: new dict. The service's JSON object is shallow-merged into variables.
            inst.variables = {**inst.variables, **outcome.data}
            history_crud.add_event(
                session, inst.id, "service_succeeded", node_id=node_id,
                details={"attempt": item.attempt, "response": outcome.data},
            )
            return HandlerResult(next=[node.next])

        history_crud.add_event(
            session, inst.id, "service_failed", node_id=node_id,
            details={"attempt": item.attempt, "max_attempts": node.retry.max_attempts, "error": outcome.error},
        )
        if item.attempt < node.retry.max_attempts:
            delay = backoff_seconds(node, item.attempt)
            due_at = database.now(session) + timedelta(seconds=delay)
            nxt = work_items_crud.insert(session, inst.id, node_id, "run", item.attempt + 1, due_at)
            history_crud.add_event(
                session, inst.id, "retry_scheduled", node_id=node_id,
                details={"work_item_id": nxt.id, "attempt": nxt.attempt, "backoff_seconds": delay,
                         "due_at": due_at.isoformat()},
            )
            return None  # node stays `waiting`
        # Out of attempts: the node failed; continue at on_failure (an end node) with the reason.
        return HandlerResult(
            state="failed",
            next=[node.on_failure],
            reason=f"{node_id} failed after {node.retry.max_attempts} attempts",
        )
