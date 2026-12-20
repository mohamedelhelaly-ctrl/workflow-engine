from fastapi import APIRouter, Body, HTTPException, Response
from pydantic import BaseModel

from app.schemas.definition import DefinitionError
from app.services import definition_loader

router = APIRouter()


class DefinitionOut(BaseModel):
    name: str
    version: int
    created: bool


@router.post("/definitions", response_model=DefinitionOut, status_code=201)
def upload_definition(response: Response, raw: dict = Body(...)):
    """201 if new; 200 if an identical definition already exists; 409 / 422 on errors."""
    try:
        created = definition_loader.register_definition(raw)
    except DefinitionError as e:
        raise HTTPException(status_code=422, detail=e.problems)
    except definition_loader.DefinitionConflict as e:
        raise HTTPException(status_code=409, detail=str(e))
    if not created:
        response.status_code = 200
    return DefinitionOut(name=raw["name"], version=raw["version"], created=created)
