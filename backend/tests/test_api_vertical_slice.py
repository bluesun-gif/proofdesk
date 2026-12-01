"""Integration test for the complete Gate 2 vertical slice:
Upload -> Parse/OCR -> Extract -> Ground -> Validate -> DB -> API -> Manual Correction -> Audit.
"""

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
def api_client(tmp_path: Path):
    db_file = tmp_path / "test_vertical.db"
    test_engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=test_engine)
    TestingSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)

    test_settings = Settings(
        _env_file=None,
        PROOFDESK_API_KEY="test-write-key",
        PROOFDESK_STORAGE_DIR=str(tmp_path / "storage"),
        DATABASE_URL=f"sqlite:///{db_file}",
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

    with TestClient(app) as client:
        yield client, {"X-API-Key": "test-write-key"}

    test_engine.dispose()


def test_full_vertical_slice_upload_extract_validate_correct_audit(api_client) -> None:
    client, headers = api_client

    # 1. Write endpoint rejects unauthenticated upload
    unauth = client.post(
        "/api/v1/documents",
        files=[("files", ("inv.pdf", b"%PDF-1.4", "application/pdf"))],
    )
    assert unauth.status_code == 401

    # 2. Upload a clean digital invoice PDF
    clean_pdf = _make_pdf(
        [
            "INVOICE",
            "From: Meridian Cloud Ltd.",
            "Bill To: Evergreen Logistics",
            "Invoice Number: INV-SLICE-101",
            "Invoice Date: 2026-11-18",
            "Currency: USD",
            "Description Qty Unit Price Amount",
            "GPU Compute Hours 4 125.00 500.00",
            "Object Storage 1 50.00 50.00",
            "Subtotal: 550.00",
            "Tax: 55.00",
            "Total Due: 605.00",
        ]
    )
    up = client.post(
        "/api/v1/documents?force_rules_only=true",
        headers=headers,
        files=[("files", ("meridian_101.pdf", clean_pdf, "application/pdf"))],
    )
    assert up.status_code == 201
    res0 = up.json()["results"][0]
    assert res0["status"] == "extracted"
    assert res0["idempotent_reuse"] is False
    doc_id = res0["document_ids"][0]
    job_id = res0["job_id"]

    # 3. Re-uploading identical file hash triggers idempotent reuse
    up_again = client.post(
        "/api/v1/documents?force_rules_only=true",
        headers=headers,
        files=[("files", ("meridian_101_copy.pdf", clean_pdf, "application/pdf"))],
    )
    assert up_again.status_code == 201
    assert up_again.json()["results"][0]["idempotent_reuse"] is True
    assert up_again.json()["results"][0]["document_ids"] == [doc_id]

    # 4. Inspect via GET /documents, /documents/{id}, /extraction, /pages/1/image, /jobs/{id}
    listing = client.get("/api/v1/documents")
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["invoice_number"] == "INV-SLICE-101"

    detail = client.get(f"/api/v1/documents/{doc_id}")
    assert detail.status_code == 200
    assert detail.json()["extraction"]["values"]["total"] == "605.00"
    assert detail.json()["pages"][0]["has_image"] is True

    img_resp = client.get(f"/api/v1/documents/{doc_id}/pages/1/image")
    assert img_resp.status_code == 200
    assert img_resp.headers["content-type"] == "image/png"

    job_resp = client.get(f"/api/v1/jobs/{job_id}")
    assert job_resp.status_code == 200
    assert job_resp.json()["status"] == "succeeded"
    assert len(job_resp.json()["events"]) >= 3

    # 5. Upload an invoice with a deliberate math error -> needs_review -> PATCH correction -> extracted
    bad_math_pdf = _make_pdf(
        [
            "INVOICE",
            "From: Harbor Tech Co.",
            "Bill To: Maple Retail",
            "Invoice Number: INV-MATH-202",
            "Invoice Date: 2026-11-19",
            "Currency: USD",
            "Description Qty Unit Price Amount",
            "Consulting Retainer 2 200.00 400.00",
            "Subtotal: 400.00",
            "Tax: 40.00",
            "Total Due: 499.00",  # Wrong! Should be 440.00
        ]
    )
    up_bad = client.post(
        "/api/v1/documents?force_rules_only=true",
        headers=headers,
        files=[("files", ("bad_math.pdf", bad_math_pdf, "application/pdf"))],
    )
    assert up_bad.status_code == 201
    bad_doc_id = up_bad.json()["results"][0]["document_ids"][0]
    assert up_bad.json()["results"][0]["status"] == "needs_review"

    ext_before = client.get(f"/api/v1/documents/{bad_doc_id}/extraction").json()
    rule_codes = {i["rule_code"] for i in ext_before["current"]["validation_issues"]}
    assert "TOTAL_MATH_MISMATCH" in rule_codes

    # Correct total via PATCH -> creates version 2, writes audit log, re-runs validation -> extracted!
    patch_resp = client.patch(
        f"/api/v1/documents/{bad_doc_id}/extraction",
        headers=headers,
        json={"total": "440.00", "reason": "Corrected vendor arithmetic typo"},
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    assert patched["status"] == "extracted"
    assert patched["extraction"]["version"] == 2
    assert patched["changes"]["total"] == {"old": "499.00", "new": "440.00"}

    ext_after = client.get(f"/api/v1/documents/{bad_doc_id}/extraction").json()
    assert len(ext_after["versions"]) == 2
    assert len(ext_after["corrections"]) == 1
    assert ext_after["corrections"][0]["reason"] == "Corrected vendor arithmetic typo"

    # 6. Upload corrupt file -> clean failed status + retry endpoint works without crashing
    up_corrupt = client.post(
        "/api/v1/documents?force_rules_only=true",
        headers=headers,
        files=[("files", ("corrupt.pdf", b"%PDF-1.7\nbroken", "application/pdf"))],
    )
    assert up_corrupt.status_code == 201
    c_res = up_corrupt.json()["results"][0]
    assert c_res["status"] == "failed"
    assert c_res["failure_reason"]

    retry_resp = client.post(f"/api/v1/jobs/{c_res['job_id']}/retry", headers=headers)
    assert retry_resp.status_code == 200
    assert retry_resp.json()["result"]["status"] == "failed"
