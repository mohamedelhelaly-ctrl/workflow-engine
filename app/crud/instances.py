"""Queries only. Never commits."""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.instance import Instance


def create(session: Session, process_name: str, process_version: int, variables: dict) -> Instance:
    """Insert a new running instance and flush so its id is available."""
    inst = Instance(
        process_name=process_name,
        process_version=process_version,
        status="running",
        variables=variables,
        node_states={},
    )
    session.add(inst)
    session.flush()
    session.refresh(inst)  # load server-generated id / created_at
    return inst


def get(session: Session, instance_id: uuid.UUID) -> Instance | None:
    """Plain read, no lock. For GET endpoints only."""
    return session.get(Instance, instance_id)


def get_for_update(session: Session, instance_id: uuid.UUID) -> Instance | None:
    """SELECT ... FOR UPDATE: the per-instance lock every change must take first (golden rule 1).

    populate_existing makes sure we see the freshly locked row, not a stale cached copy.
    """
    stmt = (
        select(Instance)
        .where(Instance.id == instance_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return session.scalars(stmt).first()
