"""Engine, session factory, transaction helper and the database clock."""
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import DATABASE_URL


class Base(DeclarativeBase):
    pass


engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def transaction() -> Iterator[Session]:
    """One session, one transaction: commit on normal exit, roll back on any exception.

    Only services call this (CRUD never commits).
    """
    with SessionLocal() as session, session.begin():
        yield session


def now(session: Session) -> datetime:
    """The database clock (golden rule 4). Postgres now() = start time of the current
    transaction, so every row written in one transaction shares the same instant."""
    return session.execute(select(func.now())).scalar_one()
