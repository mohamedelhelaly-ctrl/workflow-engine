from datetime import timedelta

from app import database
from app.crud import history as history_crud
from app.crud import work_items as work_items_crud
from app.handlers.base import Context, Handler, HandlerResult
from app.services.durations import parse_duration


class TimerHandler(Handler):
    """`timer` node: wait a fixed time (a work item row, not memory), then continue."""

    def run(self, ctx: Context) -> HandlerResult:
        seconds = parse_duration(ctx.node.duration)
        due_at = database.now(ctx.session) + timedelta(seconds=seconds)
        item = work_items_crud.insert(ctx.session, ctx.instance.id, ctx.node_id, "timer", 1, due_at)
        history_crud.add_event(
            ctx.session, ctx.instance.id, "timer_scheduled", node_id=ctx.node_id,
            details={"work_item_id": item.id, "purpose": "delay", "due_at": due_at.isoformat()},
        )
        return HandlerResult(state="waiting")

    def on_work_item(self, ctx: Context, item, outcome=None) -> HandlerResult | None:
        if ctx.instance.node_states.get(ctx.node_id) != "waiting":  # guard: node no longer waiting
            history_crud.add_event(
                ctx.session, ctx.instance.id, "timer_fired", node_id=ctx.node_id,
                details={"work_item_id": item.id, "action": "ignored", "reason": "node is not waiting"},
            )
            return None
        history_crud.add_event(
            ctx.session, ctx.instance.id, "timer_fired", node_id=ctx.node_id,
            details={"work_item_id": item.id, "action": "continue"},
        )
        return HandlerResult(next=[ctx.node.next])
