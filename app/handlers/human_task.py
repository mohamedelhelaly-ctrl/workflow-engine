from datetime import timedelta

from app import config, database
from app.crud import history as history_crud
from app.crud import human_tasks as tasks_crud
from app.crud import work_items as work_items_crud
from app.handlers.base import Context, Handler, HandlerResult
from app.services.durations import parse_duration


class HumanTaskHandler(Handler):
    """Opens a task, schedules the escalation timer if configured, leaves the node `waiting`."""

    def run(self, ctx: Context) -> HandlerResult:
        node = ctx.node
        task = tasks_crud.create(ctx.session, ctx.instance.id, ctx.node_id, node.role)
        history_crud.add_event(
            ctx.session, ctx.instance.id, "task_opened", node_id=ctx.node_id,
            details={"task_id": task.id, "role": task.role},
        )
        if node.timeout is not None:
            # ESCALATION_SECONDS (tests) overrides every human_task timeout.
            seconds = config.ESCALATION_SECONDS if config.ESCALATION_SECONDS is not None else parse_duration(node.timeout)
            due_at = database.now(ctx.session) + timedelta(seconds=seconds)
            item = work_items_crud.insert(ctx.session, ctx.instance.id, ctx.node_id, "timer", 1, due_at)
            history_crud.add_event(
                ctx.session, ctx.instance.id, "timer_scheduled", node_id=ctx.node_id,
                details={"work_item_id": item.id, "purpose": "escalation", "due_at": due_at.isoformat()},
            )
        return HandlerResult(state="waiting")

    def on_work_item(self, ctx: Context, item, outcome=None) -> HandlerResult | None:
        """The escalation timer fired. Guard first (golden rule 7): only escalate a task
        that is still open and has not been escalated before."""
        session, inst, node_id = ctx.session, ctx.instance, ctx.node_id
        task = tasks_crud.get_open_for_node(session, inst.id, node_id)
        if task is None or task.escalation_level != 0:
            history_crud.add_event(
                session, inst.id, "timer_fired", node_id=node_id,
                details={"work_item_id": item.id, "action": "ignored", "reason": "task is no longer open at level 0"},
            )
            return None
        history_crud.add_event(
            session, inst.id, "timer_fired", node_id=node_id,
            details={"work_item_id": item.id, "action": "escalate"},
        )
        task.status = "escalated"
        task.completed_at = database.now(session)
        new_role = ctx.node.on_timeout.escalate_to
        # Level 1: no new timer. If this one is ignored too, nothing more happens (documented).
        new_task = tasks_crud.create(session, inst.id, node_id, new_role, escalation_level=1)
        history_crud.add_event(
            session, inst.id, "task_escalated", node_id=node_id,
            details={"from_task_id": task.id, "from_role": task.role, "to_task_id": new_task.id, "to_role": new_role},
        )
        return None  # the node stays `waiting`
