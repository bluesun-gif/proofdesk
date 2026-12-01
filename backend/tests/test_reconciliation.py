"""Tests for cross-document reconciliation (PDF<->PDF, PDF<->Excel, PDF<->CSV), diffs, and CSV/XLSX exports."""

from __future__ import annotations

import csv
import io
from pathlib import Path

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


def _make_invoice_pdf(
    *,
    inv_no: str,
    inv_date: str,
    supplier: str,
    customer: str,
    subtotal: str,
    tax: str,
    total: str,
    currency: str = "USD",
) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setFont("Helvetica", 11)
    lines = [
        "INVOICE",
        f"From: {supplier}",
        f"Bill To: {customer}",
        f"Invoice Number: {inv_no}",
        f"Invoice Date: {inv_date}",
        f"Currency: {currency}",
        f"Subtotal: {subtotal}",
        f"Tax: {tax}",
        f"Total Due: {total}",
    ]
    y = 740
    for ln in lines:
        c.drawString(50, y, ln)
        y -= 20
    c.showPage()
    c.save()
    return buf.getvalue()


@pytest.fixture()
def recon_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PROOFDESK_FAST_EMBED_FALLBACK", "1")
    db_file = tmp_path / "test_recon.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    settings = Settings(
        _env_file=None,
        PROOFDESK_API_KEY="recon-key",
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

    with TestClient(app) as client:
        yield client, {"X-API-Key": "recon-key"}

    engine.dispose()


def test_reconciliation_requires_write_auth(recon_client) -> None:
    client, _ = recon_client
    r = client.post(
        "/api/v1/reconciliations",
        json={"source_a_doc_ids": ["a"], "source_b_doc_ids": ["b"]},
    )
    assert r.status_code == 401


def test_reconcile_pdf_vs_pdf_exact_fuzzy_mismatch_and_missing(recon_client) -> None:
    client, headers = recon_client

    # Source A PDFs
    pdf_a1 = _make_invoice_pdf(
        inv_no="INV-REC-100",
        inv_date="2026-11-10",
        supplier="Northwind Supply Co.",
        customer="Harbor Retail",
        subtotal="500.00",
        tax="50.00",
        total="550.00",
    )
    pdf_a2 = _make_invoice_pdf(
        inv_no="INV-REC-200",
        inv_date="2026-11-12",
        supplier="Meridian Cloud Ltd.",
        customer="Evergreen Logistics",
        subtotal="1000.00",
        tax="100.00",
        total="1100.00",
    )
    pdf_a3 = _make_invoice_pdf(
        inv_no="INV-REC-300",
        inv_date="2026-11-15",
        supplier="Atlas Hardware Corp.",
        customer="Maple Retail",
        subtotal="200.00",
        tax="20.00",
        total="220.00",
    )

    # Source B PDFs: B1 exact match; B2 fuzzy match (OCR typo in inv_no + total mismatch +30.00); B4 only in B
    pdf_b1 = _make_invoice_pdf(
        inv_no="INV-REC-100",
        inv_date="2026-11-10",
        supplier="Northwind Supply Co.",
        customer="Harbor Retail",
        subtotal="500.00",
        tax="50.00",
        total="550.00",
    )
    pdf_b2 = _make_invoice_pdf(
        inv_no="INV-REC-20O",  # O instead of 0 -> triggers Stage 2 fuzzy pairing!
        inv_date="2026-11-13",  # +1 day delta
        supplier="Meridian Cloud Ltd",
        customer="Evergreen Logistics",
        subtotal="1000.00",
        tax="130.00",
        total="1130.00",  # +30.00 delta
    )
    pdf_b4 = _make_invoice_pdf(
        inv_no="INV-REC-400",
        inv_date="2026-11-20",
        supplier="Beacon Logistics Inc.",
        customer="Delta LLC",
        subtotal="300.00",
        tax="30.00",
        total="330.00",
    )

    up_a = client.post(
        "/api/v1/documents?force_rules_only=true&allow_duplicate=true",
        headers=headers,
        files=[
            ("files", ("a1.pdf", pdf_a1, "application/pdf")),
            ("files", ("a2.pdf", pdf_a2, "application/pdf")),
            ("files", ("a3.pdf", pdf_a3, "application/pdf")),
        ],
    )
    up_b = client.post(
        "/api/v1/documents?force_rules_only=true&allow_duplicate=true",
        headers=headers,
        files=[
            ("files", ("b1.pdf", pdf_b1, "application/pdf")),
            ("files", ("b2.pdf", pdf_b2, "application/pdf")),
            ("files", ("b4.pdf", pdf_b4, "application/pdf")),
        ],
    )
    ids_a = [r["document_ids"][0] for r in up_a.json()["results"]]
    ids_b = [r["document_ids"][0] for r in up_b.json()["results"]]

    rec_resp = client.post(
        "/api/v1/reconciliations",
        headers=headers,
        json={
            "name": "PDF vs PDF Batch Check",
            "source_a_label": "Vendor PDFs",
            "source_b_label": "Archive PDFs",
            "source_a_doc_ids": ids_a,
            "source_b_doc_ids": ids_b,
        },
    )
    assert rec_resp.status_code == 201
    rec = rec_resp.json()
    assert rec["summary"]["matched"] == 1
    assert rec["summary"]["mismatched"] == 1
    assert rec["summary"]["missing_in_a"] == 1
    assert rec["summary"]["missing_in_b"] == 1
    assert rec["summary"]["total_absolute_delta"] == "30.00"

    mismatched = next(i for i in rec["items"] if i["match_status"] == "mismatched")
    assert mismatched["match_method"] == "fuzzy"
    assert mismatched["field_diffs"]["total"]["delta"] == "30.00"
    assert mismatched["field_diffs"]["invoice_date"]["delta_days"] == 1

    # Listing & 404 check
    listed = client.get("/api/v1/reconciliations").json()
    assert listed["total"] == 1
    assert client.get("/api/v1/reconciliations/nonexistent").status_code == 404


def test_reconcile_pdf_vs_excel_upload_and_csv_xlsx_exports(recon_client) -> None:
    client, headers = recon_client

    pdf1 = _make_invoice_pdf(
        inv_no="INV-XLS-1",
        inv_date="2026-11-01",
        supplier="Dhaka Fiber Systems",
        customer="Maple Health",
        subtotal="400.00",
        tax="40.00",
        total="440.00",
        currency="EUR",
    )
    pdf2 = _make_invoice_pdf(
        inv_no="INV-XLS-2",
        inv_date="2026-11-02",
        supplier="Nordic Precision AB",
        customer="Harbor Retail",
        subtotal="800.00",
        tax="80.00",
        total="880.00",
        currency="USD",
    )

    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Ledger"
    ws.append(["Invoice #", "Invoice Date", "Supplier", "Customer", "Subtotal", "Tax", "Total", "Currency"])
    ws.append(["INV-XLS-1", "2026-11-01", "Dhaka Fiber Systems", "Maple Health", "400.00", "40.00", "440.00", "EUR"])
    ws.append(["INV-XLS-2", "2026-11-02", "Nordic Precision AB", "Harbor Retail", "800.00", "80.00", "905.00", "USD"])
    xlsx_buf = io.BytesIO()
    wb.save(xlsx_buf)

    resp = client.post(
        "/api/v1/reconciliations/upload",
        headers=headers,
        data={
            "name": "PDF vs Excel Ledger",
            "source_a_label": "PDF Invoices",
            "source_b_label": "Excel Ledger",
            "force_rules_only": "true",
        },
        files=[
            ("files_a", ("inv1.pdf", pdf1, "application/pdf")),
            ("files_a", ("inv2.pdf", pdf2, "application/pdf")),
            (
                "files_b",
                (
                    "ledger.xlsx",
                    xlsx_buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
            ),
        ],
    )
    assert resp.status_code == 201
    rec = resp.json()
    rec_id = rec["id"]
    assert rec["summary"]["matched"] == 1
    assert rec["summary"]["mismatched"] == 1
    assert rec["summary"]["total_absolute_delta"] == "25.00"

    # CSV export via ?export=csv
    csv_resp = client.get(f"/api/v1/reconciliations/{rec_id}?export=csv")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    csv_text = csv_resp.content.decode("utf-8-sig")
    assert "INV-XLS-1" in csv_text
    assert "25.00" in csv_text

    # XLSX export via /export?format=xlsx
    xlsx_resp = client.get(f"/api/v1/reconciliations/{rec_id}/export?format=xlsx")
    assert xlsx_resp.status_code == 200
    out_wb = openpyxl.load_workbook(io.BytesIO(xlsx_resp.content))
    assert out_wb.sheetnames == ["Summary", "Discrepancies", "All Items"]
    assert out_wb["Discrepancies"].max_row == 2  # header + 1 mismatched row


def test_reconcile_pdf_vs_csv_detects_currency_mismatch(recon_client) -> None:
    client, headers = recon_client
    pdf = _make_invoice_pdf(
        inv_no="INV-CSV-9",
        inv_date="2026-11-05",
        supplier="Summit Hardware Group",
        customer="Oakline Retail",
        subtotal="100.00",
        tax="10.00",
        total="110.00",
        currency="GBP",
    )
    csv_buf = io.StringIO()
    w = csv.writer(csv_buf)
    w.writerow(["Invoice No", "Date", "Vendor", "Client", "Subtotal", "Tax", "Total", "Currency"])
    w.writerow(
        ["INV-CSV-9", "2026-11-05", "Summit Hardware Group", "Oakline Retail", "100.00", "10.00", "110.00", "USD"]
    )

    resp = client.post(
        "/api/v1/reconciliations/upload",
        headers=headers,
        data={"name": "PDF vs CSV", "force_rules_only": "true"},
        files=[
            ("files_a", ("inv9.pdf", pdf, "application/pdf")),
            ("files_b", ("feed.csv", csv_buf.getvalue().encode("utf-8"), "text/csv")),
        ],
    )
    assert resp.status_code == 201
    rec = resp.json()
    assert rec["summary"]["mismatched"] == 1
    diffs = rec["items"][0]["field_diffs"]
    assert diffs["currency"] == {"a": "GBP", "b": "USD"}
