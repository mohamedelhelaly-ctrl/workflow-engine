from app.handlers.base import Context, Handler, HandlerResult


class StartHandler(Handler):
    def run(self, ctx: Context) -> HandlerResult:
        return HandlerResult(next=[ctx.node.next])
