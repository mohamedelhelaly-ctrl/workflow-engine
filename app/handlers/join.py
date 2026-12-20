from app.crud import history as history_crud
from app.handlers.base import Context, Handler, HandlerResult


class JoinHandler(Handler):
    """Activated once per finishing branch. Continues only when ALL wait_for nodes are done.

    This is safe without any extra locking because every activation runs inside a
    transaction that holds the instance row lock: two branches finishing at the same
    moment are processed one after the other, so exactly one of them sees "all done".
    """

    def run(self, ctx: Context) -> HandlerResult:
        states = ctx.instance.node_states
        missing = [n for n in ctx.node.wait_for if states.get(n) != "done"]
        if missing:
            history_crud.add_event(
                ctx.session, ctx.instance.id, "join_waiting", node_id=ctx.node_id,
                details={"waiting_for": missing},
            )
            return HandlerResult(state="pending")
        history_crud.add_event(
            ctx.session, ctx.instance.id, "join_ready", node_id=ctx.node_id,
            details={"wait_for": list(ctx.node.wait_for)},
        )
        return HandlerResult(next=[ctx.node.next])
