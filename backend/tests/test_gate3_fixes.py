"""Regression tests for Gate 3 blockers: async 202 queue, sroie_003 exact receipt, and selective manual provenance."""

from __future__ import annotations

import io
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import Settings, get_settings
from app.db.models import Base, Job
from app.db.session import get_db
from app.main import create_app
from app.pipeline.extractor import extract_invoice_from_pages
from app.pipeline.parsers.image_parser import parse_image_bytes
from app.pipeline.types import ParsedPage, WordBox

API_KEY = "proofdesk-dev-key-change-me"


def _make_isolated_client(
    tmp_path: Path,
    *,
    db_name: str,
    force_async_dispatch: bool = False,
):
    db_file = tmp_path / db_name
    test_engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=test_engine)
    TestingSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
    test_settings = Settings(
        _env_file=None,
        PROOFDESK_API_KEY=API_KEY,
        PROOFDESK_JWT_SECRET="test-jwt-secret-32-bytes-minimum",
        PROOFDESK_STORAGE_DIR=str(tmp_path / "storage"),
        DATABASE_URL=f"sqlite:///{db_file.as_posix()}",
        PROOFDESK_FORCE_ASYNC_DISPATCH=force_async_dispatch,
        GEMINI_API_KEY="",
        OLLAMA_BASE_URL="",
        OPENAI_COMPAT_BASE_URL="",
    )

    def _override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app = create_app()
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    return app, TestingSession, test_engine


def _make_pdf_bytes(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    y = 740
    for ln in lines:
        c.drawString(50, y, ln)
        y -= 18
    c.showPage()
    c.save()
    return buf.getvalue()


def test_20_file_upload_returns_202_with_job_ids_in_under_2_seconds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every upload stores bytes, queues to Celery, and returns 202 + job_ids in < 2 seconds for 20 files."""
    monkeypatch.setenv("PROOFDESK_FAST_EMBED_FALLBACK", "1")
    app, TestingSession, test_engine = _make_isolated_client(
        tmp_path,
        db_name="async20.db",
        force_async_dispatch=True,
    )

    queued_calls: list[tuple[str, str, bool]] = []

    def _fake_delay(job_id: str, file_id: str, force_rules_only: bool = False) -> SimpleNamespace:
        queued_calls.append((job_id, file_id, force_rules_only))
        return SimpleNamespace(id=f"celery-task-{len(queued_calls)}")

    files_payload = []
    for i in range(20):
        if i % 2 == 0:
            content = _make_pdf_bytes(
                [
                    f"From: Async Vendor {i} Ltd.",
                    f"Invoice Number: INV-ASYNC-{i:03d}",
                    "Invoice Date: 2026-11-20",
                    "Subtotal: USD 100.00",
                    "Tax: USD 10.00",
                    "Total: USD 110.00",
                ]
            )
            files_payload.append(("files", (f"batch_{i:02d}.pdf", content, "application/pdf")))
        else:
            csv_bytes = (
                f"invoice_number,invoice_date,supplier_name,customer_name,subtotal,tax,total,currency\n"
                f"INV-CSV-{i:03d},2026-11-20,CSV Vendor {i},Buyer Inc,200.00,20.00,220.00,USD\n"
            ).encode()
            files_payload.append(("files", (f"batch_{i:02d}.csv", csv_bytes, "text/csv")))

    try:
        with patch("app.tasks.pipeline.process_stored_file_task.delay", side_effect=_fake_delay):
            with TestClient(app) as client:
                t0 = time.perf_counter()
                resp = client.post(
                    "/api/v1/documents?force_rules_only=true",
                    headers={"X-API-Key": API_KEY},
                    files=files_payload,
                )
                elapsed = time.perf_counter() - t0

        assert resp.status_code == 202, resp.text
        assert elapsed < 2.0, f"20-file upload took {elapsed:.3f}s (must be < 2.0s)"

        body = resp.json()
        assert body["count"] == 20
        assert len(body["job_ids"]) == 20
        assert len(queued_calls) == 20
        for item in body["results"]:
            assert item["status"] == "queued"
            assert item["queued"] is True
            assert item["job_id"] in body["job_ids"]
            assert item["celery_task_id"].startswith("celery-task-")

        # Verify all 20 Job rows exist in isolated DB in queued state
        db = TestingSession()
        try:
            for jid in body["job_ids"]:
                job = db.get(Job, jid)
                assert job is not None
                assert job.status == "queued"
        finally:
            db.close()
    finally:
        test_engine.dispose()


def test_sroie_003_exact_ocr_text_extracts_436_20_ignoring_gst_summary() -> None:
    """Exact OCR transcript of X51005200931.jpg must extract total=436.20, not 411.50 from Sub Total or GST SUMMARY."""
    ocr_text = (
        "102038\n"
        "PERNIAGAAN ZHENG HUI\n"
        "JM0325955-V\n"
        "NO.59 JALAN PERMAS 9/5\n"
        "81750 JOHOR BAHRU\n"
        "SIMPLIFIED TAX INVOICE\n"
        "GOGIANT ENGINEERING (M) SDN BHD\n"
        "Recelpt #: CS00082258\n"
        "Cashier: USER Salesperson: Date. 09/02/2018\n"
        "Item Qty (RM) RSP Amnount (RM)\n"
        "TOT QTY: 45\n"
        "(Excluded GST) Sub Total (RM) 411.50\n"
        "Discount (RM) : 000\n"
        "Total GST (RM) : 24.69\n"
        "Rounding (RM) : 0.01\n"
        "Total (RM) : 436.20\n"
        "CASH : 436.20\n"
        "Change (RM) : 0.00\n"
        "GST SUMMARY\n"
        "SR Tax Code % Amount GST\n"
        "6 411.50 24.69\n"
        "Total: 411.50 24.69\n"
        "GOODS SOLD ARE NOT RETURNABLE.\n"
        "THANK YOU.\n"
    )
    words = [
        WordBox(text=tok, page=1, bbox=[0.1, 0.1, 0.3, 0.12], confidence=0.95)
        for tok in ocr_text.split()
    ]
    page = ParsedPage(page_number=1, width=600.0, height=1200.0, text=ocr_text, words=words, status="ok")
    res = extract_invoice_from_pages([page], force_rules_only=True)

    assert res.total.value == Decimal("436.20"), f"Expected 436.20, got {res.total}"
    assert res.subtotal.value == Decimal("411.50")
    assert res.tax.value == Decimal("24.69")
    assert res.currency.value == "MYR"
    assert res.invoice_date.value == date(2018, 2, 9)
    assert res.supplier_name.value == "PERNIAGAAN ZHENG HUI"


def test_sroie_003_real_image_file_extracts_436_20() -> None:
    """When real SROIE receipt X51005200931.jpg is present, full OCR + rules + grounding must return total=436.20."""
    receipt_path = Path(__file__).resolve().parents[2] / "eval" / "dataset" / "sroie_real" / "X51005200931.jpg"
    if not receipt_path.is_file():
        pytest.skip("Real SROIE receipt X51005200931.jpg not downloaded in this environment")

    parsed = parse_image_bytes(receipt_path.read_bytes(), receipt_path.name)
    assert parsed.status == "ok" and parsed.pages
    res = extract_invoice_from_pages(parsed.pages, force_rules_only=True)

    assert res.total.value == Decimal("436.20"), f"Real receipt total mismatch: {res.total}"
    assert res.subtotal.value == Decimal("411.50")
    assert res.tax.value == Decimal("24.69")
    assert res.currency.value == "MYR"
    assert res.invoice_date.value == date(2018, 2, 9)


def test_manual_correction_only_marks_edited_fields_as_manual(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Correcting only total must leave all untouched fields & line items with original method, confidence & source."""
    monkeypatch.setenv("PROOFDESK_FAST_EMBED_FALLBACK", "1")
    app, _TestingSession, test_engine = _make_isolated_client(
        tmp_path,
        db_name="honest_patch.db",
        force_async_dispatch=False,
    )

    pdf_bytes = _make_pdf_bytes(
        [
            "From: Horizon Components Ltd.",
            "Bill To: Meridian Retail Corp.",
            "Invoice Number: INV-HONEST-777",
            "Invoice Date: 2026-10-15",
            "Currency: USD",
            "Description Qty Unit Price Amount",
            "Industrial Sensor Pack 2 100.00 200.00",
            "Subtotal: USD 200.00",
            "Tax: USD 20.00",
            "Total: USD 235.00",  # intentional 15.00 math mismatch -> needs_review
        ]
    )

    try:
        with TestClient(app) as client:
            up = client.post(
                "/api/v1/documents?force_rules_only=true",
                headers={"X-API-Key": API_KEY},
                files=[("files", ("honest_patch.pdf", pdf_bytes, "application/pdf"))],
            )
            assert up.status_code == 202
            doc_id = up.json()["results"][0]["document_ids"][0]

            before_resp = client.get(f"/api/v1/documents/{doc_id}/extraction").json()
            before = before_resp["current"]
            assert before["version"] == 1
            orig_fields = before["fields"]
            orig_lines = before["line_items"]
            assert orig_fields["supplier_name"]["method"] == "rule"
            assert orig_fields["supplier_name"]["confidence"] < 1.0
            assert orig_fields["supplier_name"]["source"]["bbox"] is not None

            # PATCH changing ONLY total, while ALSO echoing untouched fields and unchanged line_items
            patch_resp = client.patch(
                f"/api/v1/documents/{doc_id}/extraction",
                headers={"X-API-Key": API_KEY},
                json={
                    "invoice_number": before["values"]["invoice_number"],
                    "invoice_date": before["values"]["invoice_date"],
                    "supplier_name": before["values"]["supplier_name"],
                    "customer_name": before["values"]["customer_name"],
                    "subtotal": before["values"]["subtotal"],
                    "tax": before["values"]["tax"],
                    "total": "220.00",
                    "currency": before["values"]["currency"],
                    "line_items": [
                        {
                            "description": li["description"],
                            "quantity": li["quantity"],
                            "unit_price": li["unit_price"],
                            "amount": li["amount"],
                            "currency": li["currency"],
                        }
                        for li in orig_lines
                    ],
                    "reason": "Fixed OCR total from 235.00 to 220.00",
                },
            )
            assert patch_resp.status_code == 200, patch_resp.text
            after_body = patch_resp.json()
            after = after_body["extraction"]
            assert after["version"] == 2
            assert after_body["status"] == "extracted"

            # Edited field becomes manual @ 100%
            assert after["values"]["total"] == "220.00"
            assert after["fields"]["total"]["method"] == "manual"
            assert after["fields"]["total"]["confidence"] == 1.0

            # Untouched scalar fields MUST retain original method, confidence, and source proof!
            untouched_fields = (
                "invoice_number",
                "invoice_date",
                "supplier_name",
                "customer_name",
                "subtotal",
                "tax",
                "currency",
            )
            for k in untouched_fields:
                assert after["fields"][k]["method"] == orig_fields[k]["method"], f"{k} method wrongly mutated!"
                assert after["fields"][k]["confidence"] == orig_fields[k]["confidence"], (
                    f"{k} confidence wrongly mutated!"
                )
                assert after["fields"][k]["source"] == orig_fields[k]["source"], f"{k} source wrongly mutated!"

            # Untouched line items MUST retain original method, confidence, and source proof!
            assert len(after["line_items"]) == len(orig_lines) == 1
            assert after["line_items"][0]["source"]["method"] == orig_lines[0]["source"]["method"]
            assert after["line_items"][0]["confidence"] == orig_lines[0]["confidence"]
            assert after["line_items"][0]["source"]["bbox"] == orig_lines[0]["source"]["bbox"]

            # Overall confidence is honest mean (< 1.0), NOT hardcoded 1.0
            assert after["overall_confidence"] < 1.0

            # Audit log records ONLY the field that actually changed ('total')
            hist = client.get(f"/api/v1/documents/{doc_id}/extraction").json()
            assert len(hist["corrections"]) == 1
            assert list(hist["corrections"][0]["changes"].keys()) == ["total"]

            # PATCH with no recognised editable fields MUST return 422 and NOT create an empty version
            for bad_payload in ({}, {"reason": "no fields"}, {"unknown_field": "abc", "reason": "typo"}):
                bad_resp = client.patch(
                    f"/api/v1/documents/{doc_id}/extraction",
                    headers={"X-API-Key": API_KEY},
                    json=bad_payload,
                )
                assert bad_resp.status_code == 422, f"Expected 422 for {bad_payload}, got {bad_resp.status_code}"

            hist_after = client.get(f"/api/v1/documents/{doc_id}/extraction").json()
            assert hist_after["current"]["version"] == 2
            assert len(hist_after["versions"]) == 2
            assert len(hist_after["corrections"]) == 1
    finally:
        test_engine.dispose()
