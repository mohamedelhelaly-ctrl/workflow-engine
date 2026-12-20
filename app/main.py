from fastapi import FastAPI

app = FastAPI(title="Mini Workflow Engine")


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness only: the process is up. Does not touch the database."""
    return {"status": "ok"}
