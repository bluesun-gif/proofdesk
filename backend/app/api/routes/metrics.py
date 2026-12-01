"""REST API route for live operational KPIs and committed make eval / stress benchmark metrics."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import Document, Extraction, Job, Reconciliation, ValidationIssue
from app.db.session import get_db

router = APIRouter(prefix="/api/v1/metrics", tags=["metrics"])


def _find_eval_file(filename: str) -> dict[str, Any] | None:
    candidates = (
        Path(__file__).resolve().parents[3] / "eval" / "results" / filename,
        Path(__file__).resolve().parents[4] / "eval" / "results" / filename,
        Path("/app/eval/results") / filename,
    )
    for path in candidates:
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return None
    return None


@router.get("", summary="Operational dashboard metrics and latest evaluation benchmark report")
def get_metrics(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    total_docs = int(db.execute(select(func.count(Document.id))).scalar_one() or 0)

    start_of_today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    processed_today = int(
        db.execute(select(func.count(Document.id)).where(Document.created_at >= start_of_today)).scalar_one() or 0
    )

    status_rows = db.execute(select(Document.status, func.count(Document.id)).group_by(Document.status)).all()
    by_status = {str(st): int(cnt) for st, cnt in status_rows}

    needs_review_count = by_status.get("needs_review", 0)
    failed_count = by_status.get("failed", 0)
    approved_count = by_status.get("approved", 0)
    extracted_count = by_status.get("extracted", 0)
    failure_rate_pct = round((failed_count / total_docs) * 100.0, 2) if total_docs > 0 else 0.0

    open_issues_count = int(
        db.execute(select(func.count(ValidationIssue.id)).where(ValidationIssue.resolved.is_(False))).scalar_one() or 0
    )

    avg_conf_raw = db.execute(
        select(func.avg(Extraction.overall_confidence)).where(Extraction.is_current.is_(True))
    ).scalar_one()
    avg_confidence = round(float(avg_conf_raw), 4) if avg_conf_raw is not None else None

    finished_jobs = db.execute(
        select(Job.started_at, Job.finished_at)
        .where(Job.started_at.is_not(None), Job.finished_at.is_not(None))
        .order_by(Job.created_at.desc())
        .limit(200)
    ).all()
    durations_ms = [
        max(0.0, (fin - start).total_seconds() * 1000.0)
        for start, fin in finished_jobs
        if start is not None and fin is not None
    ]
    avg_processing_ms = round(sum(durations_ms) / len(durations_ms), 1) if durations_ms else None

    total_reconciliations = int(db.execute(select(func.count(Reconciliation.id))).scalar_one() or 0)

    mode = settings.active_extraction_mode
    mode_labels = {
        "rules_only": "Rules-Only Mode (No API Key Required)",
        "gemini": f"Gemini Cascade ({settings.gemini_model})",
        "ollama": f"Ollama Local ({settings.ollama_model})",
        "openai_compatible": f"OpenAI-Compatible ({settings.openai_compat_model or 'custom'})",
    }

    return {
        "operational": {
            "total_documents": total_docs,
            "processed_today": processed_today,
            "by_status": by_status,
            "extracted_count": extracted_count,
            "needs_review_count": needs_review_count,
            "approved_count": approved_count,
            "failed_count": failed_count,
            "failure_rate_pct": failure_rate_pct,
            "open_issues_count": open_issues_count,
            "avg_confidence": avg_confidence,
            "avg_processing_ms": avg_processing_ms,
            "total_reconciliations": total_reconciliations,
            "extraction_mode": mode,
            "extraction_mode_label": mode_labels[mode],
            "llm_model": settings.active_llm_model,
        },
        "evaluation": _find_eval_file("latest_eval.json"),
        "stress_1000_page": _find_eval_file("stress_1000_page.json"),
        "stress_200_scanned": _find_eval_file("stress_200_scanned.json"),
    }
