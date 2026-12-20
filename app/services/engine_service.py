"""The engine. Services own the transaction (CLAUDE.md section 4)."""
import uuid

from app import database
from app.crud import definitions as definitions_crud
from app.crud import history as history_crud
from app.crud import human_tasks as tasks_crud
from app.crud import instances as instances_crud
from app.crud import work_items as work_items_crud
from app.handlers.base import Context, Finish
from app.handlers.registry import get_handler
from app.models.history import History
from app.models.human_task import HumanTask
from app.models.instance import Instance
from app.schemas.definition import Definition


class UnknownProcess(Exception):
    """No such process (or no such version of it)."""


class InstanceNotFound(Exception):
    pass


class TaskNotFound(Exception):
    pass


class TaskNotOpen(Exception):
    """Completing a task that is not open: maps to 409, changes nothing."""


def _set_node_state(inst: Instance, node_id: str, state: str) -> None:
    # Golden rule 5: reassign a NEW dict so SQLAlchemy sees the change.
    inst.node_states = {**inst.node_states, node_id: state}


def finish_instance(session, inst: Instance, finish: Finish) -> None:
    """Close the instance and everything still pending on it, all in the caller's transaction:
    status, reason, completed_at, open tasks -> cancelled, pending work items -> cancelled,
    and one history row for each of those plus `instance_finished`.
    """
    at = database.now(session)
    inst.status = finish.status
    inst.outcome_reason = finish.reason
    inst.completed_at = at

    cancelled_nodes = {}
    for task_id, node_id, role in tasks_crud.cancel_open_for_instance(session, inst.id, at):
        cancelled_nodes[node_id] = "cancelled"
        history_crud.add_event(
            session, inst.id, "task_cancelled", node_id=node_id,
            details={"task_id": task_id, "role": role, "because": f"instance {finish.status}"},
        )
    for item_id, node_id, kind, attempt in work_items_crud.cancel_pending_for_instance(session, inst.id):
        history_crud.add_event(
            session, inst.id, "work_item_cancelled", node_id=node_id,
            details={"work_item_id": item_id, "kind": kind, "attempt": attempt},
        )
    if cancelled_nodes:
        inst.node_states = {**inst.node_states, **cancelled_nodes}

    history_crud.add_event(
        session, inst.id, "instance_finished", details={"status": finish.status, "reason": finish.reason}
    )


def _mark_done(session, inst: Instance, node_id: str) -> None:
    _set_node_state(inst, node_id, "done")
    history_crud.add_event(session, inst.id, "node_done", node_id=node_id)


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
        if result.state == "done":
            _mark_done(session, inst, node_id)
        else:
            _set_node_state(inst, node_id, result.state)
        if result.finish is not None:
            finish_instance(session, inst, result.finish)
        queue.extend(result.next)


def _load_definition(session, inst: Instance) -> Definition:
    """The definition version the instance is pinned to."""
    row = definitions_crud.get(session, inst.process_name, inst.process_version)
    return Definition.model_validate(row.body)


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


def complete_task(
    task_id: int, decision: str, actor: str, comment: str | None, variables: dict
) -> HumanTask:
    """Complete a human task: ONE transaction, instance row locked first (golden rule 1).

    The task is read once without a lock only to learn its instance_id (immutable). After
    the lock is held it is re-read, and if it is not `open` we raise TaskNotOpen: the
    transaction rolls back, nothing changed (golden rule 8). Two concurrent completions
    serialize on the instance lock; the second one then sees `completed` and gets 409.
    """
    with database.transaction() as session:
        task = tasks_crud.get(session, task_id)
        if task is None:
            raise TaskNotFound(f"task {task_id} not found")
        inst = instances_crud.get_for_update(session, task.instance_id)
        task = tasks_crud.get(session, task_id)  # fresh read under the lock
        if task.status != "open":
            raise TaskNotOpen(f"task {task_id} is {task.status}, not open")

        definition = _load_definition(session, inst)
        node = definition.nodes[task.node_id]

        task.status = "completed"
        task.decision = decision
        task.decided_by = actor
        task.comment = comment
        task.completed_at = database.now(session)
        # Shallow merge; the engine's own <node>_decision key is written last so it wins.
        inst.variables = {**inst.variables, **variables, f"{task.node_id}_decision": decision}
        history_crud.add_event(
            session, inst.id, "task_completed", node_id=task.node_id, actor=actor,
            details={"task_id": task.id, "role": task.role, "decision": decision,
                     "comment": comment, "variables": variables},
        )
        _mark_done(session, inst, task.node_id)
        if decision == "reject":
            # Rejection goes to the node's on_reject end node; the actor's comment is the reason.
            activate(session, inst, definition, [node.on_reject], reason=comment)
        else:
            activate(session, inst, definition, [node.next])
        return task


def list_tasks(status: str, role: str | None) -> list[HumanTask]:
    with database.transaction() as session:
        return tasks_crud.list_tasks(session, status, role)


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
