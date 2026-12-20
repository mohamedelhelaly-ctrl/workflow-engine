import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CompleteTaskRequest(BaseModel):
    decision: Literal["approve", "reject"]
    actor: str = Field(min_length=1)
    comment: str | None = None
    variables: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _reject_needs_comment(self):
        if self.decision == "reject" and not (self.comment and self.comment.strip()):
            raise ValueError("a comment is required when the decision is 'reject'")
        return self


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    instance_id: uuid.UUID
    node_id: str
    role: str
    status: str
    escalation_level: int
    decision: str | None
    decided_by: str | None
    comment: str | None
    created_at: datetime
    completed_at: datetime | None
