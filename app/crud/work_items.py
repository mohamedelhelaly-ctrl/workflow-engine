"""Queries only. Never commits. The work_items table IS the queue (no Redis, no Celery)."""
import uuid
from datetime import datetime, timedelta

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.models.work_item import WorkItem


def insert(
    session: Session, instance_id: uuid.UUID, node_id: str, kind: str, attempt: int, due_at: datetime
) -> WorkItem:
    """New pending item. The UNIQUE (instance, node, kind, attempt) constraint makes a
    duplicate insert fail loudly instead of scheduling the same thing twice."""
    item = WorkItem(instance_id=instance_id, node_id=node_id, kind=kind, attempt=attempt, due_at=due_at)
    session.add(item)
    session.flush()
    session.refresh(item)
    return item


def get(session: Session, item_id: int) -> WorkItem | None:
    """Always re-reads the row (see human_tasks.get)."""
    stmt = select(WorkItem).where(WorkItem.id == item_id).execution_options(populate_existing=True)
    return session.scalars(stmt).first()


def claim_due(session: Session, worker_id: str, lease_seconds: int) -> int | None:
    """Claim ONE eligible item and return its id (None if nothing is due).

    Eligible = pending and due, OR claimed but its lease has expired (the worker that
    claimed it died). FOR UPDATE SKIP LOCKED: concurrent workers never wait for each
    other and never get the same row. All time comparisons use the database clock.
    """
    stmt = (
        select(WorkItem.id)
        .where(
            or_(
                and_(WorkItem.state == "pending", WorkItem.due_at <= func.now()),
                and_(WorkItem.state == "claimed", WorkItem.claimed_until < func.now()),
            )
        )
        .order_by(WorkItem.due_at, WorkItem.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    item_id = session.execute(stmt).scalar()
    if item_id is None:
        return None
    session.execute(
        update(WorkItem)
        .where(WorkItem.id == item_id)
        .values(
            state="claimed",
            claimed_by=worker_id,
            claimed_until=func.now() + timedelta(seconds=lease_seconds),
        )
    )
    return item_id


def _cancel_pending(session: Session, *conditions) -> list[tuple[int, str, str, int]]:
    stmt = (
        update(WorkItem)
        .where(WorkItem.state == "pending", *conditions)
        .values(state="cancelled")
        .returning(WorkItem.id, WorkItem.node_id, WorkItem.kind, WorkItem.attempt)
    )
    return [tuple(r) for r in session.execute(stmt)]


def cancel_pending_for_instance(session: Session, instance_id: uuid.UUID) -> list[tuple[int, str, str, int]]:
    """Pending items of the instance -> cancelled. Returns [(id, node_id, kind, attempt)].

    Items already `claimed` are left alone: their worker re-locks the instance when
    it finishes and discards the result because the instance is no longer running.
    """
    return _cancel_pending(session, WorkItem.instance_id == instance_id)


def cancel_pending_for_node(
    session: Session, instance_id: uuid.UUID, node_id: str
) -> list[tuple[int, str, str, int]]:
    """Same, but only for one node (e.g. the escalation timer of a completed task)."""
    return _cancel_pending(session, WorkItem.instance_id == instance_id, WorkItem.node_id == node_id)
