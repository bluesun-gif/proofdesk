"""Health and readiness probe endpoint (`GET /healthz`)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import redis
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.celery_app import celery_app
from app.config import Settings, get_settings
from app.db.session import get_db

router = APIRouter(tags=["health"])


class ServiceStatus(BaseModel):
    status: str
    detail: str | None = None


class HealthResponse(BaseModel):
    service: str
    version: str
    status: str
    timestamp: str
    extraction_mode: str
    extraction_mode_label: str
    llm_model: str | None
    services: dict[str, ServiceStatus]
    queues: list[str]


def _check_database(db: Session) -> ServiceStatus:
    try:
        db.execute(text("SELECT 1"))
        dialect = db.bind.dialect.name if db.bind is not None else "unknown"
        if dialect == "postgresql":
            ext = db.execute(
                text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
            ).scalar()
            pgv = "pgvector enabled" if ext else "pgvector missing"
            return ServiceStatus(status="ok", detail=f"postgresql ({pgv})")
        return ServiceStatus(status="ok", detail=f"{dialect} (no-docker local mode)")
    except Exception as exc:  # pragma: no cover - defensive runtime check
        return ServiceStatus(status="unavailable", detail=str(exc)[:160])


def _check_redis(redis_url: str) -> ServiceStatus:
    try:
        client = redis.Redis.from_url(redis_url, socket_connect_timeout=0.5, socket_timeout=0.5)
        try:
            if client.ping():
                return ServiceStatus(status="ok", detail="connected")
            return ServiceStatus(status="unavailable", detail="ping returned false")
        finally:
            client.close()
    except Exception as exc:
        return ServiceStatus(status="unavailable", detail=type(exc).__name__)


def _check_worker(redis_status: ServiceStatus) -> ServiceStatus:
    if redis_status.status != "ok":
        return ServiceStatus(status="unavailable", detail="waiting for redis broker")
    try:
        inspector = celery_app.control.inspect(timeout=0.5)
        replies: dict[str, Any] | None = inspector.ping()
        if replies:
            return ServiceStatus(
                status="ok",
                detail=f"{len(replies)} worker(s) online",
            )
        return ServiceStatus(status="unavailable", detail="no active celery workers responded")
    except Exception as exc:
        return ServiceStatus(status="unavailable", detail=type(exc).__name__)


@router.get("/healthz", response_model=HealthResponse, summary="System health & readiness")
def healthz(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HealthResponse:
    db_status = _check_database(db)
    redis_status = _check_redis(settings.redis_url)
    worker_status = _check_worker(redis_status)

    mode = settings.active_extraction_mode
    mode_labels = {
        "rules_only": "Rules-Only Mode (No API Key Required)",
        "gemini": "Hybrid Rules + Google Gemini (Free Tier)",
        "ollama": "Hybrid Rules + Local Ollama",
        "openai_compatible": "Hybrid Rules + OpenAI-Compatible Endpoint",
    }

    all_ok = (
        db_status.status == "ok" and redis_status.status == "ok" and worker_status.status == "ok"
    )
    overall = "ok" if all_ok else ("degraded" if db_status.status == "ok" else "error")

    return HealthResponse(
        service=settings.app_name,
        version=settings.app_version,
        status=overall,
        timestamp=datetime.now(UTC).isoformat(),
        extraction_mode=mode,
        extraction_mode_label=mode_labels[mode],
        llm_model=settings.active_llm_model,
        services={
            "api": ServiceStatus(status="ok", detail="FastAPI ready"),
            "database": db_status,
            "redis": redis_status,
            "worker": worker_status,
        },
        queues=["ingest", "ocr", "extract", "validate", "embed", "reconcile"],
    )
