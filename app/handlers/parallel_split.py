from app.handlers.base import Context, Handler, HandlerResult


class ParallelSplitHandler(Handler):
    """Activates every target. The branches then run independently; a join brings them back."""

    def run(self, ctx: Context) -> HandlerResult:
        return HandlerResult(next=list(ctx.node.next))
