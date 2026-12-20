from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, InterfaceError, OperationalError

from app.config import DEFINITIONS_DIR
from app.routers import definitions, instances, tasks
from app.services.definition_loader import load_definitions


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Any bad definition or version conflict raises here, so the app refuses to start.
    for name, version, created in load_definitions(DEFINITIONS_DIR):
        print(f"definition {name} v{version}: {'loaded' if created else 'already present'}", flush=True)
    yield


app = FastAPI(title="Mini Workflow Engine", lifespan=lifespan)
app.include_router(definitions.router)
app.include_router(instances.router)
app.include_router(tasks.router)


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    """Same 422 shape as FastAPI's default, minus the echoed `input`. Echoing it back would
    crash on values like NaN (not valid JSON) and repeat arbitrarily large bodies."""
    detail = [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": detail})


@app.exception_handler(OperationalError)
@app.exception_handler(InterfaceError)
async def database_unavailable(request: Request, exc: Exception):
    """Connection lost, database restarting, deadlock victim: the request had no effect; retry later."""
    return JSONResponse(status_code=503, content={"detail": "database unavailable, please retry"})


@app.exception_handler(DataError)
async def database_rejected_value(request: Request, exc: Exception):
    """Safety net for a value the input checks missed: the transaction was rolled back."""
    return JSONResponse(status_code=422, content={"detail": "a value was rejected by the database"})


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness only: the process is up. Does not touch the database."""
    return {"status": "ok"}
