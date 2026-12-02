"""Celery page-level fan-out tasks (group + chord) with Redis Pub/Sub SSE progress streaming."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import redis
from celery import chord, group
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.celery_app import celery_app
from app.config import Settings, get_settings
from app.db.models import Document, Embedding, Extraction, FileRecord, Job, JobEvent, Page
from app.db.session import SessionLocal
from app.pipeline.extractor import extract_invoice_from_pages, extract_invoice_from_spreadsheet
from app.pipeline.parsers.pdf_parser import (
    inspect_pdf_preflight,
    parse_pdf_page_range,
    split_pages_into_invoices,
)
from app.pipeline.parsers.router import parse_file_bytes
from app.pipeline.search_index import build_searchable_text, embed_texts
from app.pipeline.service import _load_existing_fingerprints, _persist_extraction_and_validation, get_storage
from app.pipeline.types import ParsedPage, WordBox
from app.pipeline.validator import ExistingInvoiceFingerprint
from app.pipeline.webhooks import emit_document_webhooks
from app.security import detect_mime_from_bytes, sanitize_filename
from app.storage.base import StorageBackend

logger = logging.getLogger(__name__)

DEFAULT_CHUNK_SIZE = 25
AUTO_FANOUT_PAGE_THRESHOLD = 12


def job_pubsub_channel(job_id: str) -> str:
    return f"proofdesk:job:{job_id}"


_REDIS_CLIENTS: dict[str, redis.Redis] = {}


def publish_job_progress(redis_url: str, job_id: str, payload: dict[str, Any]) -> None:
    """Best-effort publish of job progress JSON to Redis Pub/Sub using a pooled client."""
    try:
        client = _REDIS_CLIENTS.get(redis_url)
        if client is None:
            client = redis.Redis.from_url(redis_url, socket_connect_timeout=0.2, socket_timeout=0.2)
            _REDIS_CLIENTS[redis_url] = client
        client.publish(job_pubsub_channel(job_id), json.dumps(payload))
    except Exception:
        # Never fail document processing if Redis pub/sub is unavailable (e.g. unit tests)
        pass


def process_page_chunk_core(
    db: Session,
    *,
    job_id: str,
    file_id: str,
    start_page: int,
    end_page: int,
    storage: StorageBackend,
    settings: Settings,
    render_preview_images: bool = False,
) -> dict[str, Any]:
    """Core logic for parsing one inclusive page slice and updating Job progress atomically."""
    file_rec = db.get(FileRecord, file_id)
    if file_rec is None:
        raise ValueError(f"FileRecord {file_id} not found")
    pdf_bytes = storage.read_bytes(file_rec.storage_key)

    pages, warnings, failed_count = parse_pdf_page_range(
        pdf_bytes,
        start_page=start_page,
        end_page=end_page,
        render_preview_images=render_preview_images,
    )

    ok_count = 0
    for p in pages:
        if p.status == "ok":
            ok_count += 1
        img_key: str | None = None
        if p.image_bytes:
            img_key = storage.save_bytes(p.image_bytes, suffix=".png")

        existing = db.execute(
            select(Page).where(Page.file_id == file_id, Page.page_number == p.page_number)
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                Page(
                    file_id=file_id,
                    page_number=p.page_number,
                    width=p.width,
                    height=p.height,
                    text_content=p.text,
                    word_boxes_json=[w.model_dump() for w in p.words],
                    ocr_used=p.ocr_used,
                    ocr_confidence=p.ocr_confidence,
                    image_storage_key=img_key,
                    status=p.status,
                    error_message=p.error_message,
                )
            )
        else:
            existing.width = p.width
            existing.height = p.height
            existing.text_content = p.text
            existing.word_boxes_json = [w.model_dump() for w in p.words]
            existing.ocr_used = p.ocr_used
            existing.ocr_confidence = p.ocr_confidence
            if img_key:
                existing.image_storage_key = img_key
            existing.status = p.status
            existing.error_message = p.error_message

    db.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(
            processed_pages=Job.processed_pages + len(pages),
            failed_pages=Job.failed_pages + failed_count,
        )
    )
    db.flush()

    job = db.get(Job, job_id)
    processed = job.processed_pages if job else len(pages)
    total = job.total_pages if job else len(pages)
    failed_total = job.failed_pages if job else failed_count
    pct = round((processed / max(1, total)) * 100.0, 1)

    msg = f"Parsed pages {start_page}-{end_page} ({processed}/{total}, {pct}%)"
    level = "warning" if failed_count > 0 else "info"
    db.add(
        JobEvent(
            job_id=job_id,
            stage="ocr",
            level=level,
            message=msg,
            payload={
                "start_page": start_page,
                "end_page": end_page,
                "processed_pages": processed,
                "total_pages": total,
                "failed_pages": failed_total,
                "pct": pct,
                "warnings": warnings[:5],
            },
        )
    )
    db.commit()

    publish_job_progress(
        settings.redis_url,
        job_id,
        {
            "event": "progress",
            "job_id": job_id,
            "stage": "ocr",
            "status": "running",
            "processed_pages": processed,
            "total_pages": total,
            "failed_pages": failed_total,
            "pct": pct,
            "message": msg,
            "done": False,
        },
    )

    return {
        "start_page": start_page,
        "end_page": end_page,
        "ok": ok_count,
        "failed": failed_count,
    }


def finalize_fanout_core(
    db: Session,
    *,
    job_id: str,
    file_id: str,
    settings: Settings,
    force_rules_only: bool = True,
    batch_embed: bool = True,
) -> dict[str, Any]:
    """Chord callback: split all parsed pages into invoices, extract, validate, and batch-index."""
    file_rec = db.get(FileRecord, file_id)
    job = db.get(Job, job_id)
    if file_rec is None or job is None:
        raise ValueError(f"Missing file ({file_id}) or job ({job_id}) during finalization")

    page_rows = db.execute(select(Page).where(Page.file_id == file_id).order_by(Page.page_number.asc())).scalars().all()

    parsed_pages: list[ParsedPage] = []
    for pr in page_rows:
        words = [WordBox(**w) for w in (pr.word_boxes_json or []) if isinstance(w, dict)]
        parsed_pages.append(
            ParsedPage(
                page_number=pr.page_number,
                width=float(pr.width or 0.0),
                height=float(pr.height or 0.0),
                text=pr.text_content or "",
                words=words,
                ocr_used=bool(pr.ocr_used),
                ocr_confidence=pr.ocr_confidence,
                status="ok" if pr.status == "ok" else "failed",
                error_message=pr.error_message,
            )
        )

    if not parsed_pages or all(p.status == "failed" for p in parsed_pages):
        err_msg = "All pages failed during fan-out parsing"
        doc = Document(
            file_id=file_id,
            status="failed",
            failure_reason=err_msg,
            extraction_mode="rules_only",
        )
        db.add(doc)
        db.flush()
        job.document_id = doc.id
        job.status = "failed"
        job.error_message = err_msg
        job.finished_at = datetime.now(UTC)
        db.add(JobEvent(job_id=job_id, stage="complete", level="error", message=err_msg))
        db.commit()
        publish_job_progress(
            settings.redis_url,
            job_id,
            {
                "event": "done",
                "job_id": job_id,
                "stage": "complete",
                "status": "failed",
                "processed_pages": job.processed_pages,
                "total_pages": job.total_pages,
                "failed_pages": job.failed_pages,
                "pct": 100.0,
                "message": err_msg,
                "done": True,
            },
        )
        emit_document_webhooks(db, [doc], job_id=job_id, settings=settings)
        return {"job_id": job_id, "status": "failed", "document_ids": [doc.id]}

    page_groups = split_pages_into_invoices(parsed_pages)
    publish_job_progress(
        settings.redis_url,
        job_id,
        {
            "event": "progress",
            "job_id": job_id,
            "stage": "extract",
            "status": "running",
            "processed_pages": job.processed_pages,
            "total_pages": job.total_pages,
            "failed_pages": job.failed_pages,
            "pct": 95.0,
            "message": f"Detected {len(page_groups)} invoice(s) across {len(parsed_pages)} page(s); extracting...",
            "done": False,
        },
    )

    created_docs: list[tuple[Document, Extraction, str]] = []
    parent_id: str | None = None
    existing_fps = _load_existing_fingerprints(db)

    for inv_idx, grp in enumerate(page_groups):
        p_start = grp[0].page_number
        p_end = grp[-1].page_number
        raw_text = "\n\n".join(p.text for p in grp if p.status == "ok" and p.text)
        doc = Document(
            file_id=file_id,
            parent_document_id=parent_id if inv_idx > 0 else None,
            invoice_index=inv_idx,
            page_start=p_start,
            page_end=p_end,
            status="processing",
            raw_text=raw_text,
        )
        db.add(doc)
        db.flush()
        if inv_idx == 0:
            parent_id = doc.id

        result = extract_invoice_from_pages(grp, force_rules_only=force_rules_only)
        # Persist without per-doc embedding so we can batch-embed in fast 32-doc chunks!
        ext, _issues, _nr = _persist_extraction_and_validation(
            db,
            doc,
            file_rec.sha256,
            result,
            compute_embedding=False,
            existing_fingerprints=existing_fps,
        )
        existing_fps.append(
            ExistingInvoiceFingerprint(
                document_id=doc.id,
                file_id=file_id,
                file_sha256=file_rec.sha256,
                invoice_number=ext.invoice_number,
                supplier_name=ext.supplier_name,
                invoice_date=ext.invoice_date,
                total=ext.total,
            )
        )
        searchable = build_searchable_text(doc, ext, result=result)
        created_docs.append((doc, ext, searchable))

        # Commit periodically on huge 500-invoice PDFs to keep transaction RAM flat
        if (inv_idx + 1) % 50 == 0:
            db.commit()

    db.commit()

    # Batch-generate embeddings cleanly in chunks of 32
    if batch_embed and created_docs:
        for b_start in range(0, len(created_docs), 32):
            batch = created_docs[b_start : b_start + 32]
            texts = [item[2] for item in batch]
            vectors, model_name = embed_texts(texts)
            for (doc, _ext, txt), vec in zip(batch, vectors, strict=False):
                db.add(
                    Embedding(
                        document_id=doc.id,
                        chunk_index=0,
                        content_text=txt[:4000],
                        embedding=vec,
                        model_name=model_name,
                    )
                )
            db.commit()

    if created_docs:
        job.document_id = created_docs[0][0].id
    job.status = "partial_success" if job.failed_pages > 0 else "succeeded"
    job.finished_at = datetime.now(UTC)
    final_msg = (
        f"Completed {len(parsed_pages)} page(s) -> split into {len(created_docs)} invoice document(s) "
        f"({job.failed_pages} failed page(s))"
    )
    db.add(
        JobEvent(
            job_id=job_id,
            stage="complete",
            level="warning" if job.failed_pages > 0 else "info",
            message=final_msg,
            payload={
                "invoice_count": len(created_docs),
                "total_pages": len(parsed_pages),
                "failed_pages": job.failed_pages,
                "first_document_id": created_docs[0][0].id if created_docs else None,
            },
        )
    )
    db.commit()

    publish_job_progress(
        settings.redis_url,
        job_id,
        {
            "event": "done",
            "job_id": job_id,
            "stage": "complete",
            "status": job.status,
            "processed_pages": job.processed_pages,
            "total_pages": job.total_pages,
            "failed_pages": job.failed_pages,
            "pct": 100.0,
            "invoice_count": len(created_docs),
            "first_document_id": created_docs[0][0].id if created_docs else None,
            "message": final_msg,
            "done": True,
        },
    )
    emit_document_webhooks(db, [d for d, _, _ in created_docs], job_id=job_id, settings=settings)

    return {
        "job_id": job_id,
        "status": job.status,
        "invoice_count": len(created_docs),
        "document_ids": [d.id for d, _, _ in created_docs[:20]],
    }


@celery_app.task(name="proofdesk.pipeline.process_page_chunk", queue="ocr", bind=True, max_retries=2)
def process_page_chunk_task(
    self: Any,
    job_id: str,
    file_id: str,
    start_page: int,
    end_page: int,
    render_preview_images: bool = False,
) -> dict[str, Any]:
    settings = get_settings()
    storage = get_storage(settings)
    db = SessionLocal()
    try:
        return process_page_chunk_core(
            db,
            job_id=job_id,
            file_id=file_id,
            start_page=start_page,
            end_page=end_page,
            storage=storage,
            settings=settings,
            render_preview_images=render_preview_images,
        )
    except Exception as exc:
        db.rollback()
        logger.exception("Chunk %s-%s failed on job %s", start_page, end_page, job_id)
        raise self.retry(exc=exc, countdown=2 * (self.request.retries + 1)) from exc
    finally:
        db.close()


@celery_app.task(name="proofdesk.pipeline.finalize_fanout", queue="extract", bind=True)
def finalize_fanout_task(
    self: Any,
    _chunk_results: list[dict[str, Any]],
    job_id: str,
    file_id: str,
    force_rules_only: bool = True,
) -> dict[str, Any]:
    settings = get_settings()
    db = SessionLocal()
    try:
        return finalize_fanout_core(
            db,
            job_id=job_id,
            file_id=file_id,
            settings=settings,
            force_rules_only=force_rules_only,
            batch_embed=True,
        )
    finally:
        db.close()


def enqueue_pdf_fanout_job(
    db: Session,
    *,
    file_bytes: bytes,
    filename: str,
    storage: StorageBackend | None = None,
    settings: Settings | None = None,
    force_rules_only: bool = False,
    allow_duplicate_file: bool = False,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    inline: bool = False,
) -> dict[str, Any]:
    """Store PDF, preflight page count, and dispatch Celery page-level fan-out chord (or run inline)."""
    cfg = settings or get_settings()
    store = storage or get_storage(cfg)
    safe_name = sanitize_filename(filename)
    size_bytes = len(file_bytes)
    sha256 = hashlib.sha256(file_bytes).hexdigest()

    # Check upload size limit
    max_bytes = cfg.max_upload_mb * 1024 * 1024
    if size_bytes > max_bytes:
        err = f"File exceeds maximum upload limit of {cfg.max_upload_mb} MB"
        file_rec = FileRecord(
            sha256=f"oversized-{sha256[:54]}",
            original_filename=safe_name,
            storage_key=f"rejected/{sha256[:16]}",
            detected_mime="application/octet-stream",
            file_size_bytes=size_bytes,
            page_count=0,
        )
        db.add(file_rec)
        db.flush()
        doc = Document(file_id=file_rec.id, status="failed", failure_reason=err)
        db.add(doc)
        db.flush()
        job = Job(
            document_id=doc.id,
            job_type="ingest",
            status="failed",
            error_message=err,
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
        )
        db.add(job)
        db.commit()
        return {
            "file_id": file_rec.id,
            "job_id": job.id,
            "document_ids": [doc.id],
            "status": "failed",
            "failure_reason": err,
            "idempotent_reuse": False,
            "async_fanout": False,
        }

    existing_file = db.execute(select(FileRecord).where(FileRecord.sha256 == sha256)).scalar_one_or_none()
    if existing_file is not None and not allow_duplicate_file:
        existing_docs = db.execute(select(Document).where(Document.file_id == existing_file.id)).scalars().all()
        existing_job = (
            db.execute(
                select(Job).where(Job.document_id.in_([d.id for d in existing_docs])).order_by(Job.created_at.desc())
            )
            .scalars()
            .first()
            if existing_docs
            else None
        )
        return {
            "file_id": existing_file.id,
            "job_id": existing_job.id if existing_job else None,
            "document_ids": [d.id for d in existing_docs[:50]],
            "total_documents": len(existing_docs),
            "status": existing_docs[0].status if existing_docs else "processing",
            "failure_reason": existing_docs[0].failure_reason if existing_docs else None,
            "idempotent_reuse": True,
            "async_fanout": False,
        }

    num_pages, preflight_err = inspect_pdf_preflight(file_bytes)
    suffix = Path(safe_name).suffix or ".pdf"
    storage_key = store.save_bytes(file_bytes, suffix=suffix)
    stored_sha = sha256 if existing_file is None else f"{sha256[:56]}-{storage_key[-7:]}"
    detected_mime = detect_mime_from_bytes(file_bytes[:4096], filename=safe_name) or "application/pdf"

    file_rec = FileRecord(
        sha256=stored_sha,
        original_filename=safe_name,
        storage_key=storage_key,
        detected_mime=detected_mime,
        file_size_bytes=size_bytes,
        page_count=num_pages,
    )
    db.add(file_rec)
    db.flush()

    if preflight_err:
        doc = Document(file_id=file_rec.id, status="failed", failure_reason=preflight_err)
        db.add(doc)
        db.flush()
        job = Job(
            document_id=doc.id,
            job_type="ingest",
            status="failed",
            error_message=preflight_err,
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
        )
        db.add(job)
        db.flush()
        db.add(JobEvent(job_id=job.id, stage="ingest", level="error", message=preflight_err))
        db.commit()
        return {
            "file_id": file_rec.id,
            "job_id": job.id,
            "document_ids": [doc.id],
            "status": "failed",
            "failure_reason": preflight_err,
            "idempotent_reuse": False,
            "async_fanout": False,
        }

    job = Job(
        job_type="ingest_fanout",
        status="running",
        total_pages=num_pages,
        processed_pages=0,
        failed_pages=0,
        started_at=datetime.now(UTC),
    )
    db.add(job)
    db.flush()

    chunks: list[tuple[int, int]] = []
    for s in range(1, num_pages + 1, max(1, chunk_size)):
        chunks.append((s, min(num_pages, s + chunk_size - 1)))

    db.add(
        JobEvent(
            job_id=job.id,
            stage="ingest",
            level="info",
            message=f"Dispatched {num_pages} page(s) across {len(chunks)} Celery chunk(s) (chunk_size={chunk_size})",
            payload={"total_pages": num_pages, "chunks": len(chunks), "chunk_size": chunk_size},
        )
    )
    db.commit()

    render_previews = num_pages <= 20

    if inline:
        for s_p, e_p in chunks:
            process_page_chunk_core(
                db,
                job_id=job.id,
                file_id=file_rec.id,
                start_page=s_p,
                end_page=e_p,
                storage=store,
                settings=cfg,
                render_preview_images=render_previews,
            )
        fin = finalize_fanout_core(
            db,
            job_id=job.id,
            file_id=file_rec.id,
            settings=cfg,
            force_rules_only=force_rules_only,
            batch_embed=True,
        )
        return {
            "file_id": file_rec.id,
            "job_id": job.id,
            "document_ids": fin.get("document_ids", []),
            "total_pages": num_pages,
            "status": fin.get("status", "succeeded"),
            "failure_reason": None,
            "idempotent_reuse": False,
            "async_fanout": True,
        }

    # Dispatch real Celery group + chord across workers
    header = group(process_page_chunk_task.s(job.id, file_rec.id, s_p, e_p, render_previews) for s_p, e_p in chunks)
    callback = finalize_fanout_task.s(job.id, file_rec.id, force_rules_only)
    async_res = chord(header)(callback)
    job.celery_task_id = str(async_res.id)
    db.commit()

    publish_job_progress(
        cfg.redis_url,
        job.id,
        {
            "event": "progress",
            "job_id": job.id,
            "stage": "ingest",
            "status": "running",
            "processed_pages": 0,
            "total_pages": num_pages,
            "failed_pages": 0,
            "pct": 0.0,
            "message": f"Queued {num_pages} page(s) across {len(chunks)} worker chunk(s)",
            "done": False,
        },
    )

    return {
        "file_id": file_rec.id,
        "job_id": job.id,
        "celery_task_id": job.celery_task_id,
        "document_ids": [],
        "total_pages": num_pages,
        "chunks": len(chunks),
        "status": "running",
        "failure_reason": None,
        "idempotent_reuse": False,
        "async_fanout": True,
        "queued": True,
    }


def process_stored_file_core(
    db: Session,
    *,
    job_id: str,
    file_id: str,
    storage: StorageBackend,
    settings: Settings,
    force_rules_only: bool = False,
    render_preview_images: bool = True,
) -> dict[str, Any]:
    """Background worker core: parse ANY stored file (PDF/IMG/TIFF/XLSX/XLS/CSV), extract, ground, validate, index."""
    file_rec = db.get(FileRecord, file_id)
    job = db.get(Job, job_id)
    if file_rec is None or job is None:
        raise ValueError(f"Missing file ({file_id}) or job ({job_id}) during ingestion")

    job.status = "running"
    job.started_at = job.started_at or datetime.now(UTC)
    db.commit()

    publish_job_progress(
        settings.redis_url,
        job_id,
        {
            "event": "progress",
            "job_id": job_id,
            "stage": "parse",
            "status": "running",
            "processed_pages": 0,
            "total_pages": job.total_pages or 1,
            "failed_pages": 0,
            "pct": 15.0,
            "message": f"Parsing & running OCR on '{file_rec.original_filename}'...",
            "done": False,
        },
    )

    file_bytes = storage.read_bytes(file_rec.storage_key)
    parsed = parse_file_bytes(
        file_bytes,
        filename=file_rec.original_filename,
        render_preview_images=render_preview_images,
    )
    file_rec.detected_mime = parsed.detected_mime
    file_rec.page_count = parsed.page_count
    job.total_pages = max(1, parsed.page_count)

    if parsed.status == "failed":
        doc = Document(
            file_id=file_rec.id,
            status="failed",
            failure_reason=parsed.failure_reason or "File processing failed",
            extraction_mode="rules_only",
        )
        db.add(doc)
        db.flush()
        job.document_id = doc.id
        job.status = "failed"
        job.error_message = doc.failure_reason
        job.finished_at = datetime.now(UTC)
        db.add(JobEvent(job_id=job_id, stage="parse", level="error", message=doc.failure_reason or "Parse failed"))
        db.commit()
        publish_job_progress(
            settings.redis_url,
            job_id,
            {
                "event": "done",
                "job_id": job_id,
                "stage": "parse",
                "status": "failed",
                "processed_pages": 0,
                "total_pages": job.total_pages,
                "failed_pages": 1,
                "pct": 100.0,
                "first_document_id": doc.id,
                "document_ids": [doc.id],
                "error_message": doc.failure_reason,
                "message": doc.failure_reason or "File processing failed",
                "done": True,
            },
        )
        emit_document_webhooks(db, [doc], job_id=job_id, settings=settings)
        return {
            "file_id": file_rec.id,
            "job_id": job_id,
            "document_ids": [doc.id],
            "status": "failed",
            "failure_reason": doc.failure_reason,
            "idempotent_reuse": False,
            "queued": False,
            "async_fanout": False,
        }

    ok_pages = 0
    failed_pages = 0
    for p in parsed.pages:
        img_key: str | None = None
        if p.image_bytes:
            img_key = storage.save_bytes(p.image_bytes, suffix=".png")
        db.add(
            Page(
                file_id=file_rec.id,
                page_number=p.page_number,
                width=p.width,
                height=p.height,
                text_content=p.text,
                word_boxes_json=[wb.model_dump() for wb in p.words],
                ocr_used=p.ocr_used,
                ocr_confidence=p.ocr_confidence,
                image_storage_key=img_key,
                status=p.status,
                error_message=p.error_message,
            )
        )
        if p.status == "ok":
            ok_pages += 1
        else:
            failed_pages += 1

    job.processed_pages = ok_pages if parsed.pages else max(1, parsed.page_count)
    job.failed_pages = failed_pages
    db.add(
        JobEvent(
            job_id=job_id,
            stage="parse",
            level="warning" if failed_pages > 0 else "info",
            message=f"Parsed {job.processed_pages} page(s)/sheet(s), {failed_pages} failed",
            payload={"warnings": parsed.warnings},
        )
    )
    db.commit()

    publish_job_progress(
        settings.redis_url,
        job_id,
        {
            "event": "progress",
            "job_id": job_id,
            "stage": "extract",
            "status": "running",
            "processed_pages": job.processed_pages,
            "total_pages": job.total_pages,
            "failed_pages": failed_pages,
            "pct": 65.0,
            "message": f"Extracting, grounding & validating '{file_rec.original_filename}'...",
            "done": False,
        },
    )

    created_docs: list[Document] = []
    if parsed.spreadsheet_invoices:
        for inv_idx, s_inv in enumerate(parsed.spreadsheet_invoices):
            doc = Document(
                file_id=file_rec.id,
                invoice_index=inv_idx,
                page_start=s_inv.row_start,
                page_end=s_inv.row_end,
                status="processing",
                raw_text=s_inv.raw_text,
            )
            db.add(doc)
            db.flush()
            result = extract_invoice_from_spreadsheet(s_inv)
            _persist_extraction_and_validation(db, doc, file_rec.sha256, result)
            created_docs.append(doc)
    else:
        page_groups = split_pages_into_invoices(parsed.pages)
        parent_id: str | None = None
        for inv_idx, grp in enumerate(page_groups):
            p_start = grp[0].page_number
            p_end = grp[-1].page_number
            raw_text = "\n\n".join(p.text for p in grp if p.status == "ok" and p.text)
            doc = Document(
                file_id=file_rec.id,
                parent_document_id=parent_id if inv_idx > 0 else None,
                invoice_index=inv_idx,
                page_start=p_start,
                page_end=p_end,
                status="processing",
                raw_text=raw_text,
            )
            db.add(doc)
            db.flush()
            if inv_idx == 0:
                parent_id = doc.id

            result = extract_invoice_from_pages(grp, force_rules_only=force_rules_only)
            _persist_extraction_and_validation(db, doc, file_rec.sha256, result)
            created_docs.append(doc)

    if created_docs:
        job.document_id = created_docs[0].id
    job.status = "partial_success" if failed_pages > 0 or parsed.warnings else "succeeded"
    job.finished_at = datetime.now(UTC)
    final_msg = f"Created {len(created_docs)} invoice document(s) ({job.status})"
    db.add(
        JobEvent(
            job_id=job_id,
            stage="complete",
            level="warning" if failed_pages > 0 else "info",
            message=final_msg,
            payload={"document_ids": [d.id for d in created_docs]},
        )
    )
    db.commit()

    publish_job_progress(
        settings.redis_url,
        job_id,
        {
            "event": "done",
            "job_id": job_id,
            "stage": "complete",
            "status": job.status,
            "processed_pages": job.processed_pages,
            "total_pages": job.total_pages,
            "failed_pages": job.failed_pages,
            "pct": 100.0,
            "invoice_count": len(created_docs),
            "first_document_id": created_docs[0].id if created_docs else None,
            "document_ids": [d.id for d in created_docs[:50]],
            "message": final_msg,
            "done": True,
        },
    )
    emit_document_webhooks(db, created_docs, job_id=job_id, settings=settings)

    return {
        "file_id": file_rec.id,
        "job_id": job_id,
        "document_ids": [d.id for d in created_docs],
        "status": created_docs[0].status if created_docs else job.status,
        "failure_reason": None,
        "idempotent_reuse": False,
        "queued": False,
        "async_fanout": False,
    }


@celery_app.task(name="proofdesk.pipeline.process_stored_file", queue="ingest", bind=True, max_retries=2)
def process_stored_file_task(
    self: Any,
    job_id: str,
    file_id: str,
    force_rules_only: bool = False,
) -> dict[str, Any]:
    """Celery task for background ingestion of any supported file format."""
    settings = get_settings()
    storage = get_storage(settings)
    db = SessionLocal()
    try:
        return process_stored_file_core(
            db,
            job_id=job_id,
            file_id=file_id,
            storage=storage,
            settings=settings,
            force_rules_only=force_rules_only,
        )
    except Exception as exc:
        db.rollback()
        logger.exception("Background ingest failed on job %s file %s", job_id, file_id)
        raise self.retry(exc=exc, countdown=2 * (self.request.retries + 1)) from exc
    finally:
        db.close()


def enqueue_document_job(
    db: Session,
    *,
    file_bytes: bytes,
    filename: str,
    storage: StorageBackend | None = None,
    settings: Settings | None = None,
    force_rules_only: bool = False,
    allow_duplicate_file: bool = False,
    async_fanout: bool = False,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    dispatch_async: bool = True,
    pending_tasks: list[tuple[str, str, str, bool, str]] | None = None,
) -> dict[str, Any]:
    """Store any uploaded file immediately and queue processing to Celery (or page-fanout chord for big PDFs)."""
    cfg = settings or get_settings()
    store = storage or get_storage(cfg)
    safe_name = sanitize_filename(filename)
    size_bytes = len(file_bytes)
    sha256 = hashlib.sha256(file_bytes).hexdigest()
    detected_mime = detect_mime_from_bytes(file_bytes[:4096], filename=safe_name) or "application/octet-stream"

    # Big PDFs (or explicit PDF fan-out) use the dedicated multi-chunk Celery chord path
    if detected_mime == "application/pdf":
        if async_fanout:
            return enqueue_pdf_fanout_job(
                db,
                file_bytes=file_bytes,
                filename=safe_name,
                storage=store,
                settings=cfg,
                force_rules_only=force_rules_only,
                allow_duplicate_file=allow_duplicate_file,
                chunk_size=chunk_size,
                inline=not dispatch_async,
            )
        p_count, p_err = inspect_pdf_preflight(file_bytes)
        if not p_err and p_count >= AUTO_FANOUT_PAGE_THRESHOLD and dispatch_async:
            return enqueue_pdf_fanout_job(
                db,
                file_bytes=file_bytes,
                filename=safe_name,
                storage=store,
                settings=cfg,
                force_rules_only=force_rules_only,
                allow_duplicate_file=allow_duplicate_file,
                chunk_size=chunk_size,
                inline=False,
            )

    # Size limit check
    max_bytes = cfg.max_upload_mb * 1024 * 1024
    if size_bytes > max_bytes:
        err = f"File exceeds maximum upload limit of {cfg.max_upload_mb} MB"
        file_rec = FileRecord(
            sha256=f"oversized-{sha256[:54]}",
            original_filename=safe_name,
            storage_key=f"rejected/{sha256[:16]}",
            detected_mime="application/octet-stream",
            file_size_bytes=size_bytes,
            page_count=0,
        )
        db.add(file_rec)
        db.flush()
        doc = Document(file_id=file_rec.id, status="failed", failure_reason=err)
        db.add(doc)
        db.flush()
        job = Job(
            document_id=doc.id,
            job_type="ingest",
            status="failed",
            error_message=err,
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
        )
        db.add(job)
        db.commit()
        return {
            "file_id": file_rec.id,
            "job_id": job.id,
            "document_ids": [doc.id],
            "status": "failed",
            "failure_reason": err,
            "idempotent_reuse": False,
            "queued": False,
            "async_fanout": False,
        }

    # SHA-256 idempotency check
    existing_file = db.execute(select(FileRecord).where(FileRecord.sha256 == sha256)).scalar_one_or_none()
    if existing_file is not None and not allow_duplicate_file:
        existing_docs = db.execute(select(Document).where(Document.file_id == existing_file.id)).scalars().all()
        existing_job = (
            db.execute(
                select(Job).where(Job.document_id.in_([d.id for d in existing_docs])).order_by(Job.created_at.desc())
            )
            .scalars()
            .first()
            if existing_docs
            else None
        )
        return {
            "file_id": existing_file.id,
            "job_id": existing_job.id if existing_job else None,
            "document_ids": [d.id for d in existing_docs[:50]],
            "total_documents": len(existing_docs),
            "status": existing_docs[0].status if existing_docs else "queued",
            "failure_reason": existing_docs[0].failure_reason if existing_docs else None,
            "idempotent_reuse": True,
            "queued": False,
            "async_fanout": False,
        }

    suffix = Path(safe_name).suffix or ".bin"
    storage_key = store.save_bytes(file_bytes, suffix=suffix)
    stored_sha = sha256 if existing_file is None else f"{sha256[:56]}-{storage_key[-7:]}"

    file_rec = FileRecord(
        sha256=stored_sha,
        original_filename=safe_name,
        storage_key=storage_key,
        detected_mime=detected_mime,
        file_size_bytes=size_bytes,
        page_count=0,
    )
    db.add(file_rec)
    db.flush()

    pre_task_id = str(uuid.uuid4())
    job = Job(
        job_type="ingest",
        status="queued",
        total_pages=1,
        processed_pages=0,
        failed_pages=0,
        celery_task_id=pre_task_id if dispatch_async else None,
    )
    db.add(job)
    db.flush()
    db.add(
        JobEvent(
            job_id=job.id,
            stage="ingest",
            level="info",
            message=f"Stored '{safe_name}' ({size_bytes} bytes, mime={detected_mime}); queued for worker",
        )
    )
    if not dispatch_async:
        db.commit()
        return process_stored_file_core(
            db,
            job_id=job.id,
            file_id=file_rec.id,
            storage=store,
            settings=cfg,
            force_rules_only=force_rules_only,
        )

    # Batch mode: caller commits once for all N files, then dispatches all queued Celery tasks cleanly
    if pending_tasks is not None:
        pending_tasks.append((job.id, file_rec.id, safe_name, force_rules_only, pre_task_id))
        return {
            "file_id": file_rec.id,
            "job_id": job.id,
            "celery_task_id": pre_task_id,
            "document_ids": [],
            "total_pages": 1,
            "status": "queued",
            "failure_reason": None,
            "idempotent_reuse": False,
            "queued": True,
            "async_fanout": False,
        }

    # Single-file mode: commit once BEFORE dispatching Celery
    db.commit()
    async_res = process_stored_file_task.delay(job.id, file_rec.id, force_rules_only)
    if str(async_res.id) != pre_task_id:
        job.celery_task_id = str(async_res.id)
        db.commit()

    is_pg = (db.bind.dialect.name if db.bind is not None else "sqlite") == "postgresql"
    if is_pg:
        publish_job_progress(
            cfg.redis_url,
            job.id,
            {
                "event": "progress",
                "job_id": job.id,
                "stage": "ingest",
                "status": "queued",
                "processed_pages": 0,
                "total_pages": 1,
                "failed_pages": 0,
                "pct": 0.0,
                "message": f"Queued '{safe_name}' for background Celery processing",
                "done": False,
            },
        )

    return {
        "file_id": file_rec.id,
        "job_id": job.id,
        "celery_task_id": job.celery_task_id,
        "document_ids": [],
        "total_pages": 1,
        "status": "queued",
        "failure_reason": None,
        "idempotent_reuse": False,
        "queued": True,
        "async_fanout": False,
    }


def dispatch_pending_document_tasks(
    db: Session,
    *,
    pending_tasks: list[tuple[str, str, str, bool, str]],
    results: list[dict[str, Any]],
    settings: Settings,
) -> None:
    """Commit all staged FileRecord/Job rows in ONE transaction, then dispatch Celery tasks fast."""
    if not pending_tasks:
        return
    db.commit()
    is_pg = (db.bind.dialect.name if db.bind is not None else "sqlite") == "postgresql"
    res_by_job = {r.get("job_id"): r for r in results if r.get("job_id")}
    for job_id, file_id, safe_name, force_rules_only, _pre_tid in pending_tasks:
        async_res = process_stored_file_task.delay(job_id, file_id, force_rules_only)
        if job_id in res_by_job:
            res_by_job[job_id]["celery_task_id"] = str(async_res.id)
        if is_pg:
            publish_job_progress(
                settings.redis_url,
                job_id,
                {
                    "event": "progress",
                    "job_id": job_id,
                    "stage": "ingest",
                    "status": "queued",
                    "processed_pages": 0,
                    "total_pages": 1,
                    "failed_pages": 0,
                    "pct": 0.0,
                    "message": f"Queued '{safe_name}' for background Celery processing",
                    "done": False,
                },
            )
