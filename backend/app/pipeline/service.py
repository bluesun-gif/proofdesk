"""End-to-end document ingestion, extraction, grounding, validation, and correction service."""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import (
    Correction,
    Document,
    Extraction,
    FileRecord,
    Job,
    JobEvent,
    LineItem,
    Page,
    ValidationIssue,
)
from app.pipeline.extractor import (
    extract_invoice_from_pages,
    extract_invoice_from_spreadsheet,
)
from app.pipeline.llm_providers import BaseLLMProvider
from app.pipeline.normalizers import normalize_currency, parse_date_iso, parse_decimal
from app.pipeline.ocr import OCREngine
from app.pipeline.parsers.pdf_parser import split_pages_into_invoices
from app.pipeline.parsers.router import parse_file_bytes
from app.pipeline.search_index import index_document_for_search
from app.pipeline.types import (
    ExtractedField,
    ExtractedLineItem,
    FieldSource,
    InvoiceExtractionResult,
    ParsedPage,
)
from app.pipeline.validator import ExistingInvoiceFingerprint, validate_extraction
from app.pipeline.webhooks import emit_document_webhooks
from app.security import detect_mime_from_bytes, sanitize_filename
from app.storage.base import StorageBackend
from app.storage.local import LocalStorageBackend

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def get_storage(settings: Settings | None = None) -> StorageBackend:
    cfg = settings or get_settings()
    return LocalStorageBackend(cfg.storage_dir)


def _log_job_event(
    db: Session,
    job: Job,
    stage: str,
    message: str,
    level: str = "info",
    payload: dict[str, Any] | None = None,
) -> None:
    db.add(
        JobEvent(
            job_id=job.id,
            stage=stage,
            level=level,
            message=message,
            payload=payload,
        )
    )


def _load_existing_fingerprints(db: Session, exclude_doc_id: str | None = None) -> list[ExistingInvoiceFingerprint]:
    stmt = (
        select(
            Document.id,
            Document.file_id,
            FileRecord.sha256,
            Extraction.invoice_number,
            Extraction.supplier_name,
            Extraction.invoice_date,
            Extraction.total,
        )
        .join(FileRecord, Document.file_id == FileRecord.id)
        .join(Extraction, (Extraction.document_id == Document.id) & (Extraction.is_current.is_(True)))
    )
    if exclude_doc_id:
        stmt = stmt.where(Document.id != exclude_doc_id)

    rows = db.execute(stmt).all()
    return [
        ExistingInvoiceFingerprint(
            document_id=str(r.id),
            file_id=str(r.file_id),
            file_sha256=str(r.sha256),
            invoice_number=r.invoice_number,
            supplier_name=r.supplier_name,
            invoice_date=r.invoice_date,
            total=Decimal(str(r.total)) if r.total is not None else None,
        )
        for r in rows
    ]


def _serialize_fields_meta(result: InvoiceExtractionResult) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    for fname, fobj in result.scalar_fields().items():
        val = fobj.value
        if isinstance(val, Decimal):
            val_ser: Any = str(val)
        elif isinstance(val, date):
            val_ser = val.isoformat()
        else:
            val_ser = val
        meta[fname] = {
            "value": val_ser,
            "confidence": round(fobj.confidence, 4),
            "source": fobj.source.model_dump() if fobj.source else None,
            "method": fobj.method,
            "ungrounded_reason": fobj.ungrounded_reason,
            "currency_ambiguous": fobj.currency_ambiguous,
        }
    return meta


def _persist_extraction_and_validation(
    db: Session,
    doc: Document,
    file_sha256: str,
    result: InvoiceExtractionResult,
    *,
    version: int = 1,
    created_by: str = "system",
    compute_embedding: bool = True,
    existing_fingerprints: list[ExistingInvoiceFingerprint] | None = None,
) -> tuple[Extraction, list[ValidationIssue], bool]:
    ext = Extraction(
        document_id=doc.id,
        version=version,
        is_current=True,
        invoice_number=str(result.invoice_number.value) if result.invoice_number.value is not None else None,
        invoice_date=result.invoice_date.value if isinstance(result.invoice_date.value, date) else None,
        supplier_name=str(result.supplier_name.value) if result.supplier_name.value is not None else None,
        customer_name=str(result.customer_name.value) if result.customer_name.value is not None else None,
        subtotal=result.subtotal.value if isinstance(result.subtotal.value, Decimal) else None,
        tax=result.tax.value if isinstance(result.tax.value, Decimal) else None,
        total=result.total.value if isinstance(result.total.value, Decimal) else None,
        currency=str(result.currency.value) if result.currency.value is not None else None,
        fields_meta=_serialize_fields_meta(result),
        overall_confidence=result.overall_confidence,
        created_by=created_by,
    )
    db.add(ext)
    db.flush()

    for item in result.line_items:
        db.add(
            LineItem(
                extraction_id=ext.id,
                line_index=item.line_index,
                description=item.description,
                quantity=item.quantity,
                unit_price=item.unit_price,
                amount=item.amount,
                currency=item.currency,
                confidence=item.confidence,
                source_meta={
                    **(item.source.model_dump() if item.source else {}),
                    "method": item.method,
                    "ungrounded_reason": item.ungrounded_reason,
                },
            )
        )

    existing = (
        existing_fingerprints
        if existing_fingerprints is not None
        else _load_existing_fingerprints(db, exclude_doc_id=doc.id)
    )
    issues, needs_review = validate_extraction(
        result,
        file_sha256=file_sha256,
        current_document_id=doc.id,
        current_file_id=doc.file_id,
        existing_invoices=existing,
    )

    orm_issues: list[ValidationIssue] = []
    for iss in issues:
        orm_iss = ValidationIssue(
            document_id=doc.id,
            extraction_id=ext.id,
            rule_code=iss.rule_code,
            severity=iss.severity,
            field_name=iss.field_name,
            message=iss.message,
            details=iss.details,
            resolved=False,
        )
        db.add(orm_iss)
        orm_issues.append(orm_iss)

    doc.status = "needs_review" if needs_review else "extracted"
    doc.extraction_mode = result.extraction_mode
    db.flush()
    index_document_for_search(db, doc, ext, result, compute_embedding=compute_embedding)
    db.flush()
    return ext, orm_issues, needs_review


def ingest_and_process_file(
    db: Session,
    *,
    file_bytes: bytes,
    filename: str,
    storage: StorageBackend | None = None,
    settings: Settings | None = None,
    ocr_engine: OCREngine | None = None,
    llm_provider: BaseLLMProvider | None = None,
    force_rules_only: bool = False,
    allow_duplicate_file: bool = False,
    render_preview_images: bool = True,
) -> dict[str, Any]:
    """Ingest one uploaded file end-to-end and persist File, Pages, Job, Documents, Extractions, Issues."""
    cfg = settings or get_settings()
    store = storage or get_storage(cfg)
    safe_name = sanitize_filename(filename)
    size_bytes = len(file_bytes)
    sha256 = hashlib.sha256(file_bytes).hexdigest()

    # Check upload size limit
    max_bytes = cfg.max_upload_mb * 1024 * 1024
    if size_bytes > max_bytes:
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
        doc = Document(
            file_id=file_rec.id,
            status="failed",
            failure_reason=f"File exceeds maximum upload limit of {cfg.max_upload_mb} MB",
        )
        db.add(doc)
        db.flush()
        job = Job(
            document_id=doc.id,
            job_type="ingest",
            status="failed",
            error_message=doc.failure_reason,
            started_at=_utcnow(),
            finished_at=_utcnow(),
        )
        db.add(job)
        db.flush()
        _log_job_event(db, job, "ingest", doc.failure_reason or "Oversized file", level="error")
        db.commit()
        return {
            "file_id": file_rec.id,
            "job_id": job.id,
            "document_ids": [doc.id],
            "status": "failed",
            "failure_reason": doc.failure_reason,
            "idempotent_reuse": False,
        }

    # Idempotent upload check by SHA-256 hash
    existing_file = db.execute(select(FileRecord).where(FileRecord.sha256 == sha256)).scalar_one_or_none()
    if existing_file is not None and not allow_duplicate_file:
        existing_docs = db.execute(select(Document).where(Document.file_id == existing_file.id)).scalars().all()
        existing_job = (
            db.execute(
                select(Job).where(Job.document_id.in_([d.id for d in existing_docs])).order_by(Job.created_at.desc())
            )
            .scalars()
            .first()
        )
        return {
            "file_id": existing_file.id,
            "job_id": existing_job.id if existing_job else None,
            "document_ids": [d.id for d in existing_docs],
            "status": existing_docs[0].status if existing_docs else "extracted",
            "failure_reason": existing_docs[0].failure_reason if existing_docs else None,
            "idempotent_reuse": True,
        }

    # Save raw bytes outside web root with random UUID key
    suffix = Path(safe_name).suffix
    storage_key = store.save_bytes(file_bytes, suffix=suffix)
    detected_mime = detect_mime_from_bytes(file_bytes[:4096], filename=safe_name) or "application/octet-stream"

    # Unique sha256 storage when allow_duplicate_file=True for explicit duplicate testing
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

    job = Job(
        job_type="ingest",
        status="running",
        started_at=_utcnow(),
    )
    db.add(job)
    db.flush()
    _log_job_event(db, job, "ingest", f"Stored '{safe_name}' ({size_bytes} bytes, mime={detected_mime})")

    # Stage 1: Parse file bytes (PDF / JPG / PNG / TIFF / XLSX / XLS / CSV)
    parsed = parse_file_bytes(
        file_bytes,
        filename=safe_name,
        ocr_engine=ocr_engine,
        render_preview_images=render_preview_images,
    )
    file_rec.detected_mime = parsed.detected_mime
    file_rec.page_count = parsed.page_count
    job.total_pages = parsed.page_count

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
        job.finished_at = _utcnow()
        _log_job_event(db, job, "parse", doc.failure_reason or "Parse failed", level="error")
        db.commit()
        emit_document_webhooks(db, [doc], job_id=job.id, settings=cfg)
        return {
            "file_id": file_rec.id,
            "job_id": job.id,
            "document_ids": [doc.id],
            "status": "failed",
            "failure_reason": doc.failure_reason,
            "idempotent_reuse": False,
        }

    # Persist Page rows + rendered preview images (PDF / image formats)
    ok_pages = 0
    failed_pages = 0
    for p in parsed.pages:
        img_key: str | None = None
        if p.image_bytes:
            img_key = store.save_bytes(p.image_bytes, suffix=".png")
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
    _log_job_event(
        db,
        job,
        "parse",
        f"Parsed {job.processed_pages} page(s)/sheet(s), {failed_pages} failed",
        payload={"warnings": parsed.warnings},
    )

    created_docs: list[Document] = []

    # Stage 2 & 3: Extract, Ground, and Validate (Spreadsheet vs Page-based documents)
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
            _persist_extraction_and_validation(db, doc, sha256, result)
            created_docs.append(doc)
    else:
        page_groups: list[list[ParsedPage]] = split_pages_into_invoices(parsed.pages)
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

            result = extract_invoice_from_pages(
                grp,
                llm_provider=llm_provider,
                force_rules_only=force_rules_only,
            )
            _persist_extraction_and_validation(db, doc, sha256, result)
            created_docs.append(doc)

    if created_docs:
        job.document_id = created_docs[0].id
    job.status = "partial_success" if failed_pages > 0 or parsed.warnings else "succeeded"
    job.finished_at = _utcnow()
    _log_job_event(
        db,
        job,
        "complete",
        f"Created {len(created_docs)} invoice document(s) ({job.status})",
        payload={"document_ids": [d.id for d in created_docs]},
    )
    db.commit()
    emit_document_webhooks(db, created_docs, job_id=job.id, settings=cfg)

    return {
        "file_id": file_rec.id,
        "job_id": job.id,
        "document_ids": [d.id for d in created_docs],
        "status": created_docs[0].status if created_docs else job.status,
        "failure_reason": None,
        "idempotent_reuse": False,
    }


def apply_manual_correction(
    db: Session,
    *,
    document_id: str,
    patch: dict[str, Any],
    actor: str,
    reason: str | None = None,
) -> tuple[Document, Extraction, Correction, list[ValidationIssue]]:
    """Create a new versioned Extraction with manual edits, audit log, and re-run validation."""
    doc = db.get(Document, document_id)
    if doc is None:
        raise ValueError(f"Document {document_id} not found")

    current_ext = (
        db.execute(
            select(Extraction)
            .where(Extraction.document_id == document_id, Extraction.is_current.is_(True))
            .order_by(Extraction.version.desc())
        )
        .scalars()
        .first()
    )
    if current_ext is None:
        raise ValueError(f"Document {document_id} has no extraction to correct")

    file_rec = db.get(FileRecord, doc.file_id)
    file_sha = file_rec.sha256 if file_rec else ""

    changes: dict[str, dict[str, Any]] = {}
    old_meta = dict(current_ext.fields_meta or {})

    def _build_field(name: str, current_val: Any) -> ExtractedField:
        m = old_meta.get(name, {})
        src_raw = m.get("source")
        src = FieldSource(**src_raw) if isinstance(src_raw, dict) else None
        if name in patch:
            new_raw = patch[name]
            if name in {"subtotal", "tax", "total"}:
                new_val: Any = parse_decimal(new_raw) if new_raw is not None else None
            elif name == "invoice_date":
                new_val = parse_date_iso(new_raw) if new_raw is not None else None
            elif name == "currency":
                code, _, _ = normalize_currency(str(new_raw)) if new_raw else (None, False, None)
                new_val = code
            else:
                new_val = str(new_raw).strip() if new_raw is not None and str(new_raw).strip() else None

            old_str = (
                format(Decimal(str(current_val)).quantize(Decimal("0.01")), "f")
                if isinstance(current_val, Decimal)
                else (str(current_val) if current_val is not None else None)
            )
            new_str = (
                format(new_val.quantize(Decimal("0.01")), "f")
                if isinstance(new_val, Decimal)
                else (str(new_val) if new_val is not None else None)
            )
            if old_str != new_str:
                changes[name] = {"old": old_str, "new": new_str}
                return ExtractedField(
                    value=new_val,
                    confidence=1.0 if new_val is not None else 0.0,
                    source=src,
                    method="manual",
                    ungrounded_reason=None,
                )

        return ExtractedField(
            value=current_val,
            confidence=float(m.get("confidence", 0.0)),
            source=src,
            method=m.get("method", "rule"),
            ungrounded_reason=m.get("ungrounded_reason"),
            currency_ambiguous=bool(m.get("currency_ambiguous", False)),
        )

    # Build line items (only edited or newly added rows switch to method="manual")
    existing_items = (
        db.execute(select(LineItem).where(LineItem.extraction_id == current_ext.id).order_by(LineItem.line_index.asc()))
        .scalars()
        .all()
    )

    def _dec_norm(v: Decimal | None) -> str | None:
        if v is None:
            return None
        return format(Decimal(str(v)).quantize(Decimal("0.01")), "f")

    new_line_items: list[ExtractedLineItem] = []
    if "line_items" in patch and isinstance(patch["line_items"], list):
        any_line_changed = len(patch["line_items"]) != len(existing_items)
        for idx, row in enumerate(patch["line_items"]):
            p_desc = str(row.get("description")).strip() if row.get("description") is not None else None
            if p_desc == "":
                p_desc = None
            p_qty = parse_decimal(row.get("quantity"))
            p_up = parse_decimal(row.get("unit_price"))
            p_amt = parse_decimal(row.get("amount"))
            p_curr = row.get("currency") or patch.get("currency") or current_ext.currency

            ex = existing_items[idx] if idx < len(existing_items) else None
            same_as_existing = (
                ex is not None
                and (ex.description or None) == p_desc
                and _dec_norm(ex.quantity) == _dec_norm(p_qty)
                and _dec_norm(ex.unit_price) == _dec_norm(p_up)
                and _dec_norm(ex.amount) == _dec_norm(p_amt)
                and (ex.currency or None) == (p_curr or None)
            )
            if same_as_existing and ex is not None:
                sm = ex.source_meta or {}
                src = FieldSource(
                    page=sm.get("page"),
                    bbox=sm.get("bbox"),
                    snippet=sm.get("snippet"),
                    cell_ref=sm.get("cell_ref"),
                )
                new_line_items.append(
                    ExtractedLineItem(
                        line_index=idx,
                        description=ex.description,
                        quantity=Decimal(str(ex.quantity)) if ex.quantity is not None else None,
                        unit_price=Decimal(str(ex.unit_price)) if ex.unit_price is not None else None,
                        amount=Decimal(str(ex.amount)) if ex.amount is not None else None,
                        currency=ex.currency,
                        confidence=float(ex.confidence or 0.9),
                        source=src,
                        method=sm.get("method", "rule"),
                    )
                )
            else:
                any_line_changed = True
                new_line_items.append(
                    ExtractedLineItem(
                        line_index=idx,
                        description=p_desc,
                        quantity=p_qty,
                        unit_price=p_up,
                        amount=p_amt,
                        currency=p_curr,
                        confidence=1.0,
                        method="manual",
                    )
                )
        if any_line_changed:
            changes["line_items"] = {
                "old_count": len(existing_items),
                "new_count": len(patch["line_items"]),
            }
    else:
        for li in existing_items:
            sm = li.source_meta or {}
            src = FieldSource(
                page=sm.get("page"),
                bbox=sm.get("bbox"),
                snippet=sm.get("snippet"),
                cell_ref=sm.get("cell_ref"),
            )
            new_line_items.append(
                ExtractedLineItem(
                    line_index=li.line_index,
                    description=li.description,
                    quantity=Decimal(str(li.quantity)) if li.quantity is not None else None,
                    unit_price=Decimal(str(li.unit_price)) if li.unit_price is not None else None,
                    amount=Decimal(str(li.amount)) if li.amount is not None else None,
                    currency=li.currency,
                    confidence=float(li.confidence or 0.9),
                    source=src,
                    method=sm.get("method", "rule"),
                )
            )

    built_fields = {
        "invoice_number": _build_field("invoice_number", current_ext.invoice_number),
        "invoice_date": _build_field("invoice_date", current_ext.invoice_date),
        "supplier_name": _build_field("supplier_name", current_ext.supplier_name),
        "customer_name": _build_field("customer_name", current_ext.customer_name),
        "subtotal": _build_field(
            "subtotal",
            Decimal(str(current_ext.subtotal)) if current_ext.subtotal is not None else None,
        ),
        "tax": _build_field(
            "tax",
            Decimal(str(current_ext.tax)) if current_ext.tax is not None else None,
        ),
        "total": _build_field(
            "total",
            Decimal(str(current_ext.total)) if current_ext.total is not None else None,
        ),
        "currency": _build_field("currency", current_ext.currency),
    }
    confs = [f.confidence for f in built_fields.values() if f.value is not None]
    mean_conf = round(sum(confs) / len(confs), 4) if confs else 0.0

    new_result = InvoiceExtractionResult(
        invoice_number=built_fields["invoice_number"],
        invoice_date=built_fields["invoice_date"],
        supplier_name=built_fields["supplier_name"],
        customer_name=built_fields["customer_name"],
        subtotal=built_fields["subtotal"],
        tax=built_fields["tax"],
        total=built_fields["total"],
        currency=built_fields["currency"],
        line_items=new_line_items,
        overall_confidence=mean_conf,
        extraction_mode=doc.extraction_mode,
    )

    current_ext.is_current = False
    # Mark previous extraction's issues resolved because a new version supersedes them
    prev_issues = (
        db.execute(select(ValidationIssue).where(ValidationIssue.extraction_id == current_ext.id)).scalars().all()
    )
    for pi in prev_issues:
        pi.resolved = True

    new_ext, new_issues, _needs_review = _persist_extraction_and_validation(
        db,
        doc,
        file_sha,
        new_result,
        version=current_ext.version + 1,
        created_by=actor,
    )

    correction = Correction(
        document_id=doc.id,
        from_extraction_id=current_ext.id,
        to_extraction_id=new_ext.id,
        actor=actor,
        reason=reason,
        changes_json=changes,
    )
    db.add(correction)
    db.commit()
    db.refresh(doc)
    db.refresh(new_ext)
    db.refresh(correction)
    return doc, new_ext, correction, new_issues
