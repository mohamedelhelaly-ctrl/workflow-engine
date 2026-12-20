from app.crud import history as history_crud
from app.handlers.base import Context, Handler, HandlerResult
from app.services import conditions


class ExclusiveGatewayHandler(Handler):
    """Takes the first branch whose `when` is true, else `default`. Untaken branches are never touched."""

    def run(self, ctx: Context) -> HandlerResult:
        evaluated = []
        target, chosen = ctx.node.default, "default"
        for branch in ctx.node.branches:
            try:
                result = conditions.evaluate(branch.when, ctx.instance.variables)
            except conditions.ConditionError as e:
                raise conditions.ConditionError(f"gateway '{ctx.node_id}': {e}") from None
            evaluated.append({"when": branch.when, "result": result})
            if result:
                target, chosen = branch.next, branch.when
                break
        history_crud.add_event(
            ctx.session, ctx.instance.id, "gateway_chose", node_id=ctx.node_id,
            details={"evaluated": evaluated, "chosen": chosen, "next": target},
        )
        return HandlerResult(next=[target])
