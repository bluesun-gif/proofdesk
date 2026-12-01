"""Tests for Gate 3 carry-over fixes (sroie_003, (RM), KWD SKU), LLM cascade + 429 backoff, fan-out & SSE."""

from __future__ import annotations

import io
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.config import Settings, get_settings
from app.db.base import Base
from app.db.models import Document, FileRecord, Job, Page
from app.db.session import get_db
from app.main import create_app
from app.pipeline.extractor import extract_invoice_from_pages, should_escalate_to_llm
from app.pipeline.llm_providers import BaseLLMProvider, GeminiProvider
from app.pipeline.normalizers import normalize_currency
from app.pipeline.rules_extractor import extract_from_pages_rules
from app.pipeline.types import ParsedPage, WordBox
from app.storage.local import LocalStorageBackend
from app.tasks.pipeline import enqueue_pdf_fanout_job, finalize_fanout_core


def _make_multipage_pdf(pages_lines: list[list[str]]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setFont("Helvetica", 11)
    for lines in pages_lines:
        y = 740
        for ln in lines:
            c.drawString(50, y, ln)
            y -= 20
        c.showPage()
    c.save()
    return buf.getvalue()


def test_carryover_sroie_003_never_uses_subtotal_or_excl_gst_as_total() -> None:
    """Carry-over fix (a) & (b): '(Excluded GST) Sub Total (RM) 411.50' must NOT override 'Total (RM) : 436.20'."""
    page = ParsedPage(
        page_number=1,
        width=600,
        height=900,
        text=(
            "PERNIAGAAN ZHENG HUI\n"
            "TAX INVOICE\n"
            "Invoice No: CS00082258\n"
            "Date: 09/02/2018\n"
            "(Excluded GST) Sub Total (RM) 411.50\n"
            "GST @6% : 24.70\n"
            "Total (RM) : 436.20\n"
        ),
        words=[
            WordBox(text="CS00082258", page=1, bbox=[0.2, 0.1, 0.4, 0.12], confidence=0.96),
            WordBox(text="09/02/2018", page=1, bbox=[0.2, 0.14, 0.4, 0.16], confidence=0.96),
            WordBox(text="(RM)", page=1, bbox=[0.5, 0.6, 0.6, 0.62], confidence=0.96),
            WordBox(text="411.50", page=1, bbox=[0.7, 0.5, 0.85, 0.52], confidence=0.96),
            WordBox(text="436.20", page=1, bbox=[0.7, 0.6, 0.85, 0.62], confidence=0.98),
        ],
    )
    res = extract_invoice_from_pages([page], force_rules_only=True)
    assert res.supplier_name.value == "PERNIAGAAN ZHENG HUI"
    assert res.invoice_date.value == date(2018, 2, 9)
    assert res.subtotal.value == Decimal("411.50")
    assert res.total.value == Decimal("436.20")
    assert res.currency.value == "MYR"
    assert res.currency.source is not None


def test_carryover_excl_gst_and_before_tax_never_become_total() -> None:
    """When ONLY Excl. GST / Before Tax / Sub Total appears, total MUST stay None (never copy subtotal)."""
    page = ParsedPage(
        page_number=1,
        width=600,
        height=800,
        text=(
            "ACME TRADING SDN BHD\n"
            "Invoice No: INV-EXCL-1\n"
            "Date: 10/04/2026\n"
            "Amount Before Tax (RM): 100.00\n"
            "Total Excl. GST (RM): 100.00\n"
        ),
    )
    res = extract_from_pages_rules([page])
    assert res.total.value is None
    assert res.subtotal.value == Decimal("100.00")
    assert res.currency.value == "MYR"


def test_carryover_rm_parenthesized_and_no_false_kwd_on_shoe_sku() -> None:
    """Carry-over fix (b): '(RM)' -> MYR and product SKU 'SHOES KWD 805' must NOT match Kuwaiti Dinar."""
    assert normalize_currency("(RM)") == ("MYR", False, None)
    assert normalize_currency("Total (RM)") == ("MYR", False, None)

    page = ParsedPage(
        page_number=1,
        width=600,
        height=900,
        text=(
            "OJC MARKETING SDN BHD\n"
            "Invoice No: PEGIV-1030531\n"
            "Date: 02/01/2019\n"
            "KINGS SAFETY SHOES KWD 805 1 170.00 170.00\n"
            "Total (RM): 170.00\n"
        ),
    )
    res = extract_from_pages_rules([page])
    assert res.currency.value == "MYR"


def test_carryover_letterhead_ignores_priced_line_items() -> None:
    """Line items containing prices ('Packaging Tape Case 6 32.50 195.00') are never chosen as supplier."""
    page = ParsedPage(
        page_number=1,
        width=600,
        height=800,
        text=(
            "INVOICE\n"
            "Crescent Office Supplies\n"
            "Invoice Number: INV-2026-1013\n"
            "Invoice Date: 2026-01-29\n"
            "Packaging Tape Case 6 32.50 195.00\n"
            "Total Due: CAD 195.00\n"
        ),
    )
    res = extract_from_pages_rules([page])
    assert res.supplier_name.value == "Crescent Office Supplies"


def test_smart_llm_cascade_skips_clean_doc_and_escalates_incomplete_doc() -> None:
    """Cascade calls LLM 0 times on high-confidence valid rules docs, and escalates on missing/invalid docs."""

    class CountingLLM(BaseLLMProvider):
        mode = "gemini"
        model_name = "gemini-counting-stub"

        def __init__(self) -> None:
            self.calls = 0

        def extract_invoice(self, document_text: str, page_image_png: bytes | None = None) -> dict[str, Any]:
            self.calls += 1
            return {
                "invoice_number": "ERP-9001",
                "invoice_date": "2026-11-10",
                "supplier_name": "Atlas ERP Co.",
                "total": "250.00",
                "currency": "USD",
                "line_items": [],
            }

    clean_page = ParsedPage(
        page_number=1,
        width=600,
        height=800,
        text=(
            "INVOICE\nFrom: Northwind Supply Co.\nBill To: Harbor Retail\n"
            "Invoice Number: INV-CASC-1\nInvoice Date: 2026-11-10\nCurrency: USD\n"
            "Subtotal: 200.00\nTax: 20.00\nTotal Due: 220.00\n"
        ),
        words=[
            WordBox(text="Northwind", page=1, bbox=[0.1, 0.1, 0.2, 0.12], confidence=0.99),
            WordBox(text="Supply", page=1, bbox=[0.21, 0.1, 0.3, 0.12], confidence=0.99),
            WordBox(text="Co.", page=1, bbox=[0.31, 0.1, 0.36, 0.12], confidence=0.99),
            WordBox(text="INV-CASC-1", page=1, bbox=[0.2, 0.15, 0.4, 0.17], confidence=0.99),
            WordBox(text="2026-11-10", page=1, bbox=[0.2, 0.2, 0.35, 0.22], confidence=0.99),
            WordBox(text="USD", page=1, bbox=[0.2, 0.25, 0.28, 0.27], confidence=0.99),
            WordBox(text="200.00", page=1, bbox=[0.7, 0.4, 0.85, 0.42], confidence=0.99),
            WordBox(text="20.00", page=1, bbox=[0.7, 0.45, 0.85, 0.47], confidence=0.99),
            WordBox(text="220.00", page=1, bbox=[0.7, 0.5, 0.85, 0.52], confidence=0.99),
        ],
    )
    stub = CountingLLM()
    res_clean = extract_invoice_from_pages([clean_page], llm_provider=stub, use_cascade=True)
    assert stub.calls == 0
    assert res_clean.cascade_used_llm is False
    assert res_clean.cascade_reason == "high_confidence_rules_verified"

    # Unlabelled ERP page (rules miss invoice_number + total) -> MUST escalate!
    hard_page = ParsedPage(
        page_number=1,
        width=600,
        height=800,
        text=(
            "COMMERCIAL STATEMENT\nAtlas ERP Co.\nRef Code ERP-9001\n"
            "Booked On 2026-11-10\nSettlement Balance USD 250.00"
        ),
        words=[
            WordBox(text="ERP-9001", page=1, bbox=[0.2, 0.2, 0.4, 0.22], confidence=0.99),
            WordBox(text="250.00", page=1, bbox=[0.7, 0.5, 0.85, 0.52], confidence=0.99),
        ],
    )
    res_hard = extract_invoice_from_pages([hard_page], llm_provider=stub, use_cascade=True)
    assert stub.calls == 1
    assert res_hard.cascade_used_llm is True
    assert res_hard.invoice_number.value == "ERP-9001"
    assert res_hard.total.value == Decimal("250.00")


def test_gemini_429_rate_limit_backoff_recovers_cleanly() -> None:
    """GeminiProvider honors HTTP 429 + Retry-After header and recovers on retry."""
    attempts = {"n": 0}

    def _handler(_req: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] <= 2:
            return httpx.Response(429, headers={"Retry-After": "0.01"}, json={"error": "rate_limited"})
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": '{"invoice_number":"INV-429-OK","total":"99.00","currency":"USD"}'}]
                        }
                    }
                ]
            },
        )

    provider = GeminiProvider(
        api_key="test-key",
        max_retries=3,
        base_backoff_secs=0.01,
        transport=httpx.MockTransport(_handler),
    )
    out = provider.extract_invoice("Invoice INV-429-OK Total USD 99.00")
    assert out is not None
    assert out["invoice_number"] == "INV-429-OK"
    assert provider.rate_limit_retries == 2
    assert attempts["n"] == 3


def test_should_escalate_on_low_ocr_confidence() -> None:
    clean_ocr_page = ParsedPage(
        page_number=1,
        width=600,
        height=800,
        text=(
            "INVOICE\nFrom: Scan Co.\nInvoice Number: INV-S-1\n"
            "Invoice Date: 2026-11-10\nCurrency: USD\nTotal Due: 50.00"
        ),
        ocr_used=True,
        ocr_confidence=0.68,
    )
    rules_res = extract_invoice_from_pages([clean_ocr_page], force_rules_only=True)
    escalate, reason = should_escalate_to_llm(rules_res, [clean_ocr_page])
    assert escalate is True
    assert reason in {"low_ocr_quality"} or reason.startswith("low_confidence")


def test_inline_fanout_splits_multi_invoice_pdf_and_avoids_false_dup_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """6-page PDF (3 x 2-page invoices) fans out in 2-page chunks -> 3 split invoices, 0 false dup hashes."""
    monkeypatch.setenv("PROOFDESK_FAST_EMBED_FALLBACK", "1")
    db_file = tmp_path / "test_fanout.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    settings = Settings(
        _env_file=None,
        PROOFDESK_STORAGE_DIR=str(tmp_path / "storage"),
        DATABASE_URL=f"sqlite:///{db_file}",
        GEMINI_API_KEY="",
    )
    storage = LocalStorageBackend(settings.storage_dir)

    vendors = ["Northwind Supply Ltd.", "Beacon Logistics Inc.", "Meridian Cloud Corp."]
    pages: list[list[str]] = []
    for i, vendor in enumerate(vendors, start=1):
        pages.append(
            [
                "INVOICE",
                "Page 1 of 2",
                f"From: {vendor}",
                "Bill To: Client Corp",
                f"Invoice Number: INV-FAN-{i:03d}",
                f"Invoice Date: 2026-11-0{i}",
                "Currency: USD",
                "Description Qty Unit Price Amount",
                f"Service Pack {i} 1 100.00 100.00",
            ]
        )
        pages.append(
            [
                f"Invoice Number: INV-FAN-{i:03d} (Continued)",
                "Page 2 of 2",
                "Subtotal: 100.00",
                "Tax: 10.00",
                "Total Due: 110.00",
            ]
        )
    pdf_bytes = _make_multipage_pdf(pages)

    db = Session()
    try:
        res = enqueue_pdf_fanout_job(
            db,
            file_bytes=pdf_bytes,
            filename="three_invoices.pdf",
            storage=storage,
            settings=settings,
            force_rules_only=True,
            chunk_size=2,
            inline=True,
        )
        assert res["status"] == "succeeded"
        assert res["total_pages"] == 6
        assert len(res["document_ids"]) == 3

        job = db.get(Job, res["job_id"])
        assert job is not None
        assert job.processed_pages == 6
        assert job.failed_pages == 0

        docs = db.execute(select(Document).order_by(Document.invoice_index.asc())).scalars().all()
        assert len(docs) == 3
        assert all(d.status == "extracted" for d in docs)
    finally:
        db.close()
        engine.dispose()


def test_fanout_partial_page_failure_produces_partial_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """If 1 page fails in a multi-page fan-out, finalize_fanout_core keeps healthy pages and sets partial_success."""
    monkeypatch.setenv("PROOFDESK_FAST_EMBED_FALLBACK", "1")
    db_file = tmp_path / "test_fanout_partial.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    settings = Settings(
        _env_file=None,
        PROOFDESK_STORAGE_DIR=str(tmp_path / "storage"),
        DATABASE_URL=f"sqlite:///{db_file}",
        GEMINI_API_KEY="",
    )

    db = Session()
    try:
        frec = FileRecord(
            sha256="a" * 64,
            original_filename="partial.pdf",
            storage_key="partial.pdf",
            detected_mime="application/pdf",
            file_size_bytes=1234,
            page_count=2,
        )
        db.add(frec)
        db.flush()
        job = Job(
            job_type="ingest_fanout",
            status="running",
            total_pages=2,
            processed_pages=2,
            failed_pages=1,
        )
        db.add(job)
        db.flush()

        db.add(
            Page(
                file_id=frec.id,
                page_number=1,
                width=612,
                height=792,
                text_content=(
                    "INVOICE\nFrom: Healthy Co.\nInvoice Number: INV-OK-1\n"
                    "Invoice Date: 2026-11-10\nCurrency: USD\nTotal Due: 50.00"
                ),
                word_boxes_json=[],
                status="ok",
            )
        )
        db.add(
            Page(
                file_id=frec.id,
                page_number=2,
                status="failed",
                error_message="Corrupt stream on page 2",
            )
        )
        db.commit()

        fin = finalize_fanout_core(db, job_id=job.id, file_id=frec.id, settings=settings, force_rules_only=True)
        assert fin["status"] == "partial_success"
        assert fin["invoice_count"] == 1
    finally:
        db.close()
        engine.dispose()


def test_fanout_corrupt_pdf_preflight_and_sse_events_and_lazy_page_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tests async_mode API upload, corrupt PDF rejection, SSE /jobs/{id}/events stream, and lazy PNG render."""
    monkeypatch.setenv("PROOFDESK_FAST_EMBED_FALLBACK", "1")
    db_file = tmp_path / "test_sse.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    settings = Settings(
        _env_file=None,
        PROOFDESK_API_KEY="sse-key",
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
    headers = {"X-API-Key": "sse-key"}

    with TestClient(app) as client:
        # 1. Corrupt PDF with async_mode=true -> clean failed status
        bad = client.post(
            "/api/v1/documents?async_mode=true&force_rules_only=true",
            headers=headers,
            files=[("files", ("bad_async.pdf", b"%PDF-1.7\nbroken", "application/pdf"))],
        )
        assert bad.status_code == 201
        assert bad.json()["results"][0]["status"] == "failed"

        # 2. Valid PDF via async_mode=true -> inline fan-out on SQLite -> SSE replays snapshot/progress/done
        good_pdf = _make_multipage_pdf(
            [
                [
                    "INVOICE",
                    "From: SSE Vendor Ltd.",
                    "Invoice Number: INV-SSE-1",
                    "Invoice Date: 2026-11-18",
                    "Currency: USD",
                    "Total Due: 75.00",
                ]
            ]
        )
        ok = client.post(
            "/api/v1/documents?async_mode=true&force_rules_only=true",
            headers=headers,
            files=[("files", ("good_sse.pdf", good_pdf, "application/pdf"))],
        )
        assert ok.status_code == 201
        res0 = ok.json()["results"][0]
        job_id = res0["job_id"]
        doc_id = res0["document_ids"][0]

        sse = client.get(f"/api/v1/jobs/{job_id}/events")
        assert sse.status_code == 200
        assert "text/event-stream" in sse.headers["content-type"]
        assert "event: snapshot" in sse.text
        assert "event: done" in sse.text

        # Unknown job SSE -> 404
        assert client.get("/api/v1/jobs/nonexistent/events").status_code == 404

        # Clear image_storage_key to prove lazy render on demand still returns valid PNG
        db = TestingSession()
        try:
            page = db.execute(select(Page)).scalars().first()
            assert page is not None
            page.image_storage_key = None
            db.commit()
        finally:
            db.close()

        lazy_img = client.get(f"/api/v1/documents/{doc_id}/pages/1/image")
        assert lazy_img.status_code == 200
        assert lazy_img.headers["content-type"] == "image/png"
        assert len(lazy_img.content) > 1000

    engine.dispose()
