from app.handlers.base import Handler
from app.handlers.end import EndHandler
from app.handlers.exclusive_gateway import ExclusiveGatewayHandler
from app.handlers.human_task import HumanTaskHandler
from app.handlers.join import JoinHandler
from app.handlers.parallel_split import ParallelSplitHandler
from app.handlers.start import StartHandler
from app.handlers.timer import TimerHandler

# One entry per node type. Step 8 adds service_call.
HANDLERS: dict[str, Handler] = {
    "start": StartHandler(),
    "end": EndHandler(),
    "human_task": HumanTaskHandler(),
    "timer": TimerHandler(),
    "parallel_split": ParallelSplitHandler(),
    "join": JoinHandler(),
    "exclusive_gateway": ExclusiveGatewayHandler(),
}


class UnsupportedNodeType(Exception):
    pass


def get_handler(node_type: str) -> Handler:
    try:
        return HANDLERS[node_type]
    except KeyError:
        raise UnsupportedNodeType(f"no handler registered for node type '{node_type}'") from None
