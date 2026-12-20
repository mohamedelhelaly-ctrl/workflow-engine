from app.crud import history as history_crud
from app.crud import human_tasks as tasks_crud
from app.handlers.base import Context, Handler, HandlerResult


class HumanTaskHandler(Handler):
    """Opens a task and leaves the node `waiting`. The API completes it later.

    Step 6 adds the escalation timer (work item) here.
    """

    def run(self, ctx: Context) -> HandlerResult:
        task = tasks_crud.create(ctx.session, ctx.instance.id, ctx.node_id, ctx.node.role)
        history_crud.add_event(
            ctx.session,
            ctx.instance.id,
            "task_opened",
            node_id=ctx.node_id,
            details={"task_id": task.id, "role": task.role},
        )
        return HandlerResult(state="waiting")
