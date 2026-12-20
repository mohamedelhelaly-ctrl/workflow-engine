import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class StartInstanceRequest(BaseModel):
    process: str = Field(min_length=1)
    variables: dict[str, Any] = Field(default_factory=dict)
    version: int | None = Field(default=None, ge=1)


class InstanceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    process_name: str
    process_version: int
    status: str
    variables: dict[str, Any]
    node_states: dict[str, str]
    outcome_reason: str | None
    created_at: datetime
    completed_at: datetime | None


class HistoryEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    at: datetime
    event_type: str
    node_id: str | None
    details: dict[str, Any]
    actor: str
