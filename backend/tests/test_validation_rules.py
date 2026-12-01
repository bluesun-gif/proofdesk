"""Dedicated per-rule unit tests for every deterministic financial & duplicate validation rule."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.pipeline.types import ExtractedField, ExtractedLineItem, InvoiceExtractionResult
from app.pipeline.validator import ExistingInvoiceFingerprint, validate_extraction


def _clean_extraction(**overrides) -> InvoiceExtractionResult:
    defaults = {
        "invoice_number": ExtractedField(value="INV-CLEAN-100", confidence=0.96),
        "invoice_date": ExtractedField(value=date(2026, 11, 15), confidence=0.96),
        "supplier_name": ExtractedField(value="Northwind Supply Ltd.", confidence=0.96),
        "customer_name": ExtractedField(value="Harbor Retail Corp.", confidence=0.92),
        "subtotal": ExtractedField(value=Decimal("200.00"), confidence=0.96),
        "tax": ExtractedField(value=Decimal("20.00"), confidence=0.96),
        "total": ExtractedField(value=Decimal("220.00"), confidence=0.96),
        "currency": ExtractedField(value="USD", confidence=0.96),
        "line_items": [
            ExtractedLineItem(
                line_index=0,
                description="Cloud Compute",
                quantity=Decimal("2"),
                unit_price=Decimal("100.00"),
                amount=Decimal("200.00"),
                currency="USD",
                confidence=0.95,
            )
        ],
    }
    defaults.update(overrides)
    return InvoiceExtractionResult(**defaults)


def test_clean_invoice_passes_with_zero_issues() -> None:
    issues, needs_review = validate_extraction(_clean_extraction(), today=date(2026, 12, 1))
    assert issues == []
    assert needs_review is False


@pytest.mark.parametrize("field_name", ["invoice_number", "invoice_date", "supplier_name", "total"])
def test_rule_missing_required_field(field_name: str) -> None:
    ext = _clean_extraction(**{field_name: ExtractedField(value=None, confidence=0.0)})
    issues, needs_review = validate_extraction(ext, today=date(2026, 12, 1))
    assert needs_review is True
    assert any(i.rule_code == "MISSING_REQUIRED_FIELD" and i.field_name == field_name for i in issues)


def test_rule_ungrounded_required_is_error_and_optional_is_warning() -> None:
    ext_req = _clean_extraction(
        total=ExtractedField(value=None, confidence=0.0, ungrounded_reason="Total '999' not in document")
    )
    issues_req, nr_req = validate_extraction(ext_req, today=date(2026, 12, 1))
    assert nr_req is True
    ungrounded_req = [i for i in issues_req if i.rule_code == "UNGROUNDED_FIELD"]
    assert len(ungrounded_req) == 1
    assert ungrounded_req[0].severity == "error"

    ext_opt = _clean_extraction(
        customer_name=ExtractedField(value=None, confidence=0.0, ungrounded_reason="Customer 'Ghost' not found")
    )
    issues_opt, nr_opt = validate_extraction(ext_opt, today=date(2026, 12, 1))
    assert nr_opt is False
    ungrounded_opt = [i for i in issues_opt if i.rule_code == "UNGROUNDED_FIELD"]
    assert len(ungrounded_opt) == 1
    assert ungrounded_opt[0].severity == "warning"


def test_rule_invalid_numeric_value() -> None:
    ext = _clean_extraction(subtotal=ExtractedField(value="not-a-decimal", confidence=0.90))
    issues, needs_review = validate_extraction(ext, today=date(2026, 12, 1))
    assert needs_review is True
    assert any(i.rule_code == "INVALID_NUMERIC_VALUE" and i.field_name == "subtotal" for i in issues)


@pytest.mark.parametrize("bad_total", [Decimal("0.00"), Decimal("-50.00")])
def test_rule_non_positive_total(bad_total: Decimal) -> None:
    ext = _clean_extraction(total=ExtractedField(value=bad_total, confidence=0.95))
    issues, needs_review = validate_extraction(ext, today=date(2026, 12, 1))
    assert needs_review is True
    assert any(i.rule_code == "NON_POSITIVE_TOTAL" and i.field_name == "total" for i in issues)


def test_rule_negative_amount_on_tax_and_line_item() -> None:
    ext = _clean_extraction(
        tax=ExtractedField(value=Decimal("-5.00"), confidence=0.95),
        line_items=[
            ExtractedLineItem(
                line_index=0,
                description="Credit Adjustment",
                quantity=Decimal("1"),
                unit_price=Decimal("-10.00"),
                amount=Decimal("-10.00"),
                currency="USD",
                confidence=0.95,
            )
        ],
    )
    issues, needs_review = validate_extraction(ext, today=date(2026, 12, 1))
    assert needs_review is True
    neg_fields = {i.field_name for i in issues if i.rule_code == "NEGATIVE_AMOUNT"}
    assert "tax" in neg_fields
    assert "line_items[0].amount" in neg_fields


def test_rule_line_item_math_tolerance_boundary() -> None:
    # 0.01 rounding difference passes
    ext_pass = _clean_extraction(
        subtotal=ExtractedField(value=Decimal("10.00"), confidence=0.95),
        tax=ExtractedField(value=Decimal("0.00"), confidence=0.95),
        total=ExtractedField(value=Decimal("10.00"), confidence=0.95),
        line_items=[
            ExtractedLineItem(
                line_index=0,
                description="Widget",
                quantity=Decimal("3"),
                unit_price=Decimal("3.33"),
                amount=Decimal("10.00"),  # 9.99 vs 10.00 -> delta 0.01 OK
                currency="USD",
                confidence=0.95,
            )
        ],
    )
    issues_pass, nr_pass = validate_extraction(ext_pass, today=date(2026, 12, 1))
    assert nr_pass is False
    assert not any(i.rule_code == "LINE_ITEM_MATH_MISMATCH" for i in issues_pass)

    # 0.02 difference fails
    ext_fail = _clean_extraction(
        subtotal=ExtractedField(value=Decimal("10.01"), confidence=0.95),
        tax=ExtractedField(value=Decimal("0.00"), confidence=0.95),
        total=ExtractedField(value=Decimal("10.01"), confidence=0.95),
        line_items=[
            ExtractedLineItem(
                line_index=0,
                description="Widget",
                quantity=Decimal("3"),
                unit_price=Decimal("3.33"),
                amount=Decimal("10.01"),  # 9.99 vs 10.01 -> delta 0.02 FAIL
                currency="USD",
                confidence=0.95,
            )
        ],
    )
    issues_fail, nr_fail = validate_extraction(ext_fail, today=date(2026, 12, 1))
    assert nr_fail is True
    assert any(i.rule_code == "LINE_ITEM_MATH_MISMATCH" for i in issues_fail)


def test_rule_line_items_sum_mismatch_against_subtotal_and_total_fallback() -> None:
    # Against subtotal when subtotal+tax != total -> hard error
    ext_sub = _clean_extraction(subtotal=ExtractedField(value=Decimal("250.00"), confidence=0.95))
    issues_sub, nr_sub = validate_extraction(ext_sub, today=date(2026, 12, 1))
    assert nr_sub is True
    assert any(
        i.rule_code == "LINE_ITEMS_SUM_MISMATCH" and i.field_name == "subtotal" and i.severity == "error"
        for i in issues_sub
    )

    # Incomplete line items (lines_sum < subtotal) while subtotal+tax == total reconciles -> warning (not hard error)
    ext_incomplete = _clean_extraction(
        subtotal=ExtractedField(value=Decimal("300.00"), confidence=0.95),
        tax=ExtractedField(value=Decimal("30.00"), confidence=0.95),
        total=ExtractedField(value=Decimal("330.00"), confidence=0.95),
    )
    issues_inc, nr_inc = validate_extraction(ext_incomplete, today=date(2026, 12, 1))
    assert nr_inc is False
    assert any(i.rule_code == "LINE_ITEMS_SUM_MISMATCH" and i.severity == "warning" for i in issues_inc)

    # Fallback against total when subtotal & tax missing: lines_sum < total -> warning; lines_sum > total -> error
    ext_tot_low = _clean_extraction(
        subtotal=ExtractedField(value=None, confidence=0.0),
        tax=ExtractedField(value=None, confidence=0.0),
        total=ExtractedField(value=Decimal("250.00"), confidence=0.95),
    )
    issues_tot_low, nr_tot_low = validate_extraction(ext_tot_low, today=date(2026, 12, 1))
    assert nr_tot_low is False
    assert any(
        i.rule_code == "LINE_ITEMS_SUM_MISMATCH" and i.field_name == "total" and i.severity == "warning"
        for i in issues_tot_low
    )

    ext_tot_over = _clean_extraction(
        subtotal=ExtractedField(value=None, confidence=0.0),
        tax=ExtractedField(value=None, confidence=0.0),
        total=ExtractedField(value=Decimal("150.00"), confidence=0.95),
    )
    issues_tot_over, nr_tot_over = validate_extraction(ext_tot_over, today=date(2026, 12, 1))
    assert nr_tot_over is True
    assert any(
        i.rule_code == "LINE_ITEMS_SUM_MISMATCH" and i.field_name == "total" and i.severity == "error"
        for i in issues_tot_over
    )


def test_rule_total_math_mismatch_tolerance_boundary() -> None:
    # Delta 0.01 passes
    ext_ok = _clean_extraction(total=ExtractedField(value=Decimal("220.01"), confidence=0.95))
    issues_ok, nr_ok = validate_extraction(ext_ok, today=date(2026, 12, 1))
    assert nr_ok is False
    assert not any(i.rule_code == "TOTAL_MATH_MISMATCH" for i in issues_ok)

    # Delta 0.02 fails
    ext_bad = _clean_extraction(total=ExtractedField(value=Decimal("220.02"), confidence=0.95))
    issues_bad, nr_bad = validate_extraction(ext_bad, today=date(2026, 12, 1))
    assert nr_bad is True
    assert any(i.rule_code == "TOTAL_MATH_MISMATCH" for i in issues_bad)


def test_rule_implausible_tax_rate_boundary() -> None:
    # Exactly 35% passes
    ext_ok = _clean_extraction(
        subtotal=ExtractedField(value=Decimal("100.00"), confidence=0.95),
        tax=ExtractedField(value=Decimal("35.00"), confidence=0.95),
        total=ExtractedField(value=Decimal("135.00"), confidence=0.95),
        line_items=[],
    )
    issues_ok, _ = validate_extraction(ext_ok, today=date(2026, 12, 1))
    assert not any(i.rule_code == "IMPLAUSIBLE_TAX_RATE" for i in issues_ok)

    # 35.5% fails
    ext_bad = _clean_extraction(
        subtotal=ExtractedField(value=Decimal("100.00"), confidence=0.95),
        tax=ExtractedField(value=Decimal("35.50"), confidence=0.95),
        total=ExtractedField(value=Decimal("135.50"), confidence=0.95),
        line_items=[],
    )
    issues_bad, nr_bad = validate_extraction(ext_bad, today=date(2026, 12, 1))
    assert nr_bad is True
    assert any(i.rule_code == "IMPLAUSIBLE_TAX_RATE" for i in issues_bad)


def test_rule_future_invoice_date_timezone_grace() -> None:
    ref = date(2026, 12, 1)
    # Tomorrow (+1 day) passes timezone grace
    ext_grace = _clean_extraction(invoice_date=ExtractedField(value=ref + timedelta(days=1), confidence=0.95))
    issues_grace, _ = validate_extraction(ext_grace, today=ref)
    assert not any(i.rule_code == "FUTURE_INVOICE_DATE" for i in issues_grace)

    # +2 days warns
    ext_future = _clean_extraction(invoice_date=ExtractedField(value=ref + timedelta(days=2), confidence=0.95))
    issues_future, nr_future = validate_extraction(ext_future, today=ref)
    assert nr_future is False  # warning, not hard error
    assert any(i.rule_code == "FUTURE_INVOICE_DATE" and i.severity == "warning" for i in issues_future)


def test_rule_currency_mismatch_and_ambiguous_currency() -> None:
    ext = _clean_extraction(
        currency=ExtractedField(value="USD", confidence=0.80, currency_ambiguous=True),
        line_items=[
            ExtractedLineItem(
                line_index=0,
                description="Item",
                quantity=Decimal("2"),
                unit_price=Decimal("100.00"),
                amount=Decimal("200.00"),
                currency="GBP",
                confidence=0.95,
            )
        ],
    )
    issues, needs_review = validate_extraction(ext, today=date(2026, 12, 1))
    assert needs_review is True
    codes = {i.rule_code for i in issues}
    assert "CURRENCY_MISMATCH" in codes
    assert "AMBIGUOUS_CURRENCY" in codes


def test_rule_duplicate_file_hash_ignores_self_document() -> None:
    ext = _clean_extraction()
    fp_same = ExistingInvoiceFingerprint(
        document_id="doc-1",
        file_sha256="deadbeef1234",
        invoice_number="INV-CLEAN-100",
        supplier_name="Northwind Supply Ltd.",
        invoice_date=date(2026, 11, 15),
        total=Decimal("220.00"),
    )
    # Same document_id ignored
    issues_self, nr_self = validate_extraction(
        ext,
        file_sha256="deadbeef1234",
        current_document_id="doc-1",
        existing_invoices=[fp_same],
        today=date(2026, 12, 1),
    )
    assert nr_self is False
    assert issues_self == []

    # Different document_id triggers DUPLICATE_FILE_HASH
    issues_dup, nr_dup = validate_extraction(
        ext,
        file_sha256="deadbeef1234",
        current_document_id="doc-2",
        existing_invoices=[fp_same],
        today=date(2026, 12, 1),
    )
    assert nr_dup is True
    assert any(i.rule_code == "DUPLICATE_FILE_HASH" for i in issues_dup)


def test_rule_duplicate_fuzzy_date_window_boundary() -> None:
    ext = _clean_extraction()
    fp_3days = ExistingInvoiceFingerprint(
        document_id="doc-old",
        file_sha256="other-sha",
        invoice_number="INV-DIFFERENT-999",
        supplier_name="Northwind Supply Ltd",
        invoice_date=date(2026, 11, 18),  # +3 days -> triggers fuzzy duplicate
        total=Decimal("220.00"),
    )
    issues_hit, nr_hit = validate_extraction(
        ext,
        file_sha256="new-sha",
        existing_invoices=[fp_3days],
        today=date(2026, 12, 1),
    )
    assert nr_hit is True
    assert any(i.rule_code == "DUPLICATE_INVOICE_FUZZY" for i in issues_hit)

    fp_4days = ExistingInvoiceFingerprint(
        document_id="doc-older",
        file_sha256="other-sha-2",
        invoice_number="INV-DIFFERENT-888",
        supplier_name="Northwind Supply Ltd",
        invoice_date=date(2026, 11, 19),  # +4 days -> outside 3-day window
        total=Decimal("220.00"),
    )
    issues_miss, nr_miss = validate_extraction(
        ext,
        file_sha256="new-sha",
        existing_invoices=[fp_4days],
        today=date(2026, 12, 1),
    )
    assert nr_miss is False
    assert not any(i.rule_code == "DUPLICATE_INVOICE_FUZZY" for i in issues_miss)


def test_rule_low_confidence_field_threshold() -> None:
    ext = _clean_extraction(
        supplier_name=ExtractedField(value="Northwind Supply Ltd.", confidence=0.74),
        total=ExtractedField(value=Decimal("220.00"), confidence=0.75),
    )
    issues, needs_review = validate_extraction(ext, today=date(2026, 12, 1))
    assert needs_review is False
    low_fields = [i.field_name for i in issues if i.rule_code == "LOW_CONFIDENCE_FIELD"]
    assert low_fields == ["supplier_name"]
