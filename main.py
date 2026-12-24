"""FastAPI entry point for the LLM-powered query-retrieval system."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import Response

from api.routes import router as query_router
from utils.db_utils import init_db

load_dotenv()


def _db_init_enabled() -> bool:
    return os.getenv("SKIP_DB_INIT", "").strip().lower() not in {"1", "true", "yes"}


def create_app() -> FastAPI:
    """Build the application; table initialization runs during startup, not import."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if _db_init_enabled():
            # Fail fast with a clear error if the database is unreachable.
            init_db()
        yield

    app = FastAPI(
        title="LLM-Powered Query Retrieval System",
        description="Ask natural language questions on legal, insurance, HR documents.",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.include_router(query_router, prefix="/hackrx", tags=["Query API"])

    @app.get("/")
    def home():
        return {"message": "LLM Query-Retrieval System is live"}

    @app.head("/")
    def home_head():
        # HEAD endpoint so uptime monitors do not receive 405.
        return Response(status_code=200)

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8080"))
    host = os.environ.get("HOST", "0.0.0.0")
    uvicorn.run(app, host=host, port=port)
