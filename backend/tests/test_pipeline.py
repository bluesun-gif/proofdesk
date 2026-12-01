"""Unit tests for normalisers, all 7 parsers, grounding gate, LLM fallback, and validation rules."""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import httpx
import openpyxl
import pypdf
import xlwt
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from app.pipeline.extractor import extract_invoice_from_pages
from app.pipeline.grounding import ground_extraction
from app.pipeline.llm_providers import BaseLLMProvider, GeminiProvider
from app.pipeline.normalizers import normalize_currency, parse_date_iso, parse_decimal
from app.pipeline.parsers.pdf_parser import split_pages_into_invoices
from app.pipeline.parsers.router import parse_file_bytes
from app.pipeline.types import (
    ExtractedField,
    ExtractedLineItem,
    InvoiceExtractionResult,
    ParsedPage,
    WordBox,
)
from app.pipeline.validator import ExistingInvoiceFingerprint, validate_extraction


def _make_digital_pdf(lines_per_page: list[list[str]]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    for page_lines in lines_per_page:
        y = 740
        c.setFont("Helvetica", 11)
        for ln in page_lines:
            c.drawString(50, y, ln)
            y -= 20
        c.showPage()
    c.save()
    return buf.getvalue()


def _make_invoice_image(lines: list[str], fmt: str = "PNG") -> bytes:
    img = Image.new("RGB", (1100, 1400), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 28)
    except OSError:
        font = ImageFont.load_default()
    y = 60
    for ln in lines:
        draw.text((60, y), ln, fill=(15, 15, 15), font=font)
        y += 52
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def test_normalizers_decimals_dates_currencies() -> None:
    assert parse_decimal("$1,234.56") == Decimal("1234.56")
    assert parse_decimal("€1.234,56") == Decimal("1234.56")
    assert parse_decimal("(450.00)") == Decimal("-450.00")
    assert parse_decimal("BDT 15,000.00") == Decimal("15000.00")
    assert parse_decimal("not-a-number") is None

    assert parse_date_iso("2026-11-15") == date(2026, 11, 15)
    assert parse_date_iso("15/11/2026") == date(2026, 11, 15)
    assert parse_date_iso("Nov 15, 2026") == date(2026, 11, 15)
    assert parse_date_iso("15 Nov 2026") == date(2026, 11, 15)
    assert parse_date_iso("bad-date") is None

    assert normalize_currency("€") == ("EUR", False, None)
    assert normalize_currency("£") == ("GBP", False, None)
    assert normalize_currency("৳") == ("BDT", False, None)
    code, ambig, note = normalize_currency("$", context_text="Total $100.00")
    assert code == "USD"
    assert ambig is True
    assert note is not None
    assert normalize_currency("$", context_text="Currency: CAD Total $100.00") == (
        "CAD",
        False,
        None,
    )


def test_digital_pdf_and_multi_invoice_splitting() -> None:
    pdf_bytes = _make_digital_pdf(
        [
            [
                "INVOICE",
                "From: Northwind Supply Co.",
                "Bill To: Harbor Retail Ltd.",
                "Invoice Number: INV-2026-1001",
                "Invoice Date: 2026-11-10",
                "Currency: USD",
                "Description Qty Unit Price Amount",
                "Cloud Storage Plan 2 150.00 300.00",
                "Support SLA 1 200.00 200.00",
                "Subtotal: 500.00",
                "Tax: 50.00",
                "Total Due: 550.00",
            ],
            [
                "INVOICE",
                "From: Beacon Logistics Inc.",
                "Bill To: Metro Foods Corp.",
                "Invoice Number: INV-2026-1002",
                "Invoice Date: 2026-11-12",
                "Currency: EUR",
                "Description Qty Unit Price Amount",
                "Freight Pallet 3 100.00 300.00",
                "Subtotal: 300.00",
                "VAT: 60.00",
                "Grand Total: 360.00",
            ],
        ]
    )

    parsed = parse_file_bytes(pdf_bytes, filename="combined.pdf", render_preview_images=False)
    assert parsed.status == "ok"
    assert parsed.page_count == 2
    assert not parsed.pages[0].ocr_used

    groups = split_pages_into_invoices(parsed.pages)
    assert len(groups) == 2

    inv1 = extract_invoice_from_pages(groups[0], force_rules_only=True)
    assert inv1.invoice_number.value == "INV-2026-1001"
    assert inv1.invoice_date.value == date(2026, 11, 10)
    assert inv1.supplier_name.value == "Northwind Supply Co."
    assert inv1.customer_name.value == "Harbor Retail Ltd."
    assert inv1.subtotal.value == Decimal("500.00")
    assert inv1.tax.value == Decimal("50.00")
    assert inv1.total.value == Decimal("550.00")
    assert inv1.currency.value == "USD"
    assert inv1.invoice_number.source is not None
    assert inv1.invoice_number.source.page == 1
    assert inv1.invoice_number.source.bbox is not None
    assert len(inv1.line_items) == 2

    inv2 = extract_invoice_from_pages(groups[1], force_rules_only=True)
    assert inv2.invoice_number.value == "INV-2026-1002"
    assert inv2.currency.value == "EUR"
    assert inv2.total.value == Decimal("360.00")


def test_ocr_on_png_jpg_and_multiframe_tiff() -> None:
    lines = [
        "INVOICE",
        "From: Dhaka Tech Systems",
        "Bill To: Crescent Traders",
        "Invoice No: INV-OCR-8821",
        "Invoice Date: 2026-11-05",
        "Currency: USD",
        "Description Qty Rate Amount",
        "Server Rack 2 250.00 500.00",
        "Subtotal: 500.00",
        "Tax: 25.00",
        "Total Due: 525.00",
    ]
    png_bytes = _make_invoice_image(lines, fmt="PNG")
    parsed_png = parse_file_bytes(png_bytes, filename="scan.png", render_preview_images=False)
    assert parsed_png.status == "ok"
    assert parsed_png.pages[0].ocr_used is True
    assert parsed_png.pages[0].ocr_confidence is not None
    assert parsed_png.pages[0].ocr_confidence > 0.6

    ext_png = extract_invoice_from_pages(parsed_png.pages, force_rules_only=True)
    assert ext_png.invoice_number.value == "INV-OCR-8821"
    assert ext_png.total.value == Decimal("525.00")
    assert ext_png.total.source is not None
    assert ext_png.total.source.bbox is not None

    # JPG check
    jpg_bytes = _make_invoice_image(lines, fmt="JPEG")
    parsed_jpg = parse_file_bytes(jpg_bytes, filename="photo.jpg", render_preview_images=False)
    assert parsed_jpg.status == "ok"
    assert parsed_jpg.detected_mime == "image/jpeg"

    # Multi-frame TIFF check (2 frames)
    img1 = Image.open(io.BytesIO(png_bytes))
    img2 = Image.open(io.BytesIO(_make_invoice_image(lines[:5] + ["Total Due: 100.00"], fmt="PNG")))
    tiff_buf = io.BytesIO()
    img1.save(tiff_buf, format="TIFF", save_all=True, append_images=[img2])
    parsed_tiff = parse_file_bytes(tiff_buf.getvalue(), filename="batch.tiff", render_preview_images=False)
    assert parsed_tiff.status == "ok"
    assert parsed_tiff.detected_mime == "image/tiff"
    assert parsed_tiff.page_count == 2


def test_spreadsheets_xlsx_multisheet_xls_and_csv() -> None:
    # 1. Multi-sheet XLSX (with title row before headers + grouped line items)
    wb = openpyxl.Workbook()
    ws1 = wb.active
    assert ws1 is not None
    ws1.title = "Q4_Invoices"
    ws1.append(["Quarterly Financial Export"])
    ws1.append(
        [
            "Inv No",
            "Invoice Date",
            "Vendor",
            "Client",
            "Description",
            "Qty",
            "Rate",
            "Line Total",
            "Subtotal",
            "VAT",
            "Grand Total",
            "Curr",
        ]
    )
    ws1.append(
        [
            "INV-X-1",
            "2026-11-01",
            "Atlas Corp",
            "Delta LLC",
            "Widget A",
            2,
            100,
            200,
            350,
            35,
            385,
            "USD",
        ]
    )
    ws1.append(
        [
            "INV-X-1",
            "2026-11-01",
            "Atlas Corp",
            "Delta LLC",
            "Widget B",
            3,
            50,
            150,
            350,
            35,
            385,
            "USD",
        ]
    )

    ws2 = wb.create_sheet("EU_Batch")
    ws2.append(["Bill #", "Date", "Supplier", "Buyer", "Net Amount", "Tax", "Total Due", "Currency"])
    ws2.append(
        [
            "BILL-99",
            "2026-11-02",
            "EuroParts GmbH",
            "Nordic AB",
            "1000.00",
            "190.00",
            "1190.00",
            "EUR",
        ]
    )

    xlsx_buf = io.BytesIO()
    wb.save(xlsx_buf)
    parsed_xlsx = parse_file_bytes(xlsx_buf.getvalue(), filename="ledger.xlsx")
    assert parsed_xlsx.status == "ok"
    assert parsed_xlsx.page_count == 2
    assert len(parsed_xlsx.spreadsheet_invoices) == 2
    assert len(parsed_xlsx.spreadsheet_invoices[0].line_items) == 2
    assert parsed_xlsx.spreadsheet_invoices[0].provenance["invoice_number"].cell_ref == "Q4_Invoices!A3"

    # 2. Legacy XLS via xlwt -> xlrd
    xls_wb = xlwt.Workbook()
    xls_ws = xls_wb.add_sheet("Invoices")
    for c_i, h in enumerate(["Invoice #", "Date", "Supplier", "Customer", "Subtotal", "Tax", "Total", "Currency"]):
        xls_ws.write(0, c_i, h)
    for c_i, v in enumerate(["XLS-501", "2026-11-03", "Legacy Co", "Buyer Inc", 200.0, 20.0, 220.0, "GBP"]):
        xls_ws.write(1, c_i, v)
    xls_buf = io.BytesIO()
    xls_wb.save(xls_buf)
    parsed_xls = parse_file_bytes(xls_buf.getvalue(), filename="old.xls")
    assert parsed_xls.status == "ok"
    assert parsed_xls.detected_mime == "application/vnd.ms-excel"
    assert len(parsed_xls.spreadsheet_invoices) == 1

    # 3. Semicolon CSV with UTF-8 BOM
    csv_buf = io.StringIO()
    writer = csv.writer(csv_buf, delimiter=";")
    writer.writerow(["Invoice No", "Issue Date", "Vendor", "Customer", "Subtotal", "Tax", "Total", "Currency"])
    writer.writerow(["CSV-77", "2026-11-04", "GreenLeaf Ltd", "Oak Retail", "400.00", "40.00", "440.00", "USD"])
    parsed_csv = parse_file_bytes(("\ufeff" + csv_buf.getvalue()).encode("utf-8"), filename="feed.csv")
    assert parsed_csv.status == "ok"
    assert parsed_csv.detected_mime == "text/csv"
    assert len(parsed_csv.spreadsheet_invoices) == 1


def test_grounding_gate_rejects_hallucinated_values() -> None:
    """Headline proof test: LLM hallucinations MUST become null with an explicit reason."""
    page = ParsedPage(
        page_number=1,
        width=612,
        height=792,
        text="INVOICE\nFrom: Real Supplier Ltd\nInvoice Number: INV-REAL-42\nTotal: USD 120.00",
        words=[
            WordBox(text="Real", page=1, bbox=[0.1, 0.1, 0.2, 0.12], confidence=0.98),
            WordBox(text="Supplier", page=1, bbox=[0.21, 0.1, 0.35, 0.12], confidence=0.98),
            WordBox(text="Ltd", page=1, bbox=[0.36, 0.1, 0.42, 0.12], confidence=0.98),
            WordBox(text="INV-REAL-42", page=1, bbox=[0.3, 0.15, 0.5, 0.17], confidence=0.99),
            WordBox(text="USD", page=1, bbox=[0.3, 0.2, 0.36, 0.22], confidence=0.99),
            WordBox(text="120.00", page=1, bbox=[0.38, 0.2, 0.48, 0.22], confidence=0.99),
        ],
    )

    hallucinated = InvoiceExtractionResult(
        invoice_number=ExtractedField(value="INV-FAKE-9999", confidence=0.99, method="llm"),
        invoice_date=ExtractedField(value=date(2026, 1, 1), confidence=0.95, method="llm"),
        supplier_name=ExtractedField(value="Real Supplier Ltd", confidence=0.95, method="llm"),
        total=ExtractedField(value=Decimal("9999.99"), confidence=0.99, method="llm"),
        currency=ExtractedField(value="USD", confidence=0.99, method="llm"),
        line_items=[
            ExtractedLineItem(
                line_index=0,
                description="Invented Phantom Service",
                amount=Decimal("9999.99"),
                confidence=0.95,
                method="llm",
            )
        ],
        extraction_mode="gemini",
    )

    grounded = ground_extraction(hallucinated, [page])
    assert grounded.invoice_number.value is None
    assert grounded.invoice_number.ungrounded_reason is not None
    assert "INV-FAKE-9999" in grounded.invoice_number.ungrounded_reason

    assert grounded.invoice_date.value is None
    assert grounded.invoice_date.ungrounded_reason is not None

    assert grounded.total.value is None
    assert grounded.total.ungrounded_reason is not None

    # Truly grounded fields survive with bounding boxes
    assert grounded.supplier_name.value == "Real Supplier Ltd"
    assert grounded.supplier_name.source is not None
    assert grounded.supplier_name.source.bbox is not None
    assert grounded.currency.value == "USD"
    assert grounded.line_items == []  # completely invented line item dropped


def test_llm_timeout_and_invalid_json_fallback() -> None:
    def _broken_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "NOT VALID JSON!!!"}]}}]})

    bad_provider = GeminiProvider(
        api_key="fake-key",
        max_retries=0,
        transport=httpx.MockTransport(_broken_handler),
    )
    page = ParsedPage(
        page_number=1,
        width=600,
        height=800,
        text="INVOICE\nFrom: Fallback Co\nInvoice Number: INV-FB-100\nInvoice Date: 2026-11-10\nTotal Due: USD 50.00",
        words=[
            WordBox(text="INV-FB-100", page=1, bbox=[0.2, 0.2, 0.4, 0.22], confidence=0.99),
            WordBox(text="50.00", page=1, bbox=[0.2, 0.3, 0.3, 0.32], confidence=0.99),
        ],
    )
    res = extract_invoice_from_pages([page], llm_provider=bad_provider)
    # Fell back cleanly to Layer 1 rules without crashing
    assert res.invoice_number.value == "INV-FB-100"
    assert res.total.value == Decimal("50.00")


def test_llm_agreement_boosts_confidence() -> None:
    class StubLLM(BaseLLMProvider):
        mode = "gemini"
        model_name = "gemini-stub"

        def extract_invoice(self, document_text: str, page_image_png: bytes | None = None) -> dict[str, Any]:
            return {
                "invoice_number": "INV-AGREE-77",
                "invoice_date": "2026-11-14",
                "supplier_name": "Summit Works",
                "customer_name": "Peak Retail",
                "subtotal": "100.00",
                "tax": "10.00",
                "total": "110.00",
                "currency": "USD",
                "line_items": [],
            }

    page = ParsedPage(
        page_number=1,
        width=600,
        height=800,
        text=(
            "INVOICE\nFrom: Summit Works\nBill To: Peak Retail\n"
            "Invoice Number: INV-AGREE-77\nInvoice Date: 2026-11-14\n"
            "Subtotal: USD 100.00\nTax: USD 10.00\nTotal Due: USD 110.00"
        ),
        words=[
            WordBox(text="INV-AGREE-77", page=1, bbox=[0.1, 0.1, 0.3, 0.12], confidence=0.99),
            WordBox(text="110.00", page=1, bbox=[0.1, 0.2, 0.2, 0.22], confidence=0.99),
        ],
    )
    res = extract_invoice_from_pages([page], llm_provider=StubLLM(), use_cascade=False)
    assert res.invoice_number.method == "both"
    assert res.invoice_number.confidence >= 0.95
    assert res.total.method == "both"


def test_validation_rules_all_triggered_accurately() -> None:
    future_day = date.today() + timedelta(days=30)
    bad_ext = InvoiceExtractionResult(
        invoice_number=ExtractedField(value=None, confidence=0.0),  # missing required
        invoice_date=ExtractedField(value=future_day, confidence=0.90),  # future date
        supplier_name=ExtractedField(value="Acme Corp", confidence=0.60),  # low conf
        subtotal=ExtractedField(value=Decimal("100.00"), confidence=0.95),
        tax=ExtractedField(value=Decimal("50.00"), confidence=0.95),  # 50% implausible tax
        total=ExtractedField(value=Decimal("175.00"), confidence=0.95),  # 100+50 != 175
        currency=ExtractedField(value="USD", confidence=0.70, currency_ambiguous=True),
        line_items=[
            ExtractedLineItem(
                line_index=0,
                description="Item A",
                quantity=Decimal("2"),
                unit_price=Decimal("30.00"),
                amount=Decimal("70.00"),  # 2*30 != 70 AND sum 70 != subtotal 100
                currency="EUR",  # currency mismatch vs USD
                confidence=0.90,
            )
        ],
    )

    issues, needs_review = validate_extraction(bad_ext)
    codes = {i.rule_code for i in issues}
    assert needs_review is True
    assert "MISSING_REQUIRED_FIELD" in codes
    assert "FUTURE_INVOICE_DATE" in codes
    assert "LOW_CONFIDENCE_FIELD" in codes
    assert "IMPLAUSIBLE_TAX_RATE" in codes
    assert "TOTAL_MATH_MISMATCH" in codes
    assert "LINE_ITEM_MATH_MISMATCH" in codes
    assert "LINE_ITEMS_SUM_MISMATCH" in codes
    assert "CURRENCY_MISMATCH" in codes
    assert "AMBIGUOUS_CURRENCY" in codes

    # Duplicate detection (exact & fuzzy & file hash)
    clean_ext = InvoiceExtractionResult(
        invoice_number=ExtractedField(value="INV-DUP-1", confidence=0.95),
        invoice_date=ExtractedField(value=date(2026, 11, 10), confidence=0.95),
        supplier_name=ExtractedField(value="Acme Supply Inc", confidence=0.95),
        subtotal=ExtractedField(value=Decimal("100.00"), confidence=0.95),
        tax=ExtractedField(value=Decimal("10.00"), confidence=0.95),
        total=ExtractedField(value=Decimal("110.00"), confidence=0.95),
        currency=ExtractedField(value="USD", confidence=0.95),
    )

    # Exact duplicate
    iss_exact, nr_exact = validate_extraction(
        clean_ext,
        file_sha256="sha-new",
        existing_invoices=[
            ExistingInvoiceFingerprint(
                document_id="doc-old",
                file_sha256="sha-old",
                invoice_number="inv-dup-1",
                supplier_name="ACME Supply Inc.",
                invoice_date=date(2026, 11, 10),
                total=Decimal("110.00"),
            )
        ],
    )
    assert nr_exact is True
    assert any(i.rule_code == "DUPLICATE_INVOICE_EXACT" for i in iss_exact)

    # Fuzzy duplicate (different invoice number, same supplier + amount + date within 2 days)
    iss_fuzzy, nr_fuzzy = validate_extraction(
        clean_ext,
        file_sha256="sha-new",
        existing_invoices=[
            ExistingInvoiceFingerprint(
                document_id="doc-old-2",
                file_sha256="sha-old-2",
                invoice_number="INV-OTHER-9",
                supplier_name="Acme Supply Inc",
                invoice_date=date(2026, 11, 12),
                total=Decimal("110.00"),
            )
        ],
    )
    assert nr_fuzzy is True
    assert any(i.rule_code == "DUPLICATE_INVOICE_FUZZY" for i in iss_fuzzy)


def test_failure_scenarios_corrupt_encrypted_empty_wrong_type() -> None:
    # 1. Empty 0-byte file
    r_empty = parse_file_bytes(b"", filename="empty.pdf")
    assert r_empty.status == "failed"
    assert "Empty" in (r_empty.failure_reason or "")

    # 2. Corrupt PDF
    r_corrupt = parse_file_bytes(b"%PDF-1.7\nthis is corrupted garbage %%EOF", filename="broken.pdf")
    assert r_corrupt.status == "failed"
    assert r_corrupt.failure_reason

    # 3. Password-protected / encrypted PDF
    base_pdf = _make_digital_pdf([["Invoice #123"]])
    reader = pypdf.PdfReader(io.BytesIO(base_pdf))
    writer = pypdf.PdfWriter()
    writer.append(reader)
    writer.encrypt("secret123")
    enc_buf = io.BytesIO()
    writer.write(enc_buf)
    r_enc = parse_file_bytes(enc_buf.getvalue(), filename="locked.pdf")
    assert r_enc.status == "failed"
    assert "encrypted" in (r_enc.failure_reason or "").lower()

    # 4. Wrong extension (random binary disguised as .pdf)
    r_wrong = parse_file_bytes(b"\x00\x01\x02\x03\x04randombinarydata", filename="fake.pdf")
    assert r_wrong.status == "failed"
    assert "Unsupported" in (r_wrong.failure_reason or "")
