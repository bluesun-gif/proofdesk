"""ProofDesk FastAPI application entrypoint."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes.documents import router as documents_router
from app.api.routes.health import router as health_router
from app.api.routes.jobs import router as jobs_router
from app.api.routes.metrics import router as metrics_router
from app.api.routes.reconciliations import router as reconciliations_router
from app.api.routes.search import router as search_router
from app.api.routes.webhooks import router as webhooks_router
from app.config import get_settings
from app.db import models  # noqa: F401
from app.db.base import Base
from app.db.session import engine
from app.logging_config import configure_logging


@asynccontextmanager
async def lifespan(_app: FastAPI):
    configure_logging()
    # Auto-create tables in local SQLite dev mode; PostgreSQL uses Alembic migrations
    if engine.dialect.name == "sqlite":
        Base.metadata.create_all(bind=engine, checkfirst=True)
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="ProofDesk API",
        version=settings.app_version,
        description=(
            "Evidence-grounded AI Document Intelligence System. "
            "Every extracted value is proven from source coords or returned null with a reason."
        ),
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key"],
    )

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next: Any) -> Response:
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response

    app.include_router(health_router)
    app.include_router(documents_router)
    app.include_router(jobs_router)
    app.include_router(search_router)
    app.include_router(reconciliations_router)
    app.include_router(metrics_router)
    app.include_router(webhooks_router)

    @app.get("/", include_in_schema=False)
    def root() -> dict[str, str]:
        return {
            "service": settings.app_name,
            "version": settings.app_version,
            "docs": "/docs",
            "health": "/healthz",
        }

    return app


app = create_app()
