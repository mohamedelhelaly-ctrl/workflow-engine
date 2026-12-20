from app.handlers.base import Handler
from app.handlers.end import EndHandler
from app.handlers.human_task import HumanTaskHandler
from app.handlers.start import StartHandler
from app.handlers.timer import TimerHandler

# One entry per node type. Later steps add join, service_call, ...
HANDLERS: dict[str, Handler] = {
    "start": StartHandler(),
    "end": EndHandler(),
    "human_task": HumanTaskHandler(),
    "timer": TimerHandler(),
}


class UnsupportedNodeType(Exception):
    pass


def get_handler(node_type: str) -> Handler:
    try:
        return HANDLERS[node_type]
    except KeyError:
        raise UnsupportedNodeType(f"no handler registered for node type '{node_type}'") from None
