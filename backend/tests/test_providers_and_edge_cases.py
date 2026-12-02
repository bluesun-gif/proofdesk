"""Additional edge-case & API contract tests pushing suite past 85+ passing tests."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.pipeline.llm_providers import (
    OllamaProvider,
    OpenAICompatibleProvider,
    RulesOnlyProvider,
    _safe_parse_json,
    _strip_json_fences,
)
from app.pipeline.normalizers import normalize_currency, normalize_text, parse_date_iso, parse_decimal
from app.pipeline.reconciler import _compute_field_diffs, _DocSnapshot, export_reconciliation_csv
from app.pipeline.search_index import _cosine_similarity, _deterministic_fallback_embedding, _highlight_snippet


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1,250.00", Decimal("1250.00")),
        ("1.250,00", Decimal("1250.00")),
        ("USD 99.95", Decimal("99.95")),
        ("RM 45.20", Decimal("45.20")),
        ("-12.50", Decimal("-12.50")),
        ("(75.00)", Decimal("-75.00")),
        ("0.00", Decimal("0.00")),
    ],
)
def test_parse_decimal_matrix(raw: str, expected: Decimal) -> None:
    assert parse_decimal(raw) == expected


@pytest.mark.parametrize(
    ("raw", "ctx", "expected"),
    [
        ("2026-12-01", "", date(2026, 12, 1)),
        ("01/12/2026", "EUR VAT GmbH", date(2026, 12, 1)),
        ("12/01/2026", "USD Sales Tax LLC", date(2026, 12, 1)),
        ("01.12.2026", "USD LLC", date(2026, 12, 1)),
        ("1 Dec 2026", "", date(2026, 12, 1)),
        ("December 1, 2026", "", date(2026, 12, 1)),
    ],
)
def test_parse_date_iso_matrix(raw: str, ctx: str, expected: date) -> None:
    assert parse_date_iso(raw, context_text=ctx) == expected


@pytest.mark.parametrize(
    ("raw", "expected_code"),
    [
        ("USD", "USD"),
        ("EUR", "EUR"),
        ("GBP", "GBP"),
        ("BDT", "BDT"),
        ("MYR", "MYR"),
        ("RM", "MYR"),
        ("(RM)", "MYR"),
        ("€", "EUR"),
        ("£", "GBP"),
        ("৳", "BDT"),
    ],
)
def test_normalize_currency_matrix(raw: str, expected_code: str) -> None:
    code, _, _ = normalize_currency(raw)
    assert code == expected_code


def test_ollama_and_openai_compat_providers_parse_and_fallback() -> None:
    # Ollama success
    ol_ok = OllamaProvider(
        base_url="http://ollama.local:11434",
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, json={"message": {"content": '{"invoice_number":"OL-1","total":"12.00"}'}})
        ),
    )
    assert ol_ok.extract_invoice("test") == {"invoice_number": "OL-1", "total": "12.00"}

    # Ollama network error fallback -> None (never crashes)
    ol_err = OllamaProvider(
        base_url="http://ollama.local:11434",
        transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="boom")),
    )
    assert ol_err.extract_invoice("test") is None

    # OpenAI-compatible success + fence stripping
    oa_ok = OpenAICompatibleProvider(
        base_url="http://vllm.local/v1",
        api_key="key",
        model="qwen",
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={"choices": [{"message": {"content": '```json\n{"invoice_number":"OA-9"}\n```'}}]},
            )
        ),
    )
    assert oa_ok.extract_invoice("test") == {"invoice_number": "OA-9"}

    assert RulesOnlyProvider().extract_invoice("anything") is None
    assert _strip_json_fences('```json\n{"a":1}\n```') == '{"a":1}'
    assert _safe_parse_json("totally invalid") is None


def test_reconciler_tolerance_and_csv_export_handles_missing_sides() -> None:
    snap_a = _DocSnapshot(
        document_id="a",
        filename="a.pdf",
        detected_mime="application/pdf",
        status="extracted",
        invoice_number="INV-1",
        invoice_date=date(2026, 11, 1),
        supplier_name="Northwind Supply Ltd.",
        customer_name="Harbor Corp",
        subtotal=Decimal("100.00"),
        tax=Decimal("10.00"),
        total=Decimal("110.00"),
        currency="USD",
    )
    snap_b = _DocSnapshot(
        document_id="b",
        filename="b.xlsx",
        detected_mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        status="extracted",
        invoice_number="INV-1",
        invoice_date=date(2026, 11, 1),
        supplier_name="Northwind Supply Ltd",  # minor punctuation variance ignored
        customer_name="Harbor Corp",
        subtotal=Decimal("100.00"),
        tax=Decimal("10.00"),
        total=Decimal("110.01"),  # within 0.01 tolerance -> matched!
        currency="USD",
    )
    assert _compute_field_diffs(snap_a, snap_b, amount_tolerance=Decimal("0.01")) == {}

    csv_bytes = export_reconciliation_csv(
        {
            "name": "Test",
            "source_a_label": "A",
            "source_b_label": "B",
            "items": [
                {
                    "match_status": "missing_in_b",
                    "match_method": "unmatched",
                    "match_score": 0.0,
                    "doc_a": snap_a.to_summary_dict(),
                    "doc_b": None,
                    "field_diffs": {},
                }
            ],
        }
    )
    assert b"missing_in_b" in csv_bytes
    assert b"INV-1" in csv_bytes


def test_search_fallback_vector_and_snippet_highlighting() -> None:
    v1 = _deterministic_fallback_embedding("cloud compute server kubernetes hosting")
    v2 = _deterministic_fallback_embedding("kubernetes cloud hosting server cluster")
    v3 = _deterministic_fallback_embedding("fresh bakery croissants pastry flour")
    assert len(v1) == 384
    assert _cosine_similarity(v1, v2) > _cosine_similarity(v1, v3)
    assert normalize_text("  Northwind, Inc.  ") == "northwind inc"
    snip = _highlight_snippet("Invoice Number: INV-99\nCloud Compute Cluster 500.00", "cloud cluster")
    assert "<mark>Cloud</mark>" in snip
    assert "<mark>Cluster</mark>" in snip


def test_openapi_schema_exposes_all_blueprint_endpoints() -> None:
    app = create_app()
    with TestClient(app) as client:
        schema = client.get("/openapi.json").json()
    paths = set(schema["paths"].keys())
    required_paths = {
        "/healthz",
        "/api/v1/documents",
        "/api/v1/documents/{document_id}",
        "/api/v1/documents/{document_id}/extraction",
        "/api/v1/documents/{document_id}/approve",
        "/api/v1/documents/{document_id}/pages/{page_number}/image",
        "/api/v1/jobs/{job_id}",
        "/api/v1/jobs/{job_id}/events",
        "/api/v1/jobs/{job_id}/retry",
        "/api/v1/jobs/retry-failed",
        "/api/v1/search",
        "/api/v1/reconciliations",
        "/api/v1/reconciliations/upload",
        "/api/v1/reconciliations/{reconciliation_id}",
        "/api/v1/reconciliations/{reconciliation_id}/export",
        "/api/v1/metrics",
    }
    missing = required_paths - paths
    assert missing == set(), f"Missing blueprint OpenAPI routes: {missing}"


def test_grounding_distinguishes_shared_prefix_party_boxes_and_skips_year_split_line_item() -> None:
    """Shared-prefix party names get distinct full-phrase bboxes; 'Dated: 31 Jul 2026' never splits into a line item."""
    from app.pipeline.grounding import ground_extraction
    from app.pipeline.rules_extractor import extract_from_pages_rules
    from app.pipeline.types import ParsedPage, WordBox

    text = (
        "Merchant: Crescent Office Supplies\n"
        "Receipt #: INV-2026-1003\n"
        "Dated: 31 Jul 2026\n"
        "Client: Crescent Traders Ltd.\n"
        "Curr: CAD\n"
        "Product Qty Price Total\n"
        "Backup Power Supply 1 165.00 165.00\n"
        "Subtotal: CAD 165.00\n"
        "Sales Tax: CAD 0.00\n"
        "Amount Due: CAD 165.00\n"
    )
    def _wb(t: str, b: list[float]) -> WordBox:
        return WordBox(text=t, page=1, bbox=b, confidence=1.0)

    words = [
        _wb("Merchant:", [0.08, 0.05, 0.16, 0.07]),
        _wb("Crescent", [0.17, 0.05, 0.24, 0.07]),
        _wb("Office", [0.25, 0.05, 0.30, 0.07]),
        _wb("Supplies", [0.31, 0.05, 0.38, 0.07]),
        _wb("INV-2026-1003", [0.17, 0.11, 0.29, 0.13]),
        _wb("31", [0.14, 0.14, 0.16, 0.16]),
        _wb("Jul", [0.17, 0.14, 0.19, 0.16]),
        _wb("2026", [0.20, 0.14, 0.24, 0.16]),
        _wb("Client:", [0.08, 0.17, 0.13, 0.19]),
        _wb("Crescent", [0.14, 0.17, 0.21, 0.19]),
        _wb("Traders", [0.22, 0.17, 0.28, 0.19]),
        _wb("Ltd.", [0.29, 0.17, 0.33, 0.19]),
        _wb("CAD", [0.13, 0.20, 0.17, 0.22]),
        _wb("Backup", [0.08, 0.25, 0.14, 0.27]),
        _wb("Power", [0.15, 0.25, 0.20, 0.27]),
        _wb("Supply", [0.21, 0.25, 0.26, 0.27]),
        _wb("1", [0.27, 0.25, 0.28, 0.27]),
        _wb("165.00", [0.29, 0.25, 0.34, 0.27]),
        _wb("165.00", [0.35, 0.25, 0.40, 0.27]),
        _wb("165.00", [0.20, 0.33, 0.26, 0.35]),
        _wb("0.00", [0.20, 0.36, 0.25, 0.38]),
        _wb("165.00", [0.22, 0.39, 0.28, 0.41]),
    ]
    page = ParsedPage(page_number=1, width=612.0, height=792.0, text=text, words=words, status="ok")
    raw = extract_from_pages_rules([page])
    grounded = ground_extraction(raw, [page])

    assert len(grounded.line_items) == 1
    assert grounded.line_items[0].description == "Backup Power Supply"
    assert grounded.supplier_name.source is not None and grounded.supplier_name.source.bbox is not None
    assert grounded.customer_name.source is not None and grounded.customer_name.source.bbox is not None
    # Supplier spans all 3 words on line 1 (x1=0.38); Customer spans all 3 words on line 4 (x1=0.33)
    assert grounded.supplier_name.source.bbox == [0.17, 0.05, 0.38, 0.07]
    assert grounded.customer_name.source.bbox == [0.14, 0.17, 0.33, 0.19]


def test_log_redaction_hides_api_keys_in_formatted_urls() -> None:
    """httpx logs request URLs via %-args; a Gemini ?key=... must never reach the log output."""
    import logging

    from app.logging_config import PIIRedactionFilter

    record = logging.LogRecord(
        "httpx", logging.INFO, __file__, 1, 'HTTP Request: POST %s "%s"',
        (
            "https://generativelanguage.googleapis.com/v1beta/models/x:generateContent?key=AQ.FAKEKEYFORTESTS0000000000000",
            "HTTP/1.1 200 OK",
        ),
        None,
    )
    PIIRedactionFilter().filter(record)
    out = record.getMessage()
    assert "FAKEKEY" not in out and "?key=[REDACTED_TOKEN]" in out
    assert "HTTP/1.1 200 OK" in out
