from typing import Literal

from fastapi import APIRouter, HTTPException

from app.schemas.task import CompleteTaskRequest, TaskOut
from app.services import engine_service
from app.services.conditions import ConditionError

router = APIRouter()


@router.get("/tasks", response_model=list[TaskOut])
def list_tasks(role: str | None = None, status: Literal["open", "completed", "escalated", "cancelled"] = "open"):
    return engine_service.list_tasks(status, role)


@router.post("/tasks/{task_id}/complete", response_model=TaskOut)
def complete_task(task_id: int, body: CompleteTaskRequest):
    try:
        return engine_service.complete_task(task_id, body.decision, body.actor, body.comment, body.variables)
    except engine_service.TaskNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except engine_service.TaskNotOpen as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ConditionError as e:  # a gateway condition failed: nothing changed, retry with the missing variables
        raise HTTPException(status_code=422, detail=str(e))
