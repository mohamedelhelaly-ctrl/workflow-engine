"""Queries only. Never commits."""
import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.human_task import HumanTask


def create(
    session: Session, instance_id: uuid.UUID, node_id: str, role: str, escalation_level: int = 0
) -> HumanTask:
    task = HumanTask(
        instance_id=instance_id, node_id=node_id, role=role, status="open", escalation_level=escalation_level
    )
    session.add(task)
    session.flush()
    session.refresh(task)  # load id / created_at
    return task


def get(session: Session, task_id: int) -> HumanTask | None:
    """Always re-reads the row: after taking the instance lock we must not see a cached copy."""
    stmt = select(HumanTask).where(HumanTask.id == task_id).execution_options(populate_existing=True)
    return session.scalars(stmt).first()


def get_open_for_node(session: Session, instance_id: uuid.UUID, node_id: str) -> HumanTask | None:
    """The open task of a node, if any (a node has at most one open task at a time)."""
    stmt = (
        select(HumanTask)
        .where(HumanTask.instance_id == instance_id, HumanTask.node_id == node_id, HumanTask.status == "open")
        .execution_options(populate_existing=True)
    )
    return session.scalars(stmt).first()


def list_tasks(session: Session, status: str, role: str | None = None) -> list[HumanTask]:
    stmt = select(HumanTask).where(HumanTask.status == status)
    if role is not None:
        stmt = stmt.where(HumanTask.role == role)
    return list(session.scalars(stmt.order_by(HumanTask.id)))


def cancel_open_for_instance(session: Session, instance_id: uuid.UUID, at: datetime) -> list[tuple[int, str, str]]:
    """Open tasks of the instance -> cancelled. Returns [(task_id, node_id, role)]."""
    stmt = (
        update(HumanTask)
        .where(HumanTask.instance_id == instance_id, HumanTask.status == "open")
        .values(status="cancelled", completed_at=at)
        .returning(HumanTask.id, HumanTask.node_id, HumanTask.role)
    )
    return [tuple(r) for r in session.execute(stmt)]
