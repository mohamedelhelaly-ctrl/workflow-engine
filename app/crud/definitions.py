"""Queries only. Never commits (the calling service owns the transaction)."""
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.process_definition import ProcessDefinition


def get(session: Session, name: str, version: int) -> ProcessDefinition | None:
    return session.get(ProcessDefinition, (name, version))


def get_latest(session: Session, name: str) -> ProcessDefinition | None:
    stmt = (
        select(ProcessDefinition)
        .where(ProcessDefinition.name == name)
        .order_by(ProcessDefinition.version.desc())
        .limit(1)
    )
    return session.scalars(stmt).first()


def insert_if_absent(session: Session, name: str, version: int, body: dict) -> bool:
    """Insert the row unless (name, version) exists. True if inserted.

    ON CONFLICT DO NOTHING makes two processes loading at once safe: one inserts,
    the other gets False and then compares bodies. Rows are never updated.
    """
    stmt = (
        pg_insert(ProcessDefinition)
        .values(name=name, version=version, body=body)
        .on_conflict_do_nothing(index_elements=["name", "version"])
        .returning(ProcessDefinition.name)
    )
    return session.execute(stmt).first() is not None
