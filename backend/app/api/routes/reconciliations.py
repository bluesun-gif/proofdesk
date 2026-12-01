"""REST API routes for cross-document reconciliation (PDF<->PDF, PDF<->Excel, PDF<->CSV) & exports."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import Reconciliation
from app.db.session import get_db
from app.pipeline.reconciler import (
    export_reconciliation_csv,
    export_reconciliation_xlsx,
    format_reconciliation_detail,
    run_reconciliation,
)
from app.pipeline.service import get_storage, ingest_and_process_file
from app.security import require_write_auth

router = APIRouter(prefix="/api/v1/reconciliations", tags=["reconciliations"])


class ReconciliationCreateRequest(BaseModel):
    name: str = Field(default="Invoice Reconciliation", max_length=255)
    source_a_label: str = Field(default="Source A (Invoices)", max_length=128)
    source_b_label: str = Field(default="Source B (Ledger)", max_length=128)
    source_a_doc_ids: list[str] = Field(min_length=1)
    source_b_doc_ids: list[str] = Field(min_length=1)
    amount_tolerance: str | float = Field(default="0.01")
    date_tolerance_days: int = Field(default=3, ge=0, le=30)


@router.post("", status_code=status.HTTP_201_CREATED, summary="Reconcile two sets of already-ingested documents")
def create_reconciliation(
    body: ReconciliationCreateRequest,
    _actor: str = Depends(require_write_auth),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        tol = Decimal(str(body.amount_tolerance))
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid amount_tolerance decimal") from exc

    rec = run_reconciliation(
        db,
        name=body.name,
        source_a_label=body.source_a_label,
        source_b_label=body.source_b_label,
        source_a_doc_ids=body.source_a_doc_ids,
        source_b_doc_ids=body.source_b_doc_ids,
        amount_tolerance=tol,
        date_tolerance_days=body.date_tolerance_days,
    )
    return format_reconciliation_detail(db, rec)


@router.post(
    "/upload",
    status_code=status.HTTP_201_CREATED,
    summary="Upload Source A and Source B files (PDF/Excel/CSV) and reconcile immediately",
)
async def upload_and_reconcile(
    files_a: list[UploadFile] = File(...),
    files_b: list[UploadFile] = File(...),
    name: str = Form(default="Uploaded Reconciliation"),
    source_a_label: str = Form(default="Source A"),
    source_b_label: str = Form(default="Source B"),
    force_rules_only: bool = Form(default=False),
    _actor: str = Depends(require_write_auth),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    storage = get_storage(settings)
    ids_a: list[str] = []
    ids_b: list[str] = []

    staged_a: list[tuple[str, bytes]] = [(up.filename or "source_a", await up.read()) for up in files_a]
    staged_b: list[tuple[str, bytes]] = [(up.filename or "source_b", await up.read()) for up in files_b]

    def _run_batch() -> dict[str, Any]:
        for fname, content in staged_a:
            res = ingest_and_process_file(
                db,
                file_bytes=content,
                filename=fname,
                storage=storage,
                settings=settings,
                force_rules_only=force_rules_only,
            )
            ids_a.extend(res.get("document_ids") or [])

        for fname, content in staged_b:
            res = ingest_and_process_file(
                db,
                file_bytes=content,
                filename=fname,
                storage=storage,
                settings=settings,
                force_rules_only=force_rules_only,
            )
            ids_b.extend(res.get("document_ids") or [])

        if not ids_a or not ids_b:
            raise HTTPException(status_code=400, detail="Both Source A and Source B must yield at least one document")

        rec = run_reconciliation(
            db,
            name=name,
            source_a_label=source_a_label,
            source_b_label=source_b_label,
            source_a_doc_ids=ids_a,
            source_b_doc_ids=ids_b,
        )
        return format_reconciliation_detail(db, rec)

    return await run_in_threadpool(_run_batch)


@router.get("", summary="List all reconciliation runs")
def list_reconciliations(
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    runs = db.execute(select(Reconciliation).order_by(Reconciliation.created_at.desc())).scalars().all()
    items = [
        {
            "id": r.id,
            "name": r.name,
            "source_a_label": r.source_a_label,
            "source_b_label": r.source_b_label,
            "status": r.status,
            "summary": r.summary_json,
            "created_at": r.created_at.isoformat(),
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        }
        for r in runs
    ]
    return {"total": len(items), "limit": limit, "offset": offset, "items": items[offset : offset + limit]}


@router.get("/{reconciliation_id}", summary="Get reconciliation detail or download CSV/XLSX via ?export=csv|xlsx")
def get_reconciliation(
    reconciliation_id: str,
    export: Literal["csv", "xlsx"] | None = Query(default=None),
    db: Session = Depends(get_db),
) -> Any:
    rec = db.get(Reconciliation, reconciliation_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="Reconciliation run not found")
    detail = format_reconciliation_detail(db, rec)

    if export == "csv":
        data = export_reconciliation_csv(detail)
        return Response(
            content=data,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="reconciliation_{rec.id[:8]}.csv"'},
        )
    if export == "xlsx":
        data = export_reconciliation_xlsx(detail)
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="reconciliation_{rec.id[:8]}.xlsx"'},
        )
    return detail


@router.get("/{reconciliation_id}/export", summary="Download reconciliation report as CSV or XLSX")
def export_reconciliation(
    reconciliation_id: str,
    fmt: Literal["csv", "xlsx"] = Query(default="csv", alias="format"),
    db: Session = Depends(get_db),
) -> Response:
    return get_reconciliation(reconciliation_id, export=fmt, db=db)
