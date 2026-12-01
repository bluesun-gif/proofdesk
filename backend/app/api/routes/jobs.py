"""REST API routes for processing jobs, event logs, and failed-job retries."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import Document, FileRecord, Job, JobEvent
from app.db.session import get_db
from app.pipeline.service import get_storage, ingest_and_process_file
from app.security import require_write_auth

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
