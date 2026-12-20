"""Queries only. Never commits. (Step 6 adds insert and claim_due.)"""
import uuid

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models.work_item import WorkItem


def cancel_pending_for_instance(session: Session, instance_id: uuid.UUID) -> list[tuple[int, str, str, int]]:
    """Pending work items of the instance -> cancelled. Returns [(id, node_id, kind, attempt)].

    Items already `claimed` are left alone: their worker re-locks the instance when
    it finishes and discards the result because the instance is no longer running.
    """
    stmt = (
        update(WorkItem)
        .where(WorkItem.instance_id == instance_id, WorkItem.state == "pending")
        .values(state="cancelled")
        .returning(WorkItem.id, WorkItem.node_id, WorkItem.kind, WorkItem.attempt)
    )
    return [tuple(r) for r in session.execute(stmt)]
