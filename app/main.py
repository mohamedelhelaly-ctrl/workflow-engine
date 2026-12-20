from contextlib import asynccontextmanager

from fastapi import FastAPI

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


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness only: the process is up. Does not touch the database."""
    return {"status": "ok"}
