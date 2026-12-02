"""REST API routes for document upload, listing, detail, extraction, corrections, and page images."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import (
    Correction,
    Document,
    Extraction,
    FileRecord,
    Job,
    LineItem,
    Page,
    ValidationIssue,
)
from app.db.session import get_db
from app.pipeline.parsers.pdf_parser import render_single_pdf_page_png
from app.pipeline.service import apply_manual_correction, get_storage
from app.pipeline.webhooks import emit_document_webhooks
from app.security import require_write_auth
from app.tasks.pipeline import DEFAULT_CHUNK_SIZE, dispatch_pending_document_tasks, enqueue_document_job

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])


class LineItemPatch(BaseModel):
    description: str | None = None
    quantity: str | float | int | None = None
    unit_price: str | float | int | None = None
    amount: str | float | int | None = None
    currency: str | None = None


class ExtractionPatchRequest(BaseModel):
    invoice_number: str | None = None
    invoice_date: str | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    subtotal: str | float | int | None = None
    tax: str | float | int | None = None
    total: str | float | int | None = None
    currency: str | None = None
    line_items: list[LineItemPatch] | None = None
    reason: str | None = Field(default=None, max_length=500)


def _fmt_money(val: Decimal | None) -> str | None:
    if val is None:
        return None
    d = Decimal(str(val))
    q = d.quantize(Decimal("0.01"))
    if q == d:
        return format(q, "f")
    return format(d.normalize(), "f")


def _format_extraction(db: Session, ext: Extraction) -> dict[str, Any]:
    items = (
        db.execute(select(LineItem).where(LineItem.extraction_id == ext.id).order_by(LineItem.line_index.asc()))
        .scalars()
        .all()
    )
    issues = (
        db.execute(
            select(ValidationIssue)
            .where(ValidationIssue.extraction_id == ext.id)
            .order_by(ValidationIssue.created_at.asc())
        )
        .scalars()
        .all()
    )

    not_an_invoice = any(iss.rule_code == "NOT_AN_INVOICE" and not iss.resolved for iss in issues)

    return {
        "id": ext.id,
        "document_id": ext.document_id,
        "version": ext.version,
        "is_current": ext.is_current,
        "overall_confidence": ext.overall_confidence,
        "document_type": "other" if not_an_invoice else "invoice",
        "not_an_invoice": not_an_invoice,
        "created_by": ext.created_by,
        "created_at": ext.created_at.isoformat(),
        "fields": ext.fields_meta,
        "values": {
            "invoice_number": ext.invoice_number,
            "invoice_date": ext.invoice_date.isoformat() if ext.invoice_date else None,
            "supplier_name": ext.supplier_name,
            "customer_name": ext.customer_name,
            "subtotal": _fmt_money(ext.subtotal),
            "tax": _fmt_money(ext.tax),
            "total": _fmt_money(ext.total),
            "currency": ext.currency,
        },
        "line_items": [
            {
                "id": li.id,
                "line_index": li.line_index,
                "description": li.description,
                "quantity": _fmt_money(li.quantity),
                "unit_price": _fmt_money(li.unit_price),
                "amount": _fmt_money(li.amount),
                "currency": li.currency,
                "confidence": li.confidence,
                "source": li.source_meta,
            }
            for li in items
        ],
        "validation_issues": [
            {
                "id": iss.id,
                "rule_code": iss.rule_code,
                "severity": iss.severity,
                "field_name": iss.field_name,
                "message": iss.message,
                "details": iss.details,
                "resolved": iss.resolved,
            }
            for iss in issues
        ],
    }


@router.post("", status_code=status.HTTP_202_ACCEPTED, summary="Upload and queue one or more documents for processing")
async def upload_documents(
    files: list[UploadFile] = File(...),
    force_rules_only: bool = Query(default=False, description="Force offline rules-only mode"),
    allow_duplicate: bool = Query(default=False, description="Allow duplicate SHA-256 ingestion"),
    async_mode: bool = Query(default=False, description="Force Celery page-level fan-out for PDFs"),
    wait: bool = Query(default=False, description="Optional: wait for inline completion (for small CLI scripts)"),
    chunk_size: int = Query(default=DEFAULT_CHUNK_SIZE, ge=5, le=100),
    _actor: str = Depends(require_write_auth),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    if not files:
        raise HTTPException(status_code=400, detail="At least one file is required")

    storage = get_storage(settings)
    is_postgres = (db.bind.dialect.name if db.bind is not None else "sqlite") == "postgresql"
    # In production (PostgreSQL + Celery worker), EVERY upload queues to Celery and returns 202 immediately
    # unless the caller explicitly sets wait=true. When async_mode=true, always dispatch asynchronously.
    dispatch_async = (is_postgres and not wait) or (async_mode and is_postgres)
    if getattr(settings, "force_async_dispatch", False) and not wait:
        dispatch_async = True

    staged: list[tuple[str, bytes]] = []
    for upload in files:
        content = await upload.read()
        staged.append((upload.filename or "document", content))

    def _enqueue_all() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        pending_tasks: list[tuple[str, str, str, bool, str]] = []
        for fname, content in staged:
            res = enqueue_document_job(
                db,
                file_bytes=content,
                filename=fname,
                storage=storage,
                settings=settings,
                force_rules_only=force_rules_only,
                allow_duplicate_file=allow_duplicate,
                async_fanout=async_mode,
                chunk_size=chunk_size,
                dispatch_async=dispatch_async,
                pending_tasks=pending_tasks if dispatch_async else None,
            )
            res["filename"] = fname
            out.append(res)
        if pending_tasks:
            dispatch_pending_document_tasks(
                db,
                pending_tasks=pending_tasks,
                results=out,
                settings=settings,
            )
        return out

    results = await run_in_threadpool(_enqueue_all)
    job_ids = [r["job_id"] for r in results if r.get("job_id")]
    return {"count": len(results), "job_ids": job_ids, "results": results}


@router.get("", summary="List documents with filtering and pagination")
def list_documents(
    status_filter: str | None = Query(default=None, alias="status"),
    supplier: str | None = Query(default=None),
    customer: str | None = Query(default=None),
    currency: str | None = Query(default=None),
    file_type: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    amount_min: Decimal | None = Query(default=None),
    amount_max: Decimal | None = Query(default=None),
    has_issues: bool | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = (
        select(Document, FileRecord, Extraction)
        .join(FileRecord, Document.file_id == FileRecord.id)
        .outerjoin(
            Extraction,
            (Extraction.document_id == Document.id) & (Extraction.is_current.is_(True)),
        )
    )

    if status_filter:
        stmt = stmt.where(Document.status == status_filter)
    if supplier:
        stmt = stmt.where(Extraction.supplier_name.ilike(f"%{supplier}%"))
    if customer:
        stmt = stmt.where(Extraction.customer_name.ilike(f"%{customer}%"))
    if currency:
        stmt = stmt.where(Extraction.currency == currency.upper())
    if file_type:
        ft = file_type.lower().strip()
        mime_map = {
            "pdf": "application/pdf",
            "png": "image/png",
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "tiff": "image/tiff",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "xls": "application/vnd.ms-excel",
            "csv": "text/csv",
        }
        target_mime = mime_map.get(ft, ft)
        stmt = stmt.where(FileRecord.detected_mime.ilike(f"%{target_mime}%"))
    if date_from:
        stmt = stmt.where(Extraction.invoice_date >= date_from)
    if date_to:
        stmt = stmt.where(Extraction.invoice_date <= date_to)
    if amount_min is not None:
        stmt = stmt.where(Extraction.total >= amount_min)
    if amount_max is not None:
        stmt = stmt.where(Extraction.total <= amount_max)

    rows = db.execute(stmt.order_by(Document.created_at.desc())).all()

    items: list[dict[str, Any]] = []
    for doc, file_rec, ext in rows:
        open_issues_count = db.execute(
            select(func.count(ValidationIssue.id)).where(
                ValidationIssue.document_id == doc.id,
                ValidationIssue.resolved.is_(False),
            )
        ).scalar_one()
        is_not_invoice = (
            db.execute(
                select(func.count(ValidationIssue.id)).where(
                    ValidationIssue.document_id == doc.id,
                    ValidationIssue.rule_code == "NOT_AN_INVOICE",
                    ValidationIssue.resolved.is_(False),
                )
            ).scalar_one()
            > 0
        )

        if has_issues is True and open_issues_count == 0:
            continue
        if has_issues is False and open_issues_count > 0:
            continue

        items.append(
            {
                "id": doc.id,
                "file_id": file_rec.id,
                "filename": file_rec.original_filename,
                "detected_mime": file_rec.detected_mime,
                "page_count": file_rec.page_count,
                "page_start": doc.page_start,
                "page_end": doc.page_end,
                "invoice_index": doc.invoice_index,
                "status": doc.status,
                "failure_reason": doc.failure_reason,
                "extraction_mode": doc.extraction_mode,
                "document_type": "other" if is_not_invoice else "invoice",
                "not_an_invoice": is_not_invoice,
                "open_issues_count": open_issues_count,
                "invoice_number": ext.invoice_number if ext else None,
                "invoice_date": ext.invoice_date.isoformat() if (ext and ext.invoice_date) else None,
                "supplier_name": ext.supplier_name if ext else None,
                "customer_name": ext.customer_name if ext else None,
                "total": _fmt_money(ext.total) if ext else None,
                "currency": ext.currency if ext else None,
                "overall_confidence": ext.overall_confidence if ext else None,
                "created_at": doc.created_at.isoformat(),
            }
        )

    total_count = len(items)
    paged = items[offset : offset + limit]
    return {"total": total_count, "limit": limit, "offset": offset, "items": paged}


@router.get("/{document_id}", summary="Get document detail, pages, job, and current extraction")
def get_document_detail(
    document_id: str,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")

    file_rec = db.get(FileRecord, doc.file_id)
    pages = (
        db.execute(
            select(Page)
            .where(
                Page.file_id == doc.file_id,
                Page.page_number >= doc.page_start,
                Page.page_number <= doc.page_end,
            )
            .order_by(Page.page_number.asc())
        )
        .scalars()
        .all()
    )
    current_ext = (
        db.execute(
            select(Extraction)
            .where(Extraction.document_id == doc.id, Extraction.is_current.is_(True))
            .order_by(Extraction.version.desc())
        )
        .scalars()
        .first()
    )
    latest_job = (
        db.execute(select(Job).where(Job.document_id == doc.id).order_by(Job.created_at.desc())).scalars().first()
    )

    formatted_ext = _format_extraction(db, current_ext) if current_ext else None

    return {
        "id": doc.id,
        "file_id": doc.file_id,
        "filename": file_rec.original_filename if file_rec else None,
        "detected_mime": file_rec.detected_mime if file_rec else None,
        "file_size_bytes": file_rec.file_size_bytes if file_rec else 0,
        "page_start": doc.page_start,
        "page_end": doc.page_end,
        "status": doc.status,
        "failure_reason": doc.failure_reason,
        "extraction_mode": doc.extraction_mode,
        "document_type": formatted_ext["document_type"] if formatted_ext else "invoice",
        "not_an_invoice": formatted_ext["not_an_invoice"] if formatted_ext else False,
        "created_at": doc.created_at.isoformat(),
        "updated_at": doc.updated_at.isoformat(),
        "job": {
            "id": latest_job.id,
            "status": latest_job.status,
            "total_pages": latest_job.total_pages,
            "processed_pages": latest_job.processed_pages,
            "failed_pages": latest_job.failed_pages,
        }
        if latest_job
        else None,
        "pages": [
            {
                "page_number": p.page_number,
                "width": p.width,
                "height": p.height,
                "ocr_used": p.ocr_used,
                "ocr_confidence": p.ocr_confidence,
                "status": p.status,
                "error_message": p.error_message,
                "has_image": bool(p.image_storage_key)
                or (file_rec is not None and file_rec.detected_mime == "application/pdf"),
            }
            for p in pages
        ],
        "extraction": formatted_ext,
    }


@router.get("/{document_id}/extraction", summary="Get current extraction, version history, and audit log")
def get_document_extraction(
    document_id: str,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")

    extractions = (
        db.execute(select(Extraction).where(Extraction.document_id == doc.id).order_by(Extraction.version.desc()))
        .scalars()
        .all()
    )
    if not extractions:
        raise HTTPException(status_code=404, detail="No extraction exists for this document")

    corrections = (
        db.execute(select(Correction).where(Correction.document_id == doc.id).order_by(Correction.created_at.desc()))
        .scalars()
        .all()
    )

    return {
        "document_id": doc.id,
        "status": doc.status,
        "extraction_mode": doc.extraction_mode,
        "current": _format_extraction(db, extractions[0]),
        "versions": [
            {
                "id": e.id,
                "version": e.version,
                "is_current": e.is_current,
                "created_by": e.created_by,
                "created_at": e.created_at.isoformat(),
            }
            for e in extractions
        ],
        "corrections": [
            {
                "id": c.id,
                "actor": c.actor,
                "reason": c.reason,
                "changes": c.changes_json,
                "created_at": c.created_at.isoformat(),
            }
            for c in corrections
        ],
    }


@router.patch("/{document_id}/extraction", summary="Apply versioned manual corrections and re-validate")
def patch_document_extraction(
    document_id: str,
    body: ExtractionPatchRequest,
    actor: str = Depends(require_write_auth),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    patch_dict = body.model_dump(exclude_unset=True)
    reason = patch_dict.pop("reason", None)
    if not patch_dict:
        raise HTTPException(
            status_code=422,
            detail=(
                "No recognised editable extraction fields provided. Supply at least one of: "
                "invoice_number, invoice_date, supplier_name, customer_name, subtotal, tax, "
                "total, currency, or line_items."
            ),
        )
    try:
        doc, new_ext, correction, _issues = apply_manual_correction(
            db,
            document_id=document_id,
            patch=patch_dict,
            actor=actor,
            reason=reason,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return {
        "document_id": doc.id,
        "status": doc.status,
        "correction_id": correction.id,
        "changes": correction.changes_json,
        "extraction": _format_extraction(db, new_ext),
    }


@router.post("/{document_id}/approve", summary="Approve a reviewed document")
def approve_document(
    document_id: str,
    actor: str = Depends(require_write_auth),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    if doc.status == "failed":
        raise HTTPException(status_code=400, detail="Cannot approve a failed document")

    doc.status = "approved"
    db.commit()
    emit_document_webhooks(db, [doc], settings=settings, override_event="document.approved")
    return {"document_id": doc.id, "status": doc.status, "approved_by": actor}


@router.get(
    "/{document_id}/pages/{page_number}/image", summary="Serve rendered page preview PNG (lazy render supported)"
)
def get_page_image(
    document_id: str,
    page_number: int,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Response:
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")

    page = db.execute(
        select(Page).where(Page.file_id == doc.file_id, Page.page_number == page_number)
    ).scalar_one_or_none()
    if page is None:
        raise HTTPException(status_code=404, detail="Page preview image not found")

    storage = get_storage(settings)
    if page.image_storage_key and storage.exists(page.image_storage_key):
        return Response(content=storage.read_bytes(page.image_storage_key), media_type="image/png")

    # Lazy render & cache on demand (keeps 1,000-page PDF ingestion fast and RAM-lean)
    file_rec = db.get(FileRecord, doc.file_id)
    if file_rec and file_rec.detected_mime == "application/pdf" and storage.exists(file_rec.storage_key):
        try:
            png_bytes = render_single_pdf_page_png(storage.read_bytes(file_rec.storage_key), page_number)
            key = storage.save_bytes(png_bytes, suffix=".png")
            page.image_storage_key = key
            db.commit()
            return Response(content=png_bytes, media_type="image/png")
        except Exception as exc:
            raise HTTPException(status_code=404, detail=f"Could not render page image: {exc}") from exc

    raise HTTPException(status_code=404, detail="Page preview image not found")
