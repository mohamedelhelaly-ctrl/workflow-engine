from datetime import datetime

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, Text,
    UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class WorkItem(Base):
    """The scheduler/queue. Every timer, retry and external call is a row."""

    __tablename__ = "work_items"
    __table_args__ = (
        UniqueConstraint("instance_id", "node_id", "kind", "attempt", name="uq_work_items_identity"),
        CheckConstraint("kind IN ('run','timer')", name="ck_work_items_kind"),
        CheckConstraint(
            "state IN ('pending','claimed','done','cancelled')", name="ck_work_items_state"
        ),
        Index("ix_work_items_due_pending", "due_at", postgresql_where=text("state = 'pending'")),
        Index(
            "ix_work_items_claimed_until",
            "claimed_until",
            postgresql_where=text("state = 'claimed'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instance_id: Mapped[str] = mapped_column(UUID(as_uuid=True), ForeignKey("instances.id"), nullable=False)
    node_id: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    claimed_by: Mapped[str | None] = mapped_column(Text)
    claimed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
