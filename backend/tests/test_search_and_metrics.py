"""Tests for keyword, semantic, and hybrid (RRF) search, re-indexing on correction, and /metrics."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import create_app


def _make_pdf(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setFont("Helvetica", 11)
    y = 740
    for ln in lines:
        c.drawString(50, y, ln)
        y -= 20
    c.showPage()
    c.save()
    return buf.getvalue()


@pytest.fixture()
def seeded_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PROOFDESK_FAST_EMBED_FALLBACK", "1")
    db_file = tmp_path / "test_search.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    settings = Settings(
        _env_file=None,
        PROOFDESK_API_KEY="search-key",
        PROOFDESK_STORAGE_DIR=str(tmp_path / "storage"),
        DATABASE_URL=f"sqlite:///{db_file}",
        GEMINI_API_KEY="",
    )

    def _override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app = create_app()
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings

    headers = {"X-API-Key": "search-key"}
    with TestClient(app) as client:
        docs_data = [
            (
                "cloud.pdf",
                [
                    "INVOICE",
                    "From: Meridian Cloud Ltd.",
                    "Bill To: Evergreen Logistics",
                    "Invoice Number: INV-SRCH-101",
                    "Invoice Date: 2026-10-12",
                    "Currency: USD",
                    "Description Qty Unit Price Amount",
                    "Kubernetes Cluster Hosting 2 300.00 600.00",
                    "Subtotal: 600.00",
                    "Tax: 60.00",
                    "Total Due: 660.00",
                ],
            ),
            (
                "freight.pdf",
                [
                    "INVOICE",
                    "From: Beacon Freight GmbH",
                    "Bill To: Harbor Retail",
                    "Invoice Number: INV-SRCH-202",
                    "Invoice Date: 2026-11-18",
                    "Currency: EUR",
                    "Description Qty Unit Price Amount",
                    "Ocean Container Freight Shipping 1 1200.00 1200.00",
                    "Subtotal: 1200.00",
                    "Tax: 228.00",
                    "Total Due: 1428.00",
                ],
            ),
            (
                "flagged.pdf",
                [
                    "INVOICE",
                    "From: Summit Medical Supplies",
                    "Bill To: Maple Clinic",
                    "Invoice Number: INV-SRCH-303",
                    "Invoice Date: 2026-11-25",
                    "Currency: GBP",
                    "Description Qty Unit Price Amount",
                    "Surgical Gloves Box 5 20.00 100.00",
                    "Subtotal: 100.00",
                    "Tax: 20.00",
                    "Total Due: 199.00",  # deliberate math error -> needs_review
                ],
            ),
        ]
        doc_ids: list[str] = []
        for fname, lines in docs_data:
            resp = client.post(
                "/api/v1/documents?force_rules_only=true",
                headers=headers,
                files=[("files", (fname, _make_pdf(lines), "application/pdf"))],
            )
            assert resp.status_code == 202
            doc_ids.append(resp.json()["results"][0]["document_ids"][0])

        yield client, headers, doc_ids

    engine.dispose()


def test_keyword_search_exact_invoice_number_and_highlight(seeded_client) -> None:
    client, _, _ = seeded_client
    r = client.get("/api/v1/search?q=INV-SRCH-202&mode=keyword")
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "keyword"
    assert body["total"] == 1
    assert body["items"][0]["invoice_number"] == "INV-SRCH-202"
    assert "<mark>" in body["items"][0]["snippet"]


def test_semantic_search_ranks_relevant_document_first(seeded_client) -> None:
    client, _, _ = seeded_client
    r = client.get("/api/v1/search?q=Kubernetes+Hosting+Cloud&mode=semantic")
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "semantic"
    assert body["total"] >= 1
    assert body["items"][0]["invoice_number"] == "INV-SRCH-101"
    assert body["items"][0]["semantic_score"] is not None


def test_hybrid_rrf_search_combines_keyword_and_semantic_scores(seeded_client) -> None:
    client, _, _ = seeded_client
    r = client.get("/api/v1/search?q=Beacon+Freight+Container&mode=hybrid")
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "hybrid"
    assert body["total"] >= 1
    top = body["items"][0]
    assert top["invoice_number"] == "INV-SRCH-202"
    assert top["keyword_rank"] == 1
    assert top["semantic_rank"] is not None
    assert top["score"] > 0


def test_search_structured_filters_currency_status_issues_date_and_amount(seeded_client) -> None:
    client, _, _ = seeded_client
    assert client.get("/api/v1/search?q=&currency=EUR").json()["total"] == 1
    assert client.get("/api/v1/search?q=&has_issues=true").json()["total"] == 1
    assert client.get("/api/v1/search?q=&has_issues=false").json()["total"] == 2
    assert client.get("/api/v1/search?q=&status=needs_review").json()["total"] == 1
    assert client.get("/api/v1/search?q=&supplier=Meridian").json()["total"] == 1
    assert client.get("/api/v1/search?q=&customer=Maple").json()["total"] == 1
    assert client.get("/api/v1/search?q=&date_from=2026-11-01&date_to=2026-11-30").json()["total"] == 2
    assert client.get("/api/v1/search?q=&amount_min=500&amount_max=1000").json()["total"] == 1
    assert client.get("/api/v1/search?q=&limit=1&offset=1").json()["total"] == 3
    assert len(client.get("/api/v1/search?q=&limit=1&offset=1").json()["items"]) == 1


def test_manual_correction_reindexes_document_for_search(seeded_client) -> None:
    client, headers, doc_ids = seeded_client
    # Initially searching for "Apex Biotech" yields 0 keyword results
    before = client.get("/api/v1/search?q=Apex+Biotech&mode=keyword").json()
    assert before["total"] == 0

    # Patch supplier_name -> triggers re-index immediately
    p = client.patch(
        f"/api/v1/documents/{doc_ids[0]}/extraction",
        headers=headers,
        json={"supplier_name": "Apex Biotech Labs", "reason": "Corrected vendor rename"},
    )
    assert p.status_code == 200

    after = client.get("/api/v1/search?q=Apex+Biotech&mode=keyword").json()
    assert after["total"] == 1
    assert after["items"][0]["document_id"] == doc_ids[0]


def test_metrics_endpoint_returns_live_operational_kpis(seeded_client) -> None:
    client, _, _ = seeded_client
    r = client.get("/api/v1/metrics")
    assert r.status_code == 200
    body = r.json()
    op = body["operational"]
    assert op["total_documents"] == 3
    assert op["extracted_count"] == 2
    assert op["needs_review_count"] == 1
    assert op["failed_count"] == 0
    assert op["failure_rate_pct"] == 0.0
    assert op["open_issues_count"] >= 1
    assert op["extraction_mode"] == "rules_only"


def test_documents_file_type_filter(seeded_client) -> None:
    client, _, _ = seeded_client
    assert client.get("/api/v1/documents?file_type=pdf").json()["total"] == 3
    assert client.get("/api/v1/documents?file_type=xlsx").json()["total"] == 0
