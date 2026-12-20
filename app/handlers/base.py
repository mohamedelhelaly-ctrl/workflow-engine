"""Handler contract. One handler per node type; handlers never commit and know no HTTP."""
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.models.instance import Instance


@dataclass
class Context:
    session: Session
    instance: Instance  # already locked FOR UPDATE by the caller
    node_id: str
    node: Any  # the pydantic node model from the definition
    reason: str | None = None  # explanation passed down when activating an end node


@dataclass
class Finish:
    """Ask the engine to end the instance (the engine does the bookkeeping)."""
    status: str  # approved | rejected
    reason: str


@dataclass
class HandlerResult:
    next: list[str] = field(default_factory=list)  # node ids to activate next
    state: str = "done"  # node state to record for this node
    finish: Finish | None = None
    reason: str | None = None  # passed to the next end node (e.g. why a service call failed)


class Handler:
    def run(self, ctx: Context) -> HandlerResult:
        raise NotImplementedError

    def on_work_item(self, ctx: Context, item, outcome=None) -> HandlerResult | None:
        """Called by the worker when a work item of this node is due.

        Return None when nothing about the node changes (e.g. a guard decided to ignore
        the timer); otherwise a HandlerResult the engine applies like any other.
        `outcome` is the result of the external call, for handlers that make one.
        """
        raise NotImplementedError
