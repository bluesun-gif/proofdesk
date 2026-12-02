"""Regression tests for the pre-extraction document-type gate, strict party extraction, and prose confidence cap."""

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
from app.db.models import Base
from app.db.session import get_db
from app.main import create_app
from app.pipeline.doc_classifier import classify_document_type
from app.pipeline.extractor import extract_invoice_from_pages
from app.pipeline.grounding import ground_extraction
from app.pipeline.parsers.router import parse_file_bytes
from app.pipeline.rules_extractor import _clean_party_name, extract_from_pages_rules
from app.pipeline.types import ExtractedField, InvoiceExtractionResult, ParsedPage, WordBox
from app.pipeline.validator import validate_extraction

API_KEY = "proofdesk-dev-key-change-me"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _make_pdf_bytes(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setFont("Helvetica", 11)
    y = 750
    for ln in lines:
        c.drawString(48, y, ln)
        y -= 18
        if y < 60:
            c.showPage()
            c.setFont("Helvetica", 11)
            y = 750
    c.showPage()
    c.save()
    return buf.getvalue()


def _make_isolated_app(tmp_path: Path, db_name: str):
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
        PROOFDESK_FORCE_ASYNC_DISPATCH=False,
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
    return app, test_engine


def test_employer_task_pdf_classified_as_not_an_invoice_with_all_fields_null(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Uploading non_invoice_task.pdf must flag NOT_AN_INVOICE, needs_review, and return every field null."""
    monkeypatch.setenv("PROOFDESK_FAST_EMBED_FALLBACK", "1")
    fixture_pdf = FIXTURES_DIR / "non_invoice_task.pdf"
    assert fixture_pdf.is_file(), f"Missing fixture: {fixture_pdf}"
    pdf_bytes = fixture_pdf.read_bytes()

    # 1. Direct pipeline check
    parsed = parse_file_bytes(pdf_bytes, fixture_pdf.name)
    assert parsed.status == "ok" and parsed.pages
    cls = classify_document_type(parsed.pages)
    assert cls.document_type == "other", f"Expected 'other', got {cls}"

    res = extract_invoice_from_pages(parsed.pages, force_rules_only=True)
    assert res.document_type == "other"
    assert res.overall_confidence == 0.0
    assert res.line_items == []
    for fname, fobj in res.scalar_fields().items():
        assert fobj.value is None, f"{fname} must be None for non-invoice, got {fobj.value!r}"
        assert fobj.confidence == 0.0
        assert fobj.source is None
        assert fobj.ungrounded_reason == "document is not an invoice"

    issues, needs_review = validate_extraction(res)
    assert needs_review is True
    assert any(i.rule_code == "NOT_AN_INVOICE" for i in issues)
    assert issues[0].message == "This document doesn't look like an invoice or receipt"

    # 2. Full API vertical slice check (upload -> list -> detail -> extraction)
    app, test_engine = _make_isolated_app(tmp_path, "non_invoice_task.db")
    try:
        with TestClient(app) as client:
            up = client.post(
                "/api/v1/documents?force_rules_only=true",
                headers={"X-API-Key": API_KEY},
                files=[("files", ("non_invoice_task.pdf", pdf_bytes, "application/pdf"))],
            )
            assert up.status_code == 202, up.text
            doc_id = up.json()["results"][0]["document_ids"][0]

            listing = client.get("/api/v1/documents").json()
            assert listing["total"] == 1
            row = listing["items"][0]
            assert row["status"] == "needs_review"
            assert row["not_an_invoice"] is True
            assert row["document_type"] == "other"
            assert row["supplier_name"] is None
            assert row["total"] is None

            detail = client.get(f"/api/v1/documents/{doc_id}").json()
            assert detail["status"] == "needs_review"
            assert detail["not_an_invoice"] is True
            assert detail["document_type"] == "other"
            ext = detail["extraction"]
            assert ext["overall_confidence"] == 0.0
            assert all(v is None for v in ext["values"].values())
            for fname, fmeta in ext["fields"].items():
                assert fmeta["value"] is None, f"{fname} should be null"
                assert fmeta["ungrounded_reason"] == "document is not an invoice"
            assert any(
                iss["rule_code"] == "NOT_AN_INVOICE"
                and iss["message"] == "This document doesn't look like an invoice or receipt"
                for iss in ext["validation_issues"]
            )
    finally:
        test_engine.dispose()


@pytest.mark.parametrize(
    ("fixture_name", "lines"),
    [
        (
            "business_letter.pdf",
            [
                "October 14, 2026",
                "Dear Ms. Evelyn Carter,",
                "Thank you for taking the time to discuss our Q4 supply partnership and quarterly roadmap.",
                "We will follow up next week with updated contract terms for your legal team to review.",
                "Please let us know if your team needs any additional onboarding documentation.",
                "Sincerely,",
                "Marcus Vance",
                "Director of Operations",
            ],
        ),
        (
            "candidate_cv.pdf",
            [
                "JORDAN PATEL",
                "Curriculum Vitae — Senior Backend Engineer",
                "Professional Summary",
                "Experienced Python and distributed systems engineer building reliable web APIs and search.",
                "Work Experience",
                "Senior Engineer, CloudWorks (2022 - 2026)",
                "Designed asynchronous pipelines processing financial invoices and receipts at scale.",
                "Education",
                "B.Sc. Computer Science, State University (2018)",
            ],
        ),
        (
            "blank_form.pdf",
            [
                "NEW VENDOR ONBOARDING & INVOICE INTAKE FORM",
                "Please fill out all sections below before submitting.",
                "Supplier Name: ____________________________",
                "Customer Name: ____________________________",
                "Invoice Number: ___________________________",
                "Invoice Date: _____________________________",
                "Subtotal: _______________   Tax: ___________",
                "Total: __________________   Currency: ______",
                "Applicant Signature: ______________________",
            ],
        ),
    ],
)
def test_non_invoice_fixtures_letter_cv_and_blank_form_all_return_not_an_invoice(
    fixture_name: str,
    lines: list[str],
) -> None:
    """Letters, CVs/resumes, and blank forms must classify as 'other' with NOT_AN_INVOICE and all fields null."""
    pdf_bytes = _make_pdf_bytes(lines)
    parsed = parse_file_bytes(pdf_bytes, fixture_name)
    assert parsed.status == "ok" and parsed.pages

    cls = classify_document_type(parsed.pages)
    assert cls.document_type == "other", f"{fixture_name} misclassified as {cls}"

    res = extract_invoice_from_pages(parsed.pages, force_rules_only=True)
    assert res.document_type == "other"
    assert res.line_items == []
    for fname, fobj in res.scalar_fields().items():
        assert fobj.value is None, f"{fixture_name} extracted {fname}={fobj.value!r}"
        assert fobj.ungrounded_reason == "document is not an invoice"

    issues, needs_review = validate_extraction(res)
    assert needs_review is True
    assert any(i.rule_code == "NOT_AN_INVOICE" for i in issues)


def test_party_extractor_rejects_prose_verbs_and_field_name_lists() -> None:
    """Party name cleaning & extraction must reject verbs, lowercase field lists, and prose sentences."""
    for bad in (
        "Extract",
        "name, subtotal, tax, total",
        "invoice number, invoice date, supplier name",
        "return",
        "employees manually extract invoice details from documents",
        "subtotal, tax, total",
    ):
        assert _clean_party_name(bad) is None, f"Should have rejected party candidate: {bad!r}"

    # Even inside an invoice with real totals, a prose note mentioning supplier/customer must not pollute parties
    text = (
        "INVOICE\n"
        "Invoice Number: INV-9042\n"
        "Invoice Date: 2026-11-10\n"
        "Extract invoice number, invoice date, supplier name, customer name, subtotal, tax, total,\n"
        "From: Northwind Supply Co.    Bill To: Beacon Retail Ltd.\n"
        "Subtotal: USD 200.00\n"
        "Tax: USD 20.00\n"
        "Total: USD 220.00\n"
    )
    page = ParsedPage(
        page_number=1,
        width=600.0,
        height=800.0,
        text=text,
        words=[WordBox(text=w, page=1, bbox=[0.1, 0.1, 0.3, 0.12], confidence=1.0) for w in text.split()],
        status="ok",
    )
    res = extract_from_pages_rules([page])
    assert res.supplier_name.value == "Northwind Supply Co."
    assert res.customer_name.value == "Beacon Retail Ltd."


def test_prose_only_grounded_value_confidence_is_capped_low() -> None:
    """A value that only matches inside narrative prose must never show 92%; confidence must be capped <= 0.45."""
    prose_line = (
        "Employees manually send reports to Meridian Partners while verifying financial calculations and totals."
    )
    page = ParsedPage(
        page_number=1,
        width=600.0,
        height=800.0,
        text=prose_line,
        words=[WordBox(text=w, page=1, bbox=[0.1, 0.3, 0.4, 0.32], confidence=1.0) for w in prose_line.split()],
        status="ok",
    )
    candidate = InvoiceExtractionResult(
        supplier_name=ExtractedField(value="Meridian Partners", confidence=0.92, method="rule"),
    )
    grounded = ground_extraction(candidate, [page])
    assert grounded.supplier_name.value == "Meridian Partners"
    assert grounded.supplier_name.confidence <= 0.45, (
        f"Prose-only grounded value must be capped <= 0.45, got {grounded.supplier_name.confidence}"
    )

    issues, needs_review = validate_extraction(grounded)
    assert needs_review is True
    assert any(i.rule_code == "LOW_CONFIDENCE_FIELD" and i.field_name == "supplier_name" for i in issues)


def test_real_invoices_and_receipts_never_misclassified_as_other() -> None:
    """Standard invoices, noisy thermal receipts, and missing-total invoices must classify as invoice/receipt."""
    receipt_text = (
        "PERNIAGAAN ZHENG HUI\n"
        "SIMPLIFIED TAX INVOICE\n"
        "Receipt #: CS00082258\n"
        "Date. 09/02/2018\n"
        "(Excluded GST) Sub Total (RM) 411.50\n"
        "Total GST (RM) : 24.69\n"
        "Total (RM) : 436.20\n"
        "CASH : 436.20\n"
    )
    missing_total_inv = (
        "INVOICE\n"
        "From: Atlas Industrial Corp.\n"
        "Bill To: Harbor Retail Ltd.\n"
        "Invoice Number: INV-2026-4401\n"
        "Invoice Date: 2026-08-12\n"
        "Subtotal: USD 500.00\n"
        "Tax: USD 50.00\n"
    )
    for label, txt in (("receipt", receipt_text), ("missing_total_inv", missing_total_inv)):
        pg = ParsedPage(page_number=1, width=600.0, height=800.0, text=txt, status="ok")
        cls = classify_document_type([pg])
        assert cls.document_type in {"invoice", "receipt"}, f"{label} wrongly classified as {cls}"
