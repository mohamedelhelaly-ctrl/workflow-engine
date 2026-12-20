"""The engine. Services own the transaction (CLAUDE.md section 4)."""
import uuid

from app import database
from app.crud import definitions as definitions_crud
from app.crud import history as history_crud
from app.crud import instances as instances_crud
from app.handlers.base import Context, Finish
from app.handlers.registry import get_handler
from app.models.history import History
from app.models.instance import Instance
from app.schemas.definition import Definition


class UnknownProcess(Exception):
    """No such process (or no such version of it)."""


class InstanceNotFound(Exception):
    pass


def _set_node_state(inst: Instance, node_id: str, state: str) -> None:
    # Golden rule 5: reassign a NEW dict so SQLAlchemy sees the change.
    inst.node_states = {**inst.node_states, node_id: state}


def finish_instance(session, inst: Instance, finish: Finish) -> None:
    """Close the instance: status, reason, completed_at and the history row, together.

    Step 5/8 will also cancel open tasks and pending work items here.
    """
    inst.status = finish.status
    inst.outcome_reason = finish.reason
    inst.completed_at = database.now(session)
    history_crud.add_event(
        session, inst.id, "instance_finished", details={"status": finish.status, "reason": finish.reason}
    )


def activate(
    session, inst: Instance, definition: Definition, node_ids: list[str], reason: str | None = None
) -> None:
    """Push model: run the given nodes, then whatever they activate, until nothing is left.

    Instant nodes run inline, in the CALLER's transaction. The caller must already
    hold the instance row lock. Nothing here commits.
    """
    queue = list(node_ids)
    while queue:
        if inst.status != "running":  # e.g. an end node already finished the instance
            break
        node_id = queue.pop(0)
        node = definition.nodes[node_id]
        result = get_handler(node.type).run(
            Context(session=session, instance=inst, node_id=node_id, node=node, reason=reason)
        )
        _set_node_state(inst, node_id, result.state)
        if result.state == "done":
            history_crud.add_event(session, inst.id, "node_done", node_id=node_id)
        if result.finish is not None:
            finish_instance(session, inst, result.finish)
        queue.extend(result.next)


def start_instance(process: str, variables: dict, version: int | None = None) -> Instance:
    """Create an instance and run it until it finishes or waits. ONE transaction.

    The new row is invisible to everyone until commit and we hold its insert lock, so
    no explicit FOR UPDATE is needed here (golden rule 1 is satisfied by construction).
    Crash before commit: nothing exists. Crash after commit: the instance is complete
    up to its first wait point.
    """
    with database.transaction() as session:
        row = (
            definitions_crud.get(session, process, version)
            if version is not None
            else definitions_crud.get_latest(session, process)
        )
        if row is None:
            what = f"{process} v{version}" if version is not None else process
            raise UnknownProcess(f"unknown process: {what}")
        definition = Definition.model_validate(row.body)

        inst = instances_crud.create(session, row.name, row.version, dict(variables))
        history_crud.add_event(
            session,
            inst.id,
            "instance_started",
            details={"process": row.name, "version": row.version, "variables": inst.variables},
        )
        activate(session, inst, definition, [definition.start])
        return inst


def get_instance(instance_id: uuid.UUID) -> Instance:
    with database.transaction() as session:
        inst = instances_crud.get(session, instance_id)
        if inst is None:
            raise InstanceNotFound(f"instance {instance_id} not found")
        return inst


def get_history(instance_id: uuid.UUID) -> list[History]:
    with database.transaction() as session:
        if instances_crud.get(session, instance_id) is None:
            raise InstanceNotFound(f"instance {instance_id} not found")
        return history_crud.list_for_instance(session, instance_id)
