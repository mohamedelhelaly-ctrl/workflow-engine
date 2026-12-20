import uuid

from fastapi import APIRouter, HTTPException

from app.schemas.instance import HistoryEventOut, InstanceOut, StartInstanceRequest
from app.services import engine_service

router = APIRouter()


@router.post("/instances", response_model=InstanceOut, status_code=201)
def start_instance(body: StartInstanceRequest):
    try:
        return engine_service.start_instance(body.process, body.variables, body.version)
    except engine_service.UnknownProcess as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/instances/{instance_id}", response_model=InstanceOut)
def get_instance(instance_id: uuid.UUID):
    try:
        return engine_service.get_instance(instance_id)
    except engine_service.InstanceNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/instances/{instance_id}/history", response_model=list[HistoryEventOut])
def get_history(instance_id: uuid.UUID):
    try:
        return engine_service.get_history(instance_id)
    except engine_service.InstanceNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
