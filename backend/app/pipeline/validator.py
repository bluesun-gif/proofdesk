"""Task 3 — Deterministic financial & duplicate validation rules engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from rapidfuzz import fuzz

from app.pipeline.normalizers import normalize_text
from app.pipeline.types import InvoiceExtractionResult, ValidationIssueResult

REQUIRED_FIELDS = ("invoice_number", "invoice_date", "supplier_name", "total")


@dataclass(frozen=True)
class ExistingInvoiceFingerprint:
    """Lightweight projection of existing DB invoices for exact & fuzzy duplicate checks."""

    document_id: str
    file_sha256: str
    invoice_number: str | None
    supplier_name: str | None
    invoice_date: date | None
    total: Decimal | None
    file_id: str | None = None


def validate_extraction(
    extraction: InvoiceExtractionResult,
    *,
    file_sha256: str = "",
    current_document_id: str | None = None,
    current_file_id: str | None = None,
    existing_invoices: list[ExistingInvoiceFingerprint] | None = None,
    math_tolerance: Decimal = Decimal("0.01"),
    low_confidence_threshold: float = 0.75,
    today: date | None = None,
) -> tuple[list[ValidationIssueResult], bool]:
    """Run all deterministic validation rules and return (issues, needs_review)."""
    issues: list[ValidationIssueResult] = []
    ref_today = today or date.today()
    scalars = extraction.scalar_fields()

    # 0. Pre-extraction non-invoice gate
    if extraction.document_type == "other":
        issues.append(
            ValidationIssueResult(
                rule_code="NOT_AN_INVOICE",
                severity="error",
                field_name=None,
                message="This document doesn't look like an invoice or receipt",
                details={
                    "document_type": "other",
                    "signals": extraction.document_type_signals,
                },
            )
        )
        return issues, True

    # 1. Missing required fields & ungrounded rejections
    for field_name in REQUIRED_FIELDS:
        field = scalars[field_name]
        if field.value is None:
            if field.ungrounded_reason:
                issues.append(
                    ValidationIssueResult(
                        rule_code="UNGROUNDED_FIELD",
                        severity="error",
                        field_name=field_name,
                        message=field.ungrounded_reason,
                        details={"required": True},
                    )
                )
            else:
                issues.append(
                    ValidationIssueResult(
                        rule_code="MISSING_REQUIRED_FIELD",
                        severity="error",
                        field_name=field_name,
                        message=f"Required field '{field_name}' is missing",
                    )
                )

    # Also log ungrounded non-required fields as warnings so reviewers know a hallucination was blocked
    for field_name, field in scalars.items():
        if field_name not in REQUIRED_FIELDS and field.value is None and field.ungrounded_reason:
            issues.append(
                ValidationIssueResult(
                    rule_code="UNGROUNDED_FIELD",
                    severity="warning",
                    field_name=field_name,
                    message=field.ungrounded_reason,
                    details={"required": False},
                )
            )

    # 2. Numeric validity checks (non-negative amounts; positive total)
    subtotal: Decimal | None = scalars["subtotal"].value
    tax: Decimal | None = scalars["tax"].value
    total: Decimal | None = scalars["total"].value

    for amt_field, amt_val in (("subtotal", subtotal), ("tax", tax), ("total", total)):
        if amt_val is not None and not isinstance(amt_val, Decimal):
            issues.append(
                ValidationIssueResult(
                    rule_code="INVALID_NUMERIC_VALUE",
                    severity="error",
                    field_name=amt_field,
                    message=f"Field '{amt_field}' is not a valid decimal number",
                    details={"raw": str(amt_val)},
                )
            )
        elif isinstance(amt_val, Decimal):
            if amt_field == "total" and amt_val <= Decimal("0"):
                issues.append(
                    ValidationIssueResult(
                        rule_code="NON_POSITIVE_TOTAL",
                        severity="error",
                        field_name="total",
                        message=f"Invoice total ({amt_val}) must be greater than zero",
                        details={"total": str(amt_val)},
                    )
                )
            elif amt_val < Decimal("0"):
                issues.append(
                    ValidationIssueResult(
                        rule_code="NEGATIVE_AMOUNT",
                        severity="error",
                        field_name=amt_field,
                        message=f"Field '{amt_field}' cannot be negative ({amt_val})",
                        details={amt_field: str(amt_val)},
                    )
                )

    # 3. Line-item math checks: quantity * unit_price == amount
    line_amounts: list[Decimal] = []
    inv_currency: str | None = scalars["currency"].value
    for item in extraction.line_items:
        if item.amount is not None:
            line_amounts.append(item.amount)
            if item.amount < Decimal("0"):
                issues.append(
                    ValidationIssueResult(
                        rule_code="NEGATIVE_AMOUNT",
                        severity="error",
                        field_name=f"line_items[{item.line_index}].amount",
                        message=f"Line item #{item.line_index + 1} has negative amount ({item.amount})",
                    )
                )
        if item.quantity is not None and item.unit_price is not None and item.amount is not None:
            expected_line = (item.quantity * item.unit_price).quantize(Decimal("0.01"))
            diff = abs(expected_line - item.amount)
            if diff > math_tolerance:
                issues.append(
                    ValidationIssueResult(
                        rule_code="LINE_ITEM_MATH_MISMATCH",
                        severity="error",
                        field_name=f"line_items[{item.line_index}].amount",
                        message=(
                            f"Line item #{item.line_index + 1}: qty ({item.quantity}) * "
                            f"unit_price ({item.unit_price}) = {expected_line}, "
                            f"but amount is {item.amount} (delta {diff})"
                        ),
                        details={
                            "expected": str(expected_line),
                            "actual": str(item.amount),
                            "delta": str(diff),
                        },
                    )
                )
        if inv_currency and item.currency and item.currency.upper() != str(inv_currency).upper():
            issues.append(
                ValidationIssueResult(
                    rule_code="CURRENCY_MISMATCH",
                    severity="error",
                    field_name=f"line_items[{item.line_index}].currency",
                    message=(
                        f"Line item #{item.line_index + 1} currency '{item.currency}' "
                        f"does not match invoice currency '{inv_currency}'"
                    ),
                )
            )

    # 4. Sum of line items == subtotal (or total if subtotal missing and tax is 0/None)
    # Note: If subtotal + tax == total already reconciles AND lines_sum < subtotal, OCR likely missed
    # a line item row (incomplete capture) -> emit a warning instead of a hard error to keep review queue signal high.
    headers_reconcile = (
        isinstance(subtotal, Decimal)
        and isinstance(total, Decimal)
        and abs((subtotal + (tax if isinstance(tax, Decimal) else Decimal("0.00"))) - total) <= math_tolerance
    )
    if line_amounts:
        lines_sum = sum(line_amounts, Decimal("0.00"))
        if isinstance(subtotal, Decimal):
            diff = abs(lines_sum - subtotal)
            if diff > math_tolerance:
                incomplete_only = headers_reconcile and lines_sum < subtotal
                issues.append(
                    ValidationIssueResult(
                        rule_code="LINE_ITEMS_SUM_MISMATCH",
                        severity="warning" if incomplete_only else "error",
                        field_name="subtotal",
                        message=(
                            f"Captured line items sum ({lines_sum}) is below subtotal ({subtotal}) "
                            f"(delta {diff}); subtotal + tax = total reconciles so line capture may be incomplete"
                            if incomplete_only
                            else f"Sum of line items ({lines_sum}) does not equal subtotal ({subtotal}) (delta {diff})"
                        ),
                        details={
                            "line_items_sum": str(lines_sum),
                            "subtotal": str(subtotal),
                            "delta": str(diff),
                            "incomplete_capture_warning": incomplete_only,
                        },
                    )
                )
        elif isinstance(total, Decimal) and (tax is None or tax == Decimal("0")):
            diff = abs(lines_sum - total)
            if diff > math_tolerance:
                incomplete_only = lines_sum < total
                issues.append(
                    ValidationIssueResult(
                        rule_code="LINE_ITEMS_SUM_MISMATCH",
                        severity="warning" if incomplete_only else "error",
                        field_name="total",
                        message=(f"Sum of line items ({lines_sum}) does not equal total ({total}) (delta {diff})"),
                        details={
                            "line_items_sum": str(lines_sum),
                            "total": str(total),
                            "delta": str(diff),
                            "incomplete_capture_warning": incomplete_only,
                        },
                    )
                )

    # 5. Subtotal + Tax == Total
    if isinstance(subtotal, Decimal) and isinstance(total, Decimal):
        tax_eff = tax if isinstance(tax, Decimal) else Decimal("0.00")
        expected_total = subtotal + tax_eff
        diff = abs(expected_total - total)
        if diff > math_tolerance:
            issues.append(
                ValidationIssueResult(
                    rule_code="TOTAL_MATH_MISMATCH",
                    severity="error",
                    field_name="total",
                    message=(
                        f"Subtotal ({subtotal}) + tax ({tax_eff}) = {expected_total}, "
                        f"but total is {total} (delta {diff})"
                    ),
                    details={
                        "subtotal": str(subtotal),
                        "tax": str(tax_eff),
                        "expected_total": str(expected_total),
                        "actual_total": str(total),
                        "delta": str(diff),
                    },
                )
            )

    # 6. Implausible tax rate check (> 35% of subtotal)
    if isinstance(subtotal, Decimal) and isinstance(tax, Decimal) and subtotal > Decimal("0"):
        rate = tax / subtotal
        if rate > Decimal("0.35"):
            issues.append(
                ValidationIssueResult(
                    rule_code="IMPLAUSIBLE_TAX_RATE",
                    severity="error",
                    field_name="tax",
                    message=(f"Computed tax rate ({(rate * 100):.1f}%) exceeds 35% plausibility ceiling"),
                    details={"tax_rate_pct": str(round(float(rate * 100), 2))},
                )
            )

    # 7. Date checks (future invoice date)
    inv_date: date | None = scalars["invoice_date"].value
    if isinstance(inv_date, date) and inv_date > ref_today + timedelta(days=1):
        issues.append(
            ValidationIssueResult(
                rule_code="FUTURE_INVOICE_DATE",
                severity="warning",
                field_name="invoice_date",
                message=f"Invoice date {inv_date.isoformat()} is in the future (today: {ref_today.isoformat()})",
                details={"invoice_date": inv_date.isoformat()},
            )
        )

    # 8. Ambiguous bare "$" currency check
    if scalars["currency"].currency_ambiguous:
        issues.append(
            ValidationIssueResult(
                rule_code="AMBIGUOUS_CURRENCY",
                severity="warning",
                field_name="currency",
                message="Bare '$' currency symbol without explicit ISO code (USD/CAD/AUD); confirm currency",
            )
        )

    # 9. Duplicate detection (file hash, exact supplier+invoice_no, fuzzy supplier+amount+date)
    if existing_invoices:
        inv_no_norm = normalize_text(str(scalars["invoice_number"].value or ""))
        sup_norm = normalize_text(str(scalars["supplier_name"].value or ""))

        for existing in existing_invoices:
            if current_document_id and existing.document_id == current_document_id:
                continue

            if (
                file_sha256
                and existing.file_sha256 == file_sha256
                and not (current_file_id and existing.file_id == current_file_id)
            ):
                issues.append(
                    ValidationIssueResult(
                        rule_code="DUPLICATE_FILE_HASH",
                        severity="error",
                        field_name="file",
                        message=f"Identical file hash already exists (document {existing.document_id})",
                        details={"duplicate_document_id": existing.document_id},
                    )
                )
                break

            ex_no_norm = normalize_text(existing.invoice_number)
            ex_sup_norm = normalize_text(existing.supplier_name)

            if inv_no_norm and ex_no_norm and inv_no_norm == ex_no_norm:
                sup_sim = fuzz.token_sort_ratio(sup_norm, ex_sup_norm) if (sup_norm and ex_sup_norm) else 100.0
                if sup_sim >= 85.0:
                    issues.append(
                        ValidationIssueResult(
                            rule_code="DUPLICATE_INVOICE_EXACT",
                            severity="error",
                            field_name="invoice_number",
                            message=(
                                f"Exact duplicate invoice '{scalars['invoice_number'].value}' "
                                f"for supplier '{scalars['supplier_name'].value}' "
                                f"(matches document {existing.document_id})"
                            ),
                            details={"duplicate_document_id": existing.document_id},
                        )
                    )
                    break

            # Fuzzy duplicate: similar supplier + same total + date within 3 days
            if (
                sup_norm
                and ex_sup_norm
                and isinstance(total, Decimal)
                and isinstance(existing.total, Decimal)
                and abs(total - existing.total) <= math_tolerance
                and isinstance(inv_date, date)
                and isinstance(existing.invoice_date, date)
                and abs((inv_date - existing.invoice_date).days) <= 3
            ):
                sup_sim = fuzz.token_sort_ratio(sup_norm, ex_sup_norm)
                if sup_sim >= 85.0:
                    issues.append(
                        ValidationIssueResult(
                            rule_code="DUPLICATE_INVOICE_FUZZY",
                            severity="error",
                            field_name="total",
                            message=(
                                f"Probable duplicate invoice: same supplier (~{sup_sim:.0f}%), "
                                f"total ({total}), and date near {existing.invoice_date.isoformat()} "
                                f"(document {existing.document_id})"
                            ),
                            details={
                                "duplicate_document_id": existing.document_id,
                                "supplier_similarity": round(sup_sim, 1),
                            },
                        )
                    )
                    break

    # 10. Low-confidence field flags
    for field_name in ("invoice_number", "invoice_date", "supplier_name", "total"):
        field = scalars[field_name]
        if field.value is not None and field.confidence < low_confidence_threshold:
            issues.append(
                ValidationIssueResult(
                    rule_code="LOW_CONFIDENCE_FIELD",
                    severity="warning",
                    field_name=field_name,
                    message=(
                        f"Field '{field_name}' has low extraction confidence "
                        f"({field.confidence:.2f} < {low_confidence_threshold:.2f})"
                    ),
                    details={"confidence": field.confidence},
                )
            )

    needs_review = any(issue.severity == "error" for issue in issues)
    return issues, needs_review
