"""Queries only. Never commits. History rows are only ever inserted."""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.history import History


def add_event(
    session: Session,
    instance_id: uuid.UUID,
    event_type: str,
    node_id: str | None = None,
    details: dict | None = None,
    actor: str = "engine",
) -> None:
    """Append one history row in the caller's transaction (golden rule 2)."""
    session.add(
        History(
            instance_id=instance_id,
            event_type=event_type,
            node_id=node_id,
            details=details or {},
            actor=actor,
        )
    )


def list_for_instance(session: Session, instance_id: uuid.UUID) -> list[History]:
    stmt = select(History).where(History.instance_id == instance_id).order_by(History.id)
    return list(session.scalars(stmt))
