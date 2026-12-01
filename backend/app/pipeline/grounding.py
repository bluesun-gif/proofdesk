"""Layer 3 Mandatory Deterministic Grounding Gate — ProofDesk's headline anti-hallucination engine.

Every non-null extracted value MUST be verified against the source document text / word boxes
(or spreadsheet cell provenance). Any value that cannot be grounded is downgraded to `None`
with an explicit `ungrounded_reason` — never silently invented or guessed.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Any

from rapidfuzz import fuzz

from app.pipeline.normalizers import (
    EXPLICIT_SYMBOL_TO_ISO,
    normalize_text,
    parse_date_iso,
    parse_decimal,
)
from app.pipeline.types import (
    ExtractedField,
    ExtractedLineItem,
    FieldSource,
    InvoiceExtractionResult,
    ParsedPage,
    WordBox,
)

_REVERSE_CURRENCY_SYMBOLS: dict[str, tuple[str, ...]] = {
    "USD": ("USD", "US$", "$"),
    "EUR": ("EUR", "€"),
    "GBP": ("GBP", "£"),
    "BDT": ("BDT", "৳", "TK", "TK."),
    "CAD": ("CAD", "CA$", "C$", "$"),
    "AUD": ("AUD", "A$", "AU$", "$"),
    "INR": ("INR", "₹", "RS", "RS."),
    "JPY": ("JPY", "¥"),
}


def _union_bbox(boxes: list[WordBox]) -> list[float] | None:
    if not boxes:
        return None
    x0 = min(b.bbox[0] for b in boxes)
    y0 = min(b.bbox[1] for b in boxes)
    x1 = max(b.bbox[2] for b in boxes)
    y1 = max(b.bbox[3] for b in boxes)
    return [round(x0, 5), round(y0, 5), round(x1, 5), round(y1, 5)]


def _mean_ocr_conf(boxes: list[WordBox], default_conf: float = 0.95) -> float:
    if not boxes:
        return default_conf
    return sum(b.confidence for b in boxes) / len(boxes)


def _find_line_snippet(pages: list[ParsedPage], page_num: int, needle_norm: str) -> str | None:
    for p in pages:
        if p.page_number != page_num:
            continue
        for ln in p.text.splitlines():
            if needle_norm and needle_norm in normalize_text(ln):
                return ln.strip()[:240]
    return None


def _ground_decimal_value(
    target: Decimal,
    pages: list[ParsedPage],
) -> tuple[FieldSource | None, float]:
    """Verify that a Decimal figure actually appears in the document's numbers."""
    # Separate numeric token matcher (never swallows space-separated table columns into one integer)
    num_token_re = re.compile(r"[(\-]?\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{1,4})?\)?|[(\-]?\d+(?:[.,]\d{1,4})?\)?")
    for page in pages:
        if page.status != "ok":
            continue
        for wb in page.words:
            parsed = parse_decimal(wb.text)
            if parsed is not None and abs(parsed - target) <= Decimal("0.001"):
                snippet = _find_line_snippet(pages, page.page_number, normalize_text(wb.text)) or wb.text
                return (
                    FieldSource(page=page.page_number, bbox=wb.bbox, snippet=snippet),
                    wb.confidence,
                )
            # Also scan numeric tokens inside multi-word OCR line boxes
            for m in num_token_re.finditer(wb.text):
                parsed_tok = parse_decimal(m.group(0))
                if parsed_tok is not None and abs(parsed_tok - target) <= Decimal("0.001"):
                    snippet = _find_line_snippet(pages, page.page_number, normalize_text(m.group(0))) or wb.text
                    return (
                        FieldSource(page=page.page_number, bbox=wb.bbox, snippet=snippet),
                        wb.confidence,
                    )
        # Fallback: scan individual numeric tokens in page text lines
        for ln in page.text.splitlines():
            for m in num_token_re.finditer(ln):
                parsed = parse_decimal(m.group(0))
                if parsed is not None and abs(parsed - target) <= Decimal("0.001"):
                    tok_digits = re.sub(r"\D", "", m.group(0))
                    matched_boxes = [wb for wb in page.words if tok_digits and tok_digits in re.sub(r"\D", "", wb.text)]
                    bbox = matched_boxes[0].bbox if matched_boxes else None
                    conf = matched_boxes[0].confidence if matched_boxes else (page.ocr_confidence or 0.92)
                    return FieldSource(page=page.page_number, bbox=bbox, snippet=ln.strip()[:240]), conf
    return None, 0.0


def _ground_date_value(
    target: date,
    pages: list[ParsedPage],
) -> tuple[FieldSource | None, float]:
    """Verify that an ISO date matches a real date expression present in the document."""
    date_candidates_re = re.compile(
        r"\b(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|"
        r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}|"
        r"\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4})\b",
        re.IGNORECASE,
    )
    for page in pages:
        if page.status != "ok":
            continue
        for ln in page.text.splitlines():
            for m in date_candidates_re.finditer(ln):
                parsed = parse_date_iso(m.group(0))
                if parsed == target:
                    norm_match = normalize_text(m.group(0))
                    tokens = norm_match.split()
                    matched_boxes = [
                        wb
                        for wb in page.words
                        if norm_match in normalize_text(wb.text) or normalize_text(wb.text) in tokens
                    ]
                    bbox = _union_bbox(matched_boxes[:4]) if matched_boxes else None
                    conf = _mean_ocr_conf(matched_boxes[:4], page.ocr_confidence or 0.94)
                    return FieldSource(page=page.page_number, bbox=bbox, snippet=ln.strip()[:240]), conf
    return None, 0.0


def _ground_currency_value(
    iso_code: str,
    pages: list[ParsedPage],
) -> tuple[FieldSource | None, float]:
    tokens = _REVERSE_CURRENCY_SYMBOLS.get(iso_code.upper(), (iso_code.upper(),))
    # Also include any explicit symbol mapping to this ISO code
    extra = [sym for sym, code in EXPLICIT_SYMBOL_TO_ISO.items() if code == iso_code.upper()]
    needles = list(dict.fromkeys(list(tokens) + extra))

    for page in pages:
        if page.status != "ok":
            continue
        for wb in page.words:
            wb_up = wb.text.upper()
            for needle in needles:
                if len(needle) == 1:
                    if needle in wb.text:
                        return (
                            FieldSource(page=page.page_number, bbox=wb.bbox, snippet=wb.text),
                            wb.confidence,
                        )
                elif re.search(rf"(?:^|\b){re.escape(needle.upper())}(?:\b|$)", wb_up):
                    return (
                        FieldSource(page=page.page_number, bbox=wb.bbox, snippet=wb.text),
                        wb.confidence,
                    )
        for ln in page.text.splitlines():
            ln_up = ln.upper()
            for needle in needles:
                if (len(needle) == 1 and needle in ln) or (
                    len(needle) > 1 and re.search(rf"\b{re.escape(needle.upper())}\b", ln_up)
                ):
                    return (
                        FieldSource(page=page.page_number, bbox=None, snippet=ln.strip()[:240]),
                        page.ocr_confidence or 0.93,
                    )
    return None, 0.0


def _ground_string_value(
    target: str,
    pages: list[ParsedPage],
    fuzzy_threshold: float = 88.0,
) -> tuple[FieldSource | None, float]:
    """Verify exact or high-threshold normalised match for invoice numbers and party names."""
    norm_target = normalize_text(target)
    if not norm_target:
        return None, 0.0
    compact_target = norm_target.replace(" ", "")
    target_tokens = norm_target.split()

    for page in pages:
        if page.status != "ok":
            continue

        # 1. Exact normalised substring match on a line
        for ln in page.text.splitlines():
            ln_norm = normalize_text(ln)
            if not ln_norm:
                continue
            if norm_target in ln_norm or (len(compact_target) >= 4 and compact_target in ln_norm.replace(" ", "")):
                matched_boxes = _locate_boxes_for_tokens(page.words, target_tokens, compact_target)
                bbox = _union_bbox(matched_boxes)
                conf = _mean_ocr_conf(matched_boxes, page.ocr_confidence or 0.95)
                return FieldSource(page=page.page_number, bbox=bbox, snippet=ln.strip()[:240]), conf

        # 2. High-threshold fuzzy match on multi-character names/IDs (handles OCR 0/O, l/1 noise)
        if len(norm_target) >= 4:
            best_score = 0.0
            best_line = ""
            for ln in page.text.splitlines():
                ln_norm = normalize_text(ln)
                if len(ln_norm) < 3:
                    continue
                score = fuzz.partial_ratio(norm_target, ln_norm)
                if score > best_score:
                    best_score = score
                    best_line = ln.strip()
            if best_score >= fuzzy_threshold:
                matched_boxes = _locate_boxes_for_tokens(page.words, target_tokens, compact_target)
                bbox = _union_bbox(matched_boxes)
                ocr_c = _mean_ocr_conf(matched_boxes, page.ocr_confidence or 0.88)
                return (
                    FieldSource(page=page.page_number, bbox=bbox, snippet=best_line[:240]),
                    ocr_c * (best_score / 100.0),
                )

    return None, 0.0


def _locate_boxes_for_tokens(
    words: list[WordBox],
    target_tokens: list[str],
    compact_target: str,
) -> list[WordBox]:
    if not words:
        return []
    # Single-box compact hit (ideal for invoice numbers or single-line RapidOCR boxes)
    for wb in words:
        wb_compact = normalize_text(wb.text).replace(" ", "")
        if compact_target and (compact_target in wb_compact or (len(wb_compact) >= 4 and wb_compact in compact_target)):
            return [wb]

    # Contiguous multi-word sequence hit (ideal for pdfplumber word-level tokens)
    n = len(target_tokens)
    if n > 0:
        norm_words = [normalize_text(wb.text) for wb in words]
        for i in range(len(words)):
            window = norm_words[i : i + n]
            if window == target_tokens:
                return words[i : i + n]
        # Partial token coverage on same vertical band
        hits = [wb for wb, nw in zip(words, norm_words, strict=False) if nw and nw in target_tokens]
        if hits:
            y0_anchor = hits[0].bbox[1]
            same_line = [wb for wb in hits if abs(wb.bbox[1] - y0_anchor) <= 0.03]
            return same_line[: max(1, n + 1)]
    return []


def ground_extraction(
    result: InvoiceExtractionResult,
    pages: list[ParsedPage],
    method_agreement: dict[str, bool] | None = None,
) -> InvoiceExtractionResult:
    """Enforce ProofDesk's zero-hallucination grounding gate on every field and line item."""
    agreement = method_agreement or {}

    def _calibrate_confidence(base_ocr: float, agreed: bool, field_method: str, is_ambig: bool) -> float:
        score = max(0.0, min(1.0, base_ocr))
        if agreed and field_method == "both":
            score = min(0.99, score * 0.55 + 0.44)
        elif field_method == "llm":
            score = min(0.95, score * 0.93)
        elif field_method == "rule":
            score = min(0.94, score * 0.92)
        if is_ambig:
            score = min(score, 0.72)
        return round(score, 4)

    def _verify_scalar(name: str, field: ExtractedField) -> ExtractedField:
        if field.value is None:
            return field

        # Spreadsheet extractions carry direct cell_ref provenance already
        if field.method == "spreadsheet" and field.source and field.source.cell_ref:
            return field

        src: FieldSource | None = None
        ground_conf = 0.0

        if isinstance(field.value, Decimal):
            src, ground_conf = _ground_decimal_value(field.value, pages)
        elif isinstance(field.value, date):
            src, ground_conf = _ground_date_value(field.value, pages)
        elif name == "currency":
            src, ground_conf = _ground_currency_value(str(field.value), pages)
        else:
            # Stricter threshold for invoice numbers so digits can't be fabricated
            thresh = 94.0 if name == "invoice_number" else 86.0
            src, ground_conf = _ground_string_value(str(field.value), pages, fuzzy_threshold=thresh)

        if src is None:
            return ExtractedField(
                value=None,
                confidence=0.0,
                source=None,
                method=field.method,
                ungrounded_reason=(
                    f"Rejected ungrounded {name} value '{field.value}': not found in source document text"
                ),
            )

        calibrated = _calibrate_confidence(
            base_ocr=ground_conf,
            agreed=agreement.get(name, False),
            field_method=field.method,
            is_ambig=field.currency_ambiguous,
        )
        return ExtractedField(
            value=field.value,
            confidence=calibrated,
            source=src,
            method=field.method,
            ungrounded_reason=None,
            currency_ambiguous=field.currency_ambiguous,
        )

    grounded_scalars: dict[str, Any] = {}
    for fname, fobj in result.scalar_fields().items():
        grounded_scalars[fname] = _verify_scalar(fname, fobj)

    grounded_items: list[ExtractedLineItem] = []
    for item in result.line_items:
        if item.method == "spreadsheet" and item.source and item.source.cell_ref:
            grounded_items.append(item)
            continue

        # Ground at least amount or description in the source document
        amt_src, amt_conf = _ground_decimal_value(item.amount, pages) if item.amount is not None else (None, 0.0)
        desc_src, desc_conf = (
            _ground_string_value(item.description, pages, fuzzy_threshold=82.0) if item.description else (None, 0.0)
        )

        # Reject invented amounts if amount was proposed but not found in source text
        final_amount = item.amount
        item_reason: str | None = None
        if item.amount is not None and amt_src is None:
            final_amount = None
            item_reason = f"Rejected ungrounded line item amount '{item.amount}'"

        final_unit_price = item.unit_price
        if item.unit_price is not None:
            up_src, _ = _ground_decimal_value(item.unit_price, pages)
            if up_src is None:
                final_unit_price = None
                item_reason = (item_reason + "; " if item_reason else "") + (
                    f"Rejected ungrounded unit_price '{item.unit_price}'"
                )

        if desc_src is None and amt_src is None:
            # Drop completely hallucinated line items with zero textual basis
            continue

        merged_src = desc_src or amt_src
        if desc_src and amt_src and desc_src.page == amt_src.page and desc_src.bbox and amt_src.bbox:
            merged_src = FieldSource(
                page=desc_src.page,
                bbox=[
                    round(min(desc_src.bbox[0], amt_src.bbox[0]), 5),
                    round(min(desc_src.bbox[1], amt_src.bbox[1]), 5),
                    round(max(desc_src.bbox[2], amt_src.bbox[2]), 5),
                    round(max(desc_src.bbox[3], amt_src.bbox[3]), 5),
                ],
                snippet=desc_src.snippet or amt_src.snippet,
            )

        confs = [c for c in (amt_conf, desc_conf) if c > 0]
        item_conf = round(sum(confs) / len(confs), 4) if confs else 0.70

        grounded_items.append(
            ExtractedLineItem(
                line_index=len(grounded_items),
                description=item.description if desc_src else None,
                quantity=item.quantity,
                unit_price=final_unit_price,
                amount=final_amount,
                currency=item.currency,
                confidence=item_conf,
                source=merged_src,
                method=item.method,
                ungrounded_reason=item_reason,
            )
        )

    present_confs = [f.confidence for f in grounded_scalars.values() if f.value is not None and f.confidence > 0]
    overall = round(sum(present_confs) / len(present_confs), 4) if present_confs else 0.0

    return InvoiceExtractionResult(
        **grounded_scalars,
        line_items=grounded_items,
        overall_confidence=overall,
        extraction_mode=result.extraction_mode,
        llm_model=result.llm_model,
    )
