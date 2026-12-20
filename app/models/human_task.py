from datetime import datetime

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, Text, func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class HumanTask(Base):
    __tablename__ = "human_tasks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('open','completed','escalated','cancelled')", name="ck_human_tasks_status"
        ),
        CheckConstraint(
            "decision IS NULL OR decision IN ('approve','reject')", name="ck_human_tasks_decision"
        ),
        Index("ix_human_tasks_status_role", "status", "role"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instance_id: Mapped[str] = mapped_column(UUID(as_uuid=True), ForeignKey("instances.id"), nullable=False)
    node_id: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="open")
    escalation_level: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    decision: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[str | None] = mapped_column(Text)
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
