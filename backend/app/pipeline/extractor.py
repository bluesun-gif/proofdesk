"""3-layer invoice extraction orchestrator: Rules (L1) -> Optional LLM (L2) -> Grounding Gate (L3)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from app.pipeline.doc_classifier import classify_document_type
from app.pipeline.grounding import ground_extraction
from app.pipeline.llm_providers import BaseLLMProvider, get_llm_provider
from app.pipeline.normalizers import (
    normalize_currency,
    normalize_text,
    parse_date_iso,
    parse_decimal,
)
from app.pipeline.rules_extractor import (
    extract_from_pages_rules,
    extract_from_spreadsheet_invoice,
)
from app.pipeline.types import (
    ExtractedField,
    ExtractedLineItem,
    InvoiceExtractionResult,
    ParsedPage,
    StructuredSpreadsheetInvoice,
)
from app.pipeline.validator import REQUIRED_FIELDS, validate_extraction


def _values_agree(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return False
    if isinstance(a, Decimal) and isinstance(b, Decimal):
        return abs(a - b) <= Decimal("0.01")
    if isinstance(a, date) and isinstance(b, date):
        return a == b
    return normalize_text(str(a)) == normalize_text(str(b))


def _parse_llm_scalar(field_name: str, raw_val: Any, full_text: str) -> tuple[Any, bool]:
    if raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
        return None, False
    if field_name in {"subtotal", "tax", "total"}:
        return parse_decimal(raw_val), False
    if field_name == "invoice_date":
        return parse_date_iso(raw_val, context_text=full_text), False
    if field_name == "currency":
        code, ambig, _ = normalize_currency(str(raw_val), context_text=full_text)
        return code, ambig
    return str(raw_val).strip(), False


def _merge_rules_and_llm(
    rules_res: InvoiceExtractionResult,
    llm_raw: dict[str, Any],
    full_text: str,
    mode: str,
    model_name: str | None,
) -> tuple[InvoiceExtractionResult, dict[str, bool]]:
    """Merge Layer 1 rules with Layer 2 LLM proposals, tracking agreement for confidence calibration."""
    merged_scalars: dict[str, ExtractedField] = {}
    agreement: dict[str, bool] = {}

    for fname, rule_field in rules_res.scalar_fields().items():
        llm_val, llm_ambig = _parse_llm_scalar(fname, llm_raw.get(fname), full_text)
        if rule_field.value is not None and llm_val is not None:
            if _values_agree(rule_field.value, llm_val):
                agreement[fname] = True
                merged_scalars[fname] = rule_field.model_copy(
                    update={"method": "both", "confidence": max(rule_field.confidence, 0.94)}
                )
            else:
                # Prefer LLM on complex layout fields (party names), keep rules when unambiguous
                agreement[fname] = False
                merged_scalars[fname] = ExtractedField(
                    value=llm_val,
                    confidence=0.86,
                    method="llm",
                    currency_ambiguous=llm_ambig,
                )
        elif llm_val is not None:
            agreement[fname] = False
            merged_scalars[fname] = ExtractedField(
                value=llm_val,
                confidence=0.88,
                method="llm",
                currency_ambiguous=llm_ambig,
            )
        else:
            agreement[fname] = False
            merged_scalars[fname] = rule_field

    llm_lines_raw = llm_raw.get("line_items")
    merged_lines: list[ExtractedLineItem] = rules_res.line_items
    if isinstance(llm_lines_raw, list) and llm_lines_raw:
        parsed_llm_lines: list[ExtractedLineItem] = []
        default_curr = merged_scalars["currency"].value
        for idx, row in enumerate(llm_lines_raw):
            if not isinstance(row, dict):
                continue
            desc = str(row["description"]).strip() if row.get("description") else None
            qty = parse_decimal(row.get("quantity"))
            up = parse_decimal(row.get("unit_price"))
            amt = parse_decimal(row.get("amount"))
            if desc or amt is not None:
                parsed_llm_lines.append(
                    ExtractedLineItem(
                        line_index=idx,
                        description=desc,
                        quantity=qty,
                        unit_price=up,
                        amount=amt,
                        currency=default_curr,
                        confidence=0.86,
                        method="llm",
                    )
                )
        if parsed_llm_lines:
            merged_lines = parsed_llm_lines

    return (
        InvoiceExtractionResult(
            **merged_scalars,
            line_items=merged_lines,
            extraction_mode=mode,
            llm_model=model_name,
        ),
        agreement,
    )


def should_escalate_to_llm(
    grounded_rules: InvoiceExtractionResult,
    pages: list[ParsedPage],
    confidence_threshold: float = 0.85,
) -> tuple[bool, str]:
    """Cascade gate: invoke LLM only when deterministic rules are missing, ungrounded, low-conf, or invalid."""
    scalars = grounded_rules.scalar_fields()
    missing_req = [f for f in REQUIRED_FIELDS if scalars[f].value is None]
    if missing_req:
        return True, f"missing_required:{','.join(missing_req)}"

    ungrounded = [name for name, f in scalars.items() if f.ungrounded_reason]
    if ungrounded:
        return True, f"ungrounded:{','.join(ungrounded)}"

    issues, needs_review = validate_extraction(grounded_rules)
    if needs_review:
        err_codes = sorted({i.rule_code for i in issues if i.severity == "error"})
        return True, f"validation_errors:{','.join(err_codes)}"

    low_req = [f for f in REQUIRED_FIELDS if scalars[f].confidence < confidence_threshold]
    if low_req or grounded_rules.overall_confidence < confidence_threshold:
        return True, f"low_confidence:{grounded_rules.overall_confidence:.2f}"

    if any(p.ocr_used and (p.ocr_confidence or 1.0) < 0.86 for p in pages if p.status == "ok"):
        return True, "low_ocr_quality"

    return False, "high_confidence_rules_verified"


def extract_invoice_from_pages(
    pages: list[ParsedPage],
    llm_provider: BaseLLMProvider | None = None,
    force_rules_only: bool = False,
    use_cascade: bool = True,
) -> InvoiceExtractionResult:
    """Run Document-Type Gate -> L1 (rules) -> Cascade Gate -> L2 (optional LLM) -> L3 (mandatory grounding)."""
    provider = llm_provider or get_llm_provider(force_rules_only=force_rules_only)

    # Layer 0: Pre-extraction document-type gate (invoice | receipt | other)
    doc_cls = classify_document_type(pages)
    if doc_cls.document_type == "other":
        non_inv_field = lambda: ExtractedField(  # noqa: E731
            value=None,
            confidence=0.0,
            source=None,
            method="rule",
            ungrounded_reason="document is not an invoice",
        )
        return InvoiceExtractionResult(
            invoice_number=non_inv_field(),
            invoice_date=non_inv_field(),
            supplier_name=non_inv_field(),
            customer_name=non_inv_field(),
            subtotal=non_inv_field(),
            tax=non_inv_field(),
            total=non_inv_field(),
            currency=non_inv_field(),
            line_items=[],
            overall_confidence=0.0,
            extraction_mode=provider.mode,
            llm_model=provider.model_name,
            cascade_used_llm=False,
            cascade_reason="skipped_not_an_invoice",
            document_type="other",
            document_type_confidence=doc_cls.confidence,
            document_type_signals=doc_cls.signals,
        )

    # Layer 1: Deterministic rules + layout extraction, immediately verified by Layer 3 grounding
    rules_result = extract_from_pages_rules(pages).model_copy(
        update={
            "document_type": doc_cls.document_type,
            "document_type_confidence": doc_cls.confidence,
            "document_type_signals": doc_cls.signals,
        }
    )
    grounded_rules = ground_extraction(rules_result, pages)

    agreement: dict[str, bool] = {}

    if provider.mode != "rules_only":
        escalate, cascade_reason = (
            should_escalate_to_llm(grounded_rules, pages) if use_cascade else (True, "cascade_disabled")
        )
        if not escalate:
            return grounded_rules.model_copy(
                update={
                    "extraction_mode": provider.mode,
                    "llm_model": provider.model_name,
                    "cascade_used_llm": False,
                    "cascade_reason": cascade_reason,
                }
            )

        # Layer 2: Optional pluggable LLM (multimodal image attached on scanned/OCR or incomplete pages)
        full_text = "\n\n".join(f"[Page {p.page_number}]\n{p.text}" for p in pages if p.status == "ok" and p.text)
        ocr_pages = [p for p in pages if p.status == "ok" and p.ocr_used and p.image_bytes]
        key_missing = any(
            f.value is None
            for f in (
                grounded_rules.invoice_number,
                grounded_rules.supplier_name,
                grounded_rules.total,
            )
        )
        page_img: bytes | None = None
        if ocr_pages:
            page_img = ocr_pages[0].image_bytes
        elif key_missing:
            first_with_img = next((p for p in pages if p.status == "ok" and p.image_bytes), None)
            if first_with_img:
                page_img = first_with_img.image_bytes

        llm_raw = provider.extract_invoice(full_text, page_image_png=page_img)
        if llm_raw is not None:
            merged, agreement = _merge_rules_and_llm(
                rules_result,
                llm_raw,
                full_text=full_text,
                mode=provider.mode,
                model_name=provider.model_name,
            )
            merged = merged.model_copy(
                update={
                    "document_type": doc_cls.document_type,
                    "document_type_confidence": doc_cls.confidence,
                    "document_type_signals": doc_cls.signals,
                }
            )
            # Layer 3: Ground merged result; recover any field where LLM hallucinated if rules had a grounded value
            grounded = ground_extraction(merged, pages, method_agreement=agreement)
            recovered: dict[str, Any] = {
                "cascade_used_llm": True,
                "cascade_reason": cascade_reason,
            }
            for fname, gf in grounded.scalar_fields().items():
                rf = getattr(grounded_rules, fname)
                if gf.value is None and gf.ungrounded_reason and rf.value is not None:
                    recovered[fname] = rf
                else:
                    recovered[fname] = gf
            return grounded.model_copy(update=recovered)

    return grounded_rules.model_copy(
        update={
            "cascade_used_llm": False,
            "cascade_reason": "rules_only_mode" if provider.mode == "rules_only" else "llm_fallback_to_rules",
        }
    )


def extract_invoice_from_spreadsheet(
    record: StructuredSpreadsheetInvoice,
) -> InvoiceExtractionResult:
    """Extract and preserve exact cell provenance from a structured spreadsheet record."""
    return extract_from_spreadsheet_invoice(record)
