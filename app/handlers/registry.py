from app.handlers.base import Handler
from app.handlers.end import EndHandler
from app.handlers.start import StartHandler

# One entry per node type. Later steps add human_task, timer, join, ...
HANDLERS: dict[str, Handler] = {
    "start": StartHandler(),
    "end": EndHandler(),
}


class UnsupportedNodeType(Exception):
    pass


def get_handler(node_type: str) -> Handler:
    try:
        return HANDLERS[node_type]
    except KeyError:
        raise UnsupportedNodeType(f"no handler registered for node type '{node_type}'") from None
