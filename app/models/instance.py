import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, Text, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.mutable import MutableDict
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Instance(Base):
    __tablename__ = "instances"
    __table_args__ = (
        ForeignKeyConstraint(
            ["process_name", "process_version"],
            ["process_definitions.name", "process_definitions.version"],
        ),
        CheckConstraint(
            "status IN ('running','approved','rejected','failed','cancelled')",
            name="ck_instances_status",
        ),
        Index("ix_instances_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    process_name: Mapped[str] = mapped_column(Text, nullable=False)
    process_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="running")
    # MutableDict only tracks top-level key changes. Golden rule 5: still prefer
    # reassigning a fresh dict; never mutate nested values in place.
    variables: Mapped[dict] = mapped_column(
        MutableDict.as_mutable(JSONB), nullable=False, server_default=text("'{}'::jsonb")
    )
    node_states: Mapped[dict] = mapped_column(
        MutableDict.as_mutable(JSONB), nullable=False, server_default=text("'{}'::jsonb")
    )
    outcome_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
