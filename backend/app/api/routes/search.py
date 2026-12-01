"""REST API route for keyword, semantic (pgvector), and hybrid (RRF) search."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.pipeline.search_index import SearchMode, search_documents

router = APIRouter(prefix="/api/v1/search", tags=["search"])


@router.get("", summary="Keyword, semantic (pgvector), and hybrid (RRF) document search")
def search_api(
    q: str = Query(default="", description="Search query (invoice number, supplier, item, or natural language)"),
    mode: SearchMode = Query(default="hybrid", description="Search mode: keyword | semantic | hybrid"),
    status: str | None = Query(default=None),
    supplier: str | None = Query(default=None),
    customer: str | None = Query(default=None),
    currency: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    amount_min: Decimal | None = Query(default=None),
    amount_max: Decimal | None = Query(default=None),
    has_issues: bool | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return search_documents(
        db,
        q=q,
        mode=mode,
        status_filter=status,
        supplier=supplier,
        customer=customer,
        currency=currency,
        date_from=date_from,
        date_to=date_to,
        amount_min=amount_min,
        amount_max=amount_max,
        has_issues=has_issues,
        limit=limit,
        offset=offset,
    )
