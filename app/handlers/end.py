from app.handlers.base import Context, Finish, Handler, HandlerResult


class EndHandler(Handler):
    def run(self, ctx: Context) -> HandlerResult:
        reason = ctx.reason or f"reached end node '{ctx.node_id}'"
        return HandlerResult(finish=Finish(status=ctx.node.outcome, reason=reason))
