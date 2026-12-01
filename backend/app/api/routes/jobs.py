"""REST API routes for processing jobs, event logs, and failed-job retries."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Any

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import Document, FileRecord, Job, JobEvent
from app.db.session import SessionLocal, get_db
from app.pipeline.service import get_storage, ingest_and_process_file
from app.security import require_write_auth
from app.tasks.pipeline import job_pubsub_channel

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"])


@router.get("/{job_id}", summary="Get job progress and processing history events")
def get_job(job_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    events = db.execute(select(JobEvent).where(JobEvent.job_id == job.id).order_by(JobEvent.id.asc())).scalars().all()

    return {
        "id": job.id,
        "document_id": job.document_id,
        "job_type": job.job_type,
        "status": job.status,
        "total_pages": job.total_pages,
        "processed_pages": job.processed_pages,
        "failed_pages": job.failed_pages,
        "error_message": job.error_message,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "created_at": job.created_at.isoformat(),
        "events": [
            {
                "id": e.id,
                "stage": e.stage,
                "level": e.level,
                "message": e.message,
                "payload": e.payload,
                "created_at": e.created_at.isoformat(),
            }
            for e in events
        ],
    }


def _sse_frame(event_name: str, data: dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(data)}\n\n"


@router.get("/{job_id}/events", summary="Stream real-time per-page job progress via Server-Sent Events (SSE)")
async def stream_job_events(
    job_id: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> StreamingResponse:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    initial_snapshot = {
        "job_id": job.id,
        "status": job.status,
        "total_pages": job.total_pages,
        "processed_pages": job.processed_pages,
        "failed_pages": job.failed_pages,
        "pct": round((job.processed_pages / max(1, job.total_pages)) * 100.0, 1) if job.total_pages else 0.0,
        "document_id": job.document_id,
        "error_message": job.error_message,
        "done": job.status in {"succeeded", "partial_success", "failed"},
    }
    existing_events = (
        db.execute(select(JobEvent).where(JobEvent.job_id == job.id).order_by(JobEvent.id.asc())).scalars().all()
    )
    replay = [
        {
            "id": e.id,
            "job_id": job.id,
            "stage": e.stage,
            "level": e.level,
            "message": e.message,
            "payload": e.payload,
            "created_at": e.created_at.isoformat(),
        }
        for e in existing_events
    ]
    is_postgres = (db.bind.dialect.name if db.bind is not None else "sqlite") == "postgresql"

    async def _event_generator() -> AsyncGenerator[str, None]:
        yield _sse_frame("snapshot", initial_snapshot)
        for ev in replay:
            yield _sse_frame("progress", ev)

        if initial_snapshot["done"]:
            yield _sse_frame("done", initial_snapshot)
            return

        # Subscribe to Redis Pub/Sub when running with Celery/Redis, with periodic DB fallback check
        r_client: aioredis.Redis | None = None
        pubsub: Any = None
        try:
            if is_postgres:
                r_client = aioredis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=2.0)
                pubsub = r_client.pubsub()
                await pubsub.subscribe(job_pubsub_channel(job_id))
        except Exception:
            pubsub = None

        last_processed = initial_snapshot["processed_pages"]
        last_status = initial_snapshot["status"]
        max_wait_cycles = 3600  # up to 30 minutes at 0.5s intervals (supports large scanned-OCR fan-outs)

        try:
            for _ in range(max_wait_cycles):
                if pubsub is not None:
                    try:
                        msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
                    except Exception:
                        msg = None
                    if msg and msg.get("type") == "message":
                        try:
                            payload = json.loads(str(msg["data"]))
                        except json.JSONDecodeError:
                            payload = {"message": str(msg["data"])}
                        ev_name = "done" if payload.get("done") else "progress"
                        yield _sse_frame(ev_name, payload)
                        if payload.get("done"):
                            return
                        continue
                else:
                    await asyncio.sleep(0.5)

                # Periodic authoritative DB check so late subscribers never miss completion
                check_db = SessionLocal()
                try:
                    fresh = check_db.get(Job, job_id)
                    if fresh is None:
                        return
                    if fresh.processed_pages != last_processed or fresh.status != last_status:
                        last_processed = fresh.processed_pages
                        last_status = fresh.status
                        done = fresh.status in {"succeeded", "partial_success", "failed"}
                        snap = {
                            "job_id": fresh.id,
                            "status": fresh.status,
                            "total_pages": fresh.total_pages,
                            "processed_pages": fresh.processed_pages,
                            "failed_pages": fresh.failed_pages,
                            "pct": round((fresh.processed_pages / max(1, fresh.total_pages)) * 100.0, 1)
                            if fresh.total_pages
                            else (100.0 if done else 0.0),
                            "document_id": fresh.document_id,
                            "error_message": fresh.error_message,
                            "done": done,
                        }
                        yield _sse_frame("done" if done else "progress", snap)
                        if done:
                            return
                finally:
                    check_db.close()
        finally:
            if pubsub is not None:
                try:
                    await pubsub.unsubscribe(job_pubsub_channel(job_id))
                    await pubsub.close()
                except Exception:
                    pass
            if r_client is not None:
                try:
                    await r_client.close()
                except Exception:
                    pass

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{job_id}/retry", summary="Reprocess a failed job")
def retry_job(
    job_id: str,
    _actor: str = Depends(require_write_auth),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if not job.document_id:
        raise HTTPException(status_code=400, detail="Job has no linked document to retry")

    doc = db.get(Document, job.document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Linked document not found")
    file_rec = db.get(FileRecord, doc.file_id)
    if file_rec is None:
        raise HTTPException(status_code=404, detail="Linked file record not found")

    storage = get_storage(settings)
    if not storage.exists(file_rec.storage_key):
        raise HTTPException(status_code=404, detail="Original uploaded file no longer in storage")

    raw_bytes = storage.read_bytes(file_rec.storage_key)
    res = ingest_and_process_file(
        db,
        file_bytes=raw_bytes,
        filename=file_rec.original_filename,
        storage=storage,
        settings=settings,
        allow_duplicate_file=True,
    )
    return {"retried_from_job_id": job.id, "result": res}


@router.post("/retry-failed", summary="Reprocess all failed jobs")
def retry_failed_jobs(
    _actor: str = Depends(require_write_auth),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    failed_jobs = db.execute(select(Job).where(Job.status == "failed")).scalars().all()
    storage = get_storage(settings)
    retried: list[dict[str, Any]] = []

    for job in failed_jobs:
        if not job.document_id:
            continue
        doc = db.get(Document, job.document_id)
        if not doc:
            continue
        file_rec = db.get(FileRecord, doc.file_id)
        if not file_rec or not storage.exists(file_rec.storage_key):
            continue
        raw_bytes = storage.read_bytes(file_rec.storage_key)
        res = ingest_and_process_file(
            db,
            file_bytes=raw_bytes,
            filename=file_rec.original_filename,
            storage=storage,
            settings=settings,
            allow_duplicate_file=True,
        )
        retried.append({"old_job_id": job.id, "new_job_id": res["job_id"], "status": res["status"]})

    return {"retried_count": len(retried), "items": retried}
