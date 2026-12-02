"""Regression tests for grounding gate, locale-aware dates, MYR/RM currency, and noise rejection.

Locks down every real-world bug surfaced during Gate 2 evaluation (including ICDAR 2019 SROIE
receipts such as sroie_002, sroie_003, and sroie_005).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from app.pipeline.extractor import extract_invoice_from_pages
from app.pipeline.grounding import ground_extraction
from app.pipeline.llm_providers import BaseLLMProvider
from app.pipeline.normalizers import (
    infer_dayfirst_from_context,
    normalize_currency,
    parse_date_iso,
    parse_decimal,
)
from app.pipeline.rules_extractor import extract_from_pages_rules
from app.pipeline.types import (
    ExtractedField,
    InvoiceExtractionResult,
    ParsedPage,
    WordBox,
)


def test_sroie_005_regression_digit_fragment_cannot_ground_total() -> None:
    """Decimal('6') must NEVER ground to '(65351-M)' or 'GST @6%'; true total 38.90 must."""
    page = ParsedPage(
        page_number=1,
        width=600,
        height=900,
        text=(
            "OJC MARKETING SDN BHD\n"
            "ROC NO: (65351-M)\n"
            "TAX INVOICE\n"
            "INV NO: PEGIV-1030765\n"
            "DATE: 15/01/2019\n"
            "TOTAL GST @6%: 0.00\n"
            "TOTAL: RM 38.90\n"
        ),
        words=[
            WordBox(text="OJC", page=1, bbox=[0.1, 0.05, 0.2, 0.08], confidence=0.95),
            WordBox(text="MARKETING", page=1, bbox=[0.21, 0.05, 0.45, 0.08], confidence=0.95),
            WordBox(text="SDN", page=1, bbox=[0.46, 0.05, 0.56, 0.08], confidence=0.95),
            WordBox(text="BHD", page=1, bbox=[0.57, 0.05, 0.68, 0.08], confidence=0.95),
            WordBox(text="(65351-M)", page=1, bbox=[0.3, 0.1, 0.5, 0.13], confidence=0.92),
            WordBox(text="PEGIV-1030765", page=1, bbox=[0.3, 0.2, 0.6, 0.23], confidence=0.96),
            WordBox(text="15/01/2019", page=1, bbox=[0.3, 0.25, 0.55, 0.28], confidence=0.96),
            WordBox(text="@6%:", page=1, bbox=[0.4, 0.5, 0.52, 0.53], confidence=0.94),
            WordBox(text="0.00", page=1, bbox=[0.7, 0.5, 0.85, 0.53], confidence=0.96),
            WordBox(text="RM", page=1, bbox=[0.6, 0.6, 0.68, 0.63], confidence=0.96),
            WordBox(text="38.90", page=1, bbox=[0.7, 0.6, 0.85, 0.63], confidence=0.98),
        ],
    )

    # 1. Grounding gate must strictly reject hallucinated Decimal("6")
    bogus_total = InvoiceExtractionResult(
        total=ExtractedField(value=Decimal("6"), confidence=0.90, method="llm"),
    )
    grounded_bogus = ground_extraction(bogus_total, [page])
    assert grounded_bogus.total.value is None
    assert grounded_bogus.total.ungrounded_reason is not None

    # 2. Rules + Grounding extracts the true RM 38.90 total, MYR currency, and real supplier
    extracted = extract_invoice_from_pages([page], force_rules_only=True)
    assert extracted.supplier_name.value == "OJC MARKETING SDN BHD"
    assert extracted.invoice_number.value == "PEGIV-1030765"
    assert extracted.invoice_date.value == date(2019, 1, 15)
    assert extracted.total.value == Decimal("38.90")
    assert extracted.total.source is not None
    assert extracted.total.source.bbox == [0.7, 0.6, 0.85, 0.63]
    assert extracted.currency.value == "MYR"


def test_non_monetary_id_lines_blocked_from_grounding_amounts() -> None:
    """ROC/REG/TEL/FAX/GST ID lines must never ground monetary amounts even with exact digits."""
    page = ParsedPage(
        page_number=1,
        width=600,
        height=800,
        text=("ACME TRADING SDN BHD\nREG NO: 123456\nTEL: 8800\nGST ID: 9900\nTOTAL: 55.00\n"),
        words=[
            WordBox(text="123456", page=1, bbox=[0.3, 0.1, 0.5, 0.13], confidence=0.99),
            WordBox(text="8800", page=1, bbox=[0.3, 0.15, 0.45, 0.18], confidence=0.99),
            WordBox(text="9900", page=1, bbox=[0.3, 0.2, 0.45, 0.23], confidence=0.99),
            WordBox(text="55.00", page=1, bbox=[0.7, 0.5, 0.85, 0.53], confidence=0.99),
        ],
    )
    candidate = InvoiceExtractionResult(
        subtotal=ExtractedField(value=Decimal("123456"), confidence=0.9, method="llm"),
        tax=ExtractedField(value=Decimal("8800"), confidence=0.9, method="llm"),
        total=ExtractedField(value=Decimal("55.00"), confidence=0.9, method="llm"),
    )
    grounded = ground_extraction(candidate, [page])
    assert grounded.subtotal.value is None
    assert grounded.subtotal.ungrounded_reason is not None
    assert grounded.tax.value is None
    assert grounded.tax.ungrounded_reason is not None
    assert grounded.total.value == Decimal("55.00")


def test_sroie_003_locale_aware_date_parsing_dmy_vs_mdy() -> None:
    """Ambiguous slash dates like 09/02/2018 respect document locale (MY/EU=DMY, US=MDY)."""
    malaysian_ctx = "PERNIAGAAN ABC SDN BHD\nGST ID: 001234\nTOTAL RM 25.00\nDATE: 09/02/2018"
    eu_ctx = "Nordic Parts GmbH\nVAT ID: DE123456\nTotal EUR 120.00\nDate: 05/10/2026"
    us_ctx = "Acme Cloud LLC\nSales Tax 8.5%\nTotal USD 120.00\nDate: 02/09/2018"

    assert infer_dayfirst_from_context(malaysian_ctx) is True
    assert infer_dayfirst_from_context(eu_ctx) is True
    assert infer_dayfirst_from_context(us_ctx) is False

    assert parse_date_iso("09/02/2018", context_text=malaysian_ctx) == date(2018, 2, 9)
    assert parse_date_iso("05/10/2026", context_text=eu_ctx) == date(2026, 10, 5)
    assert parse_date_iso("02/09/2018", context_text=us_ctx) == date(2018, 2, 9)
    # Dot-separated dates always follow DD.MM.YYYY
    assert parse_date_iso("09.02.2018", context_text=us_ctx) == date(2018, 2, 9)


def test_parse_decimal_rejects_percentages_reg_codes_and_multi_numbers() -> None:
    """Hardened parse_decimal rejects non-monetary codes and space-merged multi-numbers."""
    assert parse_decimal("6%") is None
    assert parse_decimal("GST @6%") is None
    assert parse_decimal("65351-M") is None
    assert parse_decimal("(65351-M)") is None
    assert parse_decimal("07-388") is None
    assert parse_decimal("1 350.00 350.00") is None

    # Legitimate monetary strings still parse cleanly
    assert parse_decimal("(450.00)") == Decimal("-450.00")
    assert parse_decimal("RM 38.90") == Decimal("38.90")
    assert parse_decimal("RM193.00") == Decimal("193.00")
    assert parse_decimal("€1.234,56") == Decimal("1234.56")
    assert parse_decimal("$1,234.56") == Decimal("1234.56")


def test_junk_supplier_strings_rejected_and_letterhead_prefers_company_suffix() -> None:
    """Numeric/junk strings ('102038', '538358-H', '*** COPY ***') are never supplier names."""
    page = ParsedPage(
        page_number=1,
        width=600,
        height=900,
        text=(
            "*** COPY ***\n"
            "102038\n"
            "538358-H\n"
            "RESTORAN WAN SHENG SDN BHD\n"
            "TAX INVOICE\n"
            "INVOICE NO: CS-00412\n"
            "DATE: 12/03/2019\n"
            "TOTAL RM 18.50\n"
        ),
    )
    res = extract_from_pages_rules([page])
    assert res.supplier_name.value == "RESTORAN WAN SHENG SDN BHD"
    assert res.total.value == Decimal("18.50")
    assert res.currency.value == "MYR"


def test_myr_ringgit_currency_normalization_variants() -> None:
    """RM / RM. / MYR normalize cleanly to MYR without false ambiguity."""
    assert normalize_currency("RM") == ("MYR", False, None)
    assert normalize_currency("RM 38.90") == ("MYR", False, None)
    assert normalize_currency("RM193.00") == ("MYR", False, None)
    assert normalize_currency("RM. 42.00") == ("MYR", False, None)
    assert normalize_currency("MYR") == ("MYR", False, None)
    # Must NOT misfire on ordinary words containing 'rm' like 'Information' or 'Platform'
    code, _, _ = normalize_currency("Information Platform Services")
    assert code is None


def test_multi_number_ocr_line_does_not_concatenate_digits() -> None:
    """Prevents sroie_002/003 bug where spaces inside regex merged adjacent numbers."""
    page = ParsedPage(
        page_number=1,
        width=600,
        height=900,
        text=(
            "INVOICE\n"
            "From: Beacon Systems Sdn Bhd\n"
            "Invoice No: INV-778\n"
            "Date: 10/05/2026\n"
            "Description Qty Unit Price Amount\n"
            "Enterprise Support SLA 1 350.00 350.00\n"
            "Subtotal: 350.00\n"
            "Total: RM 350.00\n"
        ),
        words=[
            WordBox(text="INV-778", page=1, bbox=[0.2, 0.1, 0.35, 0.12], confidence=0.98),
            WordBox(text="10/05/2026", page=1, bbox=[0.2, 0.15, 0.35, 0.17], confidence=0.98),
            WordBox(text="350.00", page=1, bbox=[0.75, 0.4, 0.88, 0.42], confidence=0.99),
        ],
    )
    res = extract_invoice_from_pages([page], force_rules_only=True)
    assert res.total.value == Decimal("350.00")
    assert res.subtotal.value == Decimal("350.00")
    assert len(res.line_items) == 1
    assert res.line_items[0].amount == Decimal("350.00")
    assert res.line_items[0].quantity == Decimal("1")
    assert res.line_items[0].unit_price == Decimal("350.00")


def test_llm_hallucination_falls_back_to_grounded_rules_value() -> None:
    """If LLM invents an ungrounded total, pipeline blocks it and recovers the grounded Layer 1 value."""

    class HallucinatingLLM(BaseLLMProvider):
        mode = "gemini"
        model_name = "gemini-test-hallucinator"

        def extract_invoice(self, document_text: str, page_image_png: bytes | None = None) -> dict[str, Any]:
            return {
                "invoice_number": "INV-REAL-88",
                "invoice_date": "2026-11-10",
                "supplier_name": "Summit Cloud Ltd.",
                "total": "999999.99",  # Hallucinated!
                "currency": "USD",
                "line_items": [],
            }

    page = ParsedPage(
        page_number=1,
        width=600,
        height=800,
        text=(
            "INVOICE\n"
            "From: Summit Cloud Ltd.\n"
            "Invoice Number: INV-REAL-88\n"
            "Invoice Date: 2026-11-10\n"
            "Total Due: USD 240.00\n"
        ),
        words=[
            WordBox(text="INV-REAL-88", page=1, bbox=[0.2, 0.1, 0.4, 0.12], confidence=0.99),
            WordBox(text="240.00", page=1, bbox=[0.7, 0.5, 0.85, 0.52], confidence=0.99),
        ],
    )
    res = extract_invoice_from_pages([page], llm_provider=HallucinatingLLM())
    # Hallucinated 999999.99 blocked; grounded rules total 240.00 recovered cleanly
    assert res.total.value == Decimal("240.00")
    assert res.total.source is not None
    assert res.invoice_number.value == "INV-REAL-88"


def test_receipt_date_glued_to_time_still_grounds() -> None:
    """Thermal OCR glues the time onto the date ('18/01/201817:09:21'); the real date must still ground."""
    from app.pipeline.grounding import _ground_date_value

    text = "ORD #90 -REG#19- 18/01/201817:09:21\nTakeOut Total (incl GST) 38.90"
    page = ParsedPage(page_number=1, width=600, height=900, text=text, ocr_used=True)
    src, _conf = _ground_date_value(date(2018, 1, 18), [page], text)
    assert src is not None
    assert "18/01/2018" in (src.snippet or "")
    # A date that is not on the receipt must still be rejected.
    missing, _ = _ground_date_value(date(2018, 1, 19), [page], text)
    assert missing is None
