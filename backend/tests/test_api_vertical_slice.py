"""Integration test for the complete Gate 2 vertical slice:
Upload -> Parse/OCR -> Extract -> Ground -> Validate -> DB -> API -> Manual Correction -> Audit.
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import jwt
import openpyxl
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
from app.pipeline.extractor import extract_invoice_from_pages
from app.pipeline.parsers.router import parse_file_bytes
from app.pipeline.types import ParsedPage, WordBox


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
        PROOFDESK_JWT_SECRET="test-jwt-secret-32-bytes-minimum",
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
    assert up.status_code == 202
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
    assert up_again.status_code == 202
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
    assert up_bad.status_code == 202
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
    assert up_corrupt.status_code == 202
    c_res = up_corrupt.json()["results"][0]
    assert c_res["status"] == "failed"
    assert c_res["failure_reason"]

    retry_resp = client.post(f"/api/v1/jobs/{c_res['job_id']}/retry", headers=headers)
    assert retry_resp.status_code == 200
    assert retry_resp.json()["result"]["status"] == "failed"


def test_write_auth_api_key_and_bearer_jwt(api_client) -> None:
    """Write endpoints accept valid API key or Bearer JWT and reject invalid/expired tokens."""
    client, _ = api_client
    pdf = _make_pdf(
        [
            "INVOICE",
            "From: Auth Corp",
            "Invoice Number: INV-JWT-1",
            "Invoice Date: 2026-11-20",
            "Currency: USD",
            "Total Due: 100.00",
        ]
    )

    # Wrong API key -> 401
    r_bad_key = client.post(
        "/api/v1/documents?force_rules_only=true",
        headers={"X-API-Key": "wrong-key"},
        files=[("files", ("auth.pdf", pdf, "application/pdf"))],
    )
    assert r_bad_key.status_code == 401

    # Expired Bearer JWT -> 401
    expired_token = jwt.encode(
        {"sub": "reviewer-1", "exp": datetime.now(UTC) - timedelta(minutes=5)},
        "test-jwt-secret-32-bytes-minimum",
        algorithm="HS256",
    )
    r_expired = client.post(
        "/api/v1/documents?force_rules_only=true",
        headers={"Authorization": f"Bearer {expired_token}"},
        files=[("files", ("auth.pdf", pdf, "application/pdf"))],
    )
    assert r_expired.status_code == 401

    # Valid Bearer JWT -> 201
    valid_token = jwt.encode(
        {"sub": "reviewer-jwt", "exp": datetime.now(UTC) + timedelta(minutes=30)},
        "test-jwt-secret-32-bytes-minimum",
        algorithm="HS256",
    )
    r_ok = client.post(
        "/api/v1/documents?force_rules_only=true",
        headers={"Authorization": f"Bearer {valid_token}"},
        files=[("files", ("auth.pdf", pdf, "application/pdf"))],
    )
    assert r_ok.status_code == 202
    doc_id = r_ok.json()["results"][0]["document_ids"][0]

    # Approve using JWT records JWT sub as actor
    r_approve = client.post(
        f"/api/v1/documents/{doc_id}/approve",
        headers={"Authorization": f"Bearer {valid_token}"},
    )
    assert r_approve.status_code == 200
    assert r_approve.json()["status"] == "approved"
    assert r_approve.json()["approved_by"] == "reviewer-jwt"


def test_batch_upload_filters_pagination_patch_line_items_and_errors(api_client) -> None:
    """Exercise multi-format batch upload, every GET /documents filter, line-item PATCH, approve, 404s, retry-failed."""
    client, headers = api_client

    # Build 1 PDF (USD), 1 XLSX (EUR), 1 CSV (GBP)
    pdf_bytes = _make_pdf(
        [
            "INVOICE",
            "From: Alpha Cloud Inc.",
            "Bill To: Beta Retail",
            "Invoice Number: INV-FILT-1",
            "Invoice Date: 2026-10-05",
            "Currency: USD",
            "Description Qty Unit Price Amount",
            "Server Cluster 1 500.00 500.00",
            "Subtotal: 500.00",
            "Tax: 50.00",
            "Total Due: 550.00",
        ]
    )

    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "EU_Sheet"
    ws.append(["Invoice No", "Invoice Date", "Supplier", "Customer", "Subtotal", "Tax", "Total", "Currency"])
    ws.append(["INV-FILT-2", "2026-11-10", "EuroTech GmbH", "Gamma Corp", "1000.00", "190.00", "1190.00", "EUR"])
    xlsx_buf = io.BytesIO()
    wb.save(xlsx_buf)

    csv_buf = io.StringIO()
    w = csv.writer(csv_buf)
    w.writerow(["Invoice No", "Date", "Vendor", "Client", "Subtotal", "Tax", "Total", "Currency"])
    w.writerow(["INV-FILT-3", "2026-11-25", "Thames Supply Ltd", "Delta Stores", "100.00", "20.00", "120.00", "GBP"])
    csv_bytes = csv_buf.getvalue().encode("utf-8")

    # Multi-file batch upload in one request
    batch = client.post(
        "/api/v1/documents?force_rules_only=true",
        headers=headers,
        files=[
            ("files", ("alpha.pdf", pdf_bytes, "application/pdf")),
            (
                "files",
                (
                    "euro.xlsx",
                    xlsx_buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
            ),
            ("files", ("thames.csv", csv_bytes, "text/csv")),
        ],
    )
    assert batch.status_code == 202
    assert batch.json()["count"] == 3
    doc_ids = [r["document_ids"][0] for r in batch.json()["results"]]
    assert all(r["status"] == "extracted" for r in batch.json()["results"])

    # Query filters
    assert client.get("/api/v1/documents?currency=EUR").json()["total"] == 1
    assert client.get("/api/v1/documents?supplier=Thames").json()["total"] == 1
    assert client.get("/api/v1/documents?customer=Beta").json()["total"] == 1
    assert client.get("/api/v1/documents?date_from=2026-11-01&date_to=2026-11-30").json()["total"] == 2
    assert client.get("/api/v1/documents?amount_min=500&amount_max=1000").json()["total"] == 1
    assert client.get("/api/v1/documents?has_issues=false").json()["total"] == 3
    assert client.get("/api/v1/documents?has_issues=true").json()["total"] == 0
    assert client.get("/api/v1/documents?status=extracted").json()["total"] == 3

    # Pagination
    p1 = client.get("/api/v1/documents?limit=2&offset=0").json()
    p2 = client.get("/api/v1/documents?limit=2&offset=2").json()
    assert p1["total"] == 3
    assert len(p1["items"]) == 2
    assert len(p2["items"]) == 1

    # PATCH line items -> creates v2, then PATCH again -> creates v3
    p_v2 = client.patch(
        f"/api/v1/documents/{doc_ids[0]}/extraction",
        headers=headers,
        json={
            "line_items": [
                {
                    "description": "Server Cluster (Revised)",
                    "quantity": "2",
                    "unit_price": "250.00",
                    "amount": "500.00",
                    "currency": "USD",
                }
            ],
            "reason": "Split quantity into 2 nodes",
        },
    )
    assert p_v2.status_code == 200
    assert p_v2.json()["extraction"]["version"] == 2
    assert p_v2.json()["extraction"]["line_items"][0]["description"] == "Server Cluster (Revised)"

    p_v3 = client.patch(
        f"/api/v1/documents/{doc_ids[0]}/extraction",
        headers=headers,
        json={"customer_name": "Beta Retail Group", "reason": "Full legal name"},
    )
    assert p_v3.status_code == 200
    assert p_v3.json()["extraction"]["version"] == 3
    ext_hist = client.get(f"/api/v1/documents/{doc_ids[0]}/extraction").json()
    assert len(ext_hist["versions"]) == 3
    assert len(ext_hist["corrections"]) == 2

    # 404 checks on nonexistent resources
    assert client.get("/api/v1/documents/nonexistent-id").status_code == 404
    assert client.get("/api/v1/documents/nonexistent-id/extraction").status_code == 404
    assert client.get(f"/api/v1/documents/{doc_ids[0]}/pages/99/image").status_code == 404
    assert client.get("/api/v1/jobs/nonexistent-job").status_code == 404
    assert (
        client.patch("/api/v1/documents/nonexistent-id/extraction", headers=headers, json={"total": "1.00"}).status_code
        == 404
    )
    assert client.post("/api/v1/documents/nonexistent-id/approve", headers=headers).status_code == 404

    # Cannot approve a failed document + retry-failed endpoint works cleanly
    up_fail = client.post(
        "/api/v1/documents?force_rules_only=true",
        headers=headers,
        files=[("files", ("empty.pdf", b"", "application/pdf"))],
    )
    failed_doc_id = up_fail.json()["results"][0]["document_ids"][0]
    assert client.post(f"/api/v1/documents/{failed_doc_id}/approve", headers=headers).status_code == 400

    bulk_retry = client.post("/api/v1/jobs/retry-failed", headers=headers)
    assert bulk_retry.status_code == 200
    assert bulk_retry.json()["retried_count"] >= 1


def test_oversized_upload_rejected_cleanly(tmp_path: Path) -> None:
    """Files exceeding MAX_UPLOAD_MB fail cleanly with an explicit reason and zero crash."""
    db_file = tmp_path / "test_oversize.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    tiny_settings = Settings(
        _env_file=None,
        PROOFDESK_API_KEY="test-key",
        PROOFDESK_STORAGE_DIR=str(tmp_path / "storage"),
        DATABASE_URL=f"sqlite:///{db_file}",
        PROOFDESK_MAX_UPLOAD_MB=1,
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
    app.dependency_overrides[get_settings] = lambda: tiny_settings

    with TestClient(app) as client:
        big_payload = b"%PDF-1.7\n" + (b"0" * (1024 * 1024 + 512))
        resp = client.post(
            "/api/v1/documents?force_rules_only=true",
            headers={"X-API-Key": "test-key"},
            files=[("files", ("huge.pdf", big_payload, "application/pdf"))],
        )
        assert resp.status_code == 202
        r0 = resp.json()["results"][0]
        assert r0["status"] == "failed"
        assert "maximum upload limit" in (r0["failure_reason"] or "").lower()

    engine.dispose()


def test_xlsx_formula_never_executes_macros_and_reads_cached_only() -> None:
    """openpyxl data_only=True reads cached values only; uncached formula returns None safely (never eval'd)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "FormulaSheet"
    ws.append(["Invoice No", "Date", "Supplier", "Subtotal", "Tax", "Total", "Currency"])
    # Uncached formula cell written by openpyxl has value None under data_only=True (safe, never executed!)
    ws.append(["INV-FORM-1", "2026-11-10", "SafeCalc Corp", 100.0, 10.0, "=SUM(D2:E2)", "USD"])
    buf = io.BytesIO()
    wb.save(buf)

    parsed = parse_file_bytes(buf.getvalue(), filename="formula.xlsx")
    assert parsed.status == "ok"
    assert len(parsed.spreadsheet_invoices) == 1
    inv = parsed.spreadsheet_invoices[0]
    assert inv.fields["invoice_number"] == "INV-FORM-1"
    assert inv.fields["subtotal"] == 100.0
    # Uncached formula string is NOT executed and NOT returned as "=SUM(D2:E2)"
    assert inv.fields.get("total") is None


def test_partial_page_failure_isolation_keeps_healthy_pages() -> None:
    """If page 2 fails OCR/parsing, page 1 extraction still completes without losing valid data."""
    p1 = ParsedPage(
        page_number=1,
        width=600,
        height=800,
        text=(
            "INVOICE\n"
            "From: Resilient Corp\n"
            "Invoice Number: INV-PARTIAL-1\n"
            "Invoice Date: 2026-11-18\n"
            "Currency: USD\n"
            "Total Due: 325.00\n"
        ),
        words=[
            WordBox(text="INV-PARTIAL-1", page=1, bbox=[0.2, 0.1, 0.4, 0.12], confidence=0.98),
            WordBox(text="325.00", page=1, bbox=[0.7, 0.5, 0.85, 0.52], confidence=0.99),
        ],
        status="ok",
    )
    p2_failed = ParsedPage(
        page_number=2,
        width=0,
        height=0,
        text="",
        status="failed",
        error_message="Simulated page decode error",
    )
    res = extract_invoice_from_pages([p1, p2_failed], force_rules_only=True)
    assert res.invoice_number.value == "INV-PARTIAL-1"
    assert res.total.value == Decimal("325.00")
    assert res.total.source is not None
    assert res.total.source.page == 1
