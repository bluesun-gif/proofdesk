"""Layer 3 Mandatory Deterministic Grounding Gate — ProofDesk's headline anti-hallucination engine.

Every non-null extracted value MUST be verified against whole-token source evidence in the
document's word boxes / lines (or spreadsheet cell provenance). Digit fragments inside
company registration numbers (e.g. '6' inside '(65351-M)'), percentages ('6%'), or phone
numbers are NEVER accepted as grounded monetary values. Any ungrounded value is returned as
`None` with an explicit `ungrounded_reason`.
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
    "MYR": ("MYR", "RM", "RM."),
    "CAD": ("CAD", "CA$", "C$", "$"),
    "AUD": ("AUD", "A$", "AU$", "$"),
    "INR": ("INR", "₹", "RS", "RS."),
    "JPY": ("JPY", "¥"),
}

# Strict whole-token numeric matcher: NEVER matches fragments inside (65351-M), 6%, 07-388, or SKUs
_STANDALONE_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9/\-\.])"
    r"([(\-]?(?:(?:US\$|CA\$|A\$|RM\.?|€|£|\$|৳|₹|¥)\s*)?"
    r"(?:\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{1,4})?|\d+(?:[.,]\d{1,4})?)\)?)"
    r"(?![A-Za-z0-9/\-%\.])"
)

# Lines that only carry registration/contact metadata should not ground monetary totals
_NON_MONETARY_LINE_RE = re.compile(
    r"\b(?:roc\s*no|reg\.?\s*no|co\.?\s*no|gst\s*(?:id|no|reg)|tel|fax|phone|hp|email|www\.|postcode)\b",
    re.IGNORECASE,
)
_MONETARY_LINE_CUE_RE = re.compile(
    r"\b(?:total|subtotal|sub-total|tax|vat|gst|amount|net|gross|due|payable|cash|visa|master|"
    r"change|rounding|round|price|rate|balance|RM|MYR|USD|EUR|GBP|BDT|CAD|AUD)\b|[€£$৳₹¥]",
    re.IGNORECASE,
)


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


def _extract_standalone_decimals(text: str) -> list[tuple[str, Decimal]]:
    """Return every standalone monetary/numeric token in text that is not a fragment, ID, or %."""
    found: list[tuple[str, Decimal]] = []
    for m in _STANDALONE_NUM_RE.finditer(text):
        raw_tok = m.group(1).strip()
        # Reject unmatched parentheses like "(65351" or "65351)"
        if (raw_tok.startswith("(") and not raw_tok.endswith(")")) or (
            raw_tok.endswith(")") and not raw_tok.startswith("(")
        ):
            continue
        dec = parse_decimal(raw_tok)
        if dec is not None:
            found.append((raw_tok, dec))
    return found


def _is_non_monetary_id_line(line: str) -> bool:
    return bool(_NON_MONETARY_LINE_RE.search(line)) and not bool(_MONETARY_LINE_CUE_RE.search(line))


def _find_line_with_decimal(pages: list[ParsedPage], page_num: int, target: Decimal) -> str | None:
    for p in pages:
        if p.page_number != page_num:
            continue
        for ln in p.text.splitlines():
            if _is_non_monetary_id_line(ln):
                continue
            for _tok, dec in _extract_standalone_decimals(ln):
                if abs(dec - target) <= Decimal("0.001"):
                    return ln.strip()[:240]
    return None


def _ground_decimal_value(
    target: Decimal,
    pages: list[ParsedPage],
) -> tuple[FieldSource | None, float]:
    """Verify that an exact standalone Decimal figure appears in the document (never digit fragments)."""
    for page in pages:
        if page.status != "ok":
            continue

        # Check whether target appears on any non-ID text line on this page.
        # If page.text is populated and every occurrence sits on a REG/ROC/TEL/GST-ID line, reject it!
        has_page_text = bool(page.text.strip())
        valid_line = _find_line_with_decimal(pages, page.page_number, target)
        if has_page_text and valid_line is None:
            continue

        # 1. Search WordBoxes for a standalone numeric token equal to target
        for wb in page.words:
            if _is_non_monetary_id_line(wb.text):
                continue
            for _raw_tok, dec in _extract_standalone_decimals(wb.text):
                if abs(dec - target) <= Decimal("0.001"):
                    snippet = valid_line or wb.text
                    return (
                        FieldSource(page=page.page_number, bbox=wb.bbox, snippet=snippet[:240]),
                        wb.confidence,
                    )

        # 2. Fallback: valid monetary line matched even if WordBoxes didn't isolate the exact token
        if valid_line is not None:
            matched_boxes = [
                wb
                for wb in page.words
                if not _is_non_monetary_id_line(wb.text)
                and any(abs(d - target) <= Decimal("0.001") for _, d in _extract_standalone_decimals(wb.text))
            ]
            bbox = matched_boxes[0].bbox if matched_boxes else None
            conf = matched_boxes[0].confidence if matched_boxes else (page.ocr_confidence or 0.92)
            return FieldSource(page=page.page_number, bbox=bbox, snippet=valid_line[:240]), conf
    return None, 0.0


def _ground_date_value(
    target: date,
    pages: list[ParsedPage],
    full_text: str,
) -> tuple[FieldSource | None, float]:
    """Verify that an ISO date matches a real date expression present in the document."""
    date_candidates_re = re.compile(
        r"\b(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|"
        r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}|"
        r"\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4})"
        # Thermal-receipt OCR often glues the time onto the date ("18/01/201817:09:21").
        r"(?:\b|(?=\d{1,2}:\d{2}))",
        re.IGNORECASE,
    )
    for page in pages:
        if page.status != "ok":
            continue
        for ln in page.text.splitlines():
            for m in date_candidates_re.finditer(ln):
                raw_d = m.group(0)
                # Accept locale-consistent parse; also verify against explicit dayfirst/monthfirst
                parsed_ctx = parse_date_iso(raw_d, context_text=full_text)
                parsed_dmy = parse_date_iso(raw_d, dayfirst=True)
                parsed_mdy = parse_date_iso(raw_d, dayfirst=False)
                if target in (parsed_ctx, parsed_dmy, parsed_mdy):
                    norm_match = normalize_text(raw_d)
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
                elif needle.upper() in {"RM", "RM."}:
                    if re.search(r"\(\s*RM\.?\s*\)|(?<![A-Za-z])RM\.?(?=\s|\d|\)|:|$)", wb.text, re.IGNORECASE):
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
                if len(needle) == 1 and needle in ln:
                    return (
                        FieldSource(page=page.page_number, bbox=None, snippet=ln.strip()[:240]),
                        page.ocr_confidence or 0.93,
                    )
                if needle.upper() in {"RM", "RM."} and re.search(
                    r"\(\s*RM\.?\s*\)|(?<![A-Za-z])RM\.?(?=\s|\d|\)|:|$)", ln, re.IGNORECASE
                ):
                    return (
                        FieldSource(page=page.page_number, bbox=None, snippet=ln.strip()[:240]),
                        page.ocr_confidence or 0.93,
                    )
                if len(needle) > 1 and re.search(rf"\b{re.escape(needle.upper())}\b", ln_up):
                    return (
                        FieldSource(page=page.page_number, bbox=None, snippet=ln.strip()[:240]),
                        page.ocr_confidence or 0.93,
                    )
    return None, 0.0


_STRUCTURED_LABEL_PREFIX_RE = re.compile(
    r"^\s*(?:from|supplier|vendor|seller|merchant|company|bill\s*to|billed\s*to|sold\s*to|"
    r"ship\s*to|customer|client|buyer|account\s*holder|invoice\s*(?:no\.?|number|#|date)|"
    r"inv\.?\s*(?:no\.?|#)|receipt\s*(?:no\.?|#)|doc\s*no|ref(?:erence)?\s*(?:code|/)|"
    r"date|dated|issue\s*date|txn\s*date|subtotal|sub\s*-\s*total|tax|vat|gst|"
    r"total|grand\s*total|amount\s*due|balance\s*due|currency|curr\.?)\s*[:#\-]",
    re.IGNORECASE,
)

_PROSE_FUNCTION_WORDS = {
    "the",
    "and",
    "that",
    "which",
    "where",
    "with",
    "into",
    "from",
    "this",
    "for",
    "are",
    "will",
    "should",
    "must",
    "without",
    "including",
    "between",
    "through",
    "manually",
    "automatically",
    "employees",
    "extract",
    "verify",
    "enter",
    "information",
}


def _is_prose_snippet(snippet: str | None) -> bool:
    """Detect when a grounded snippet is a narrative prose sentence rather than a header/label/table line."""
    if not snippet:
        return False
    s = snippet.strip()
    words = s.split()
    if len(words) <= 6:
        return False
    if _STRUCTURED_LABEL_PREFIX_RE.match(s) and len(words) <= 12:
        return False
    # Tabular / monetary lines (e.g. line items or summary rows) are structured, not prose
    if re.search(r"\b\d[\d,]*[.,]\d{2}\b", s) and len(words) <= 14:
        return False
    lower_words = [w.strip(".,;:()[]{}\"'").lower() for w in words]
    fn_hits = sum(1 for w in lower_words if w in _PROSE_FUNCTION_WORDS)
    if len(words) >= 10 and not _STRUCTURED_LABEL_PREFIX_RE.match(s):
        return True
    if fn_hits >= 3 and not _STRUCTURED_LABEL_PREFIX_RE.match(s):
        return True
    return False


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

    prose_fallback: tuple[FieldSource, float] | None = None

    for page in pages:
        if page.status != "ok":
            continue

        # 1. Exact normalised substring match on a line — prefer non-prose / structured lines first
        for ln in page.text.splitlines():
            ln_norm = normalize_text(ln)
            if not ln_norm:
                continue
            if norm_target in ln_norm or (len(compact_target) >= 4 and compact_target in ln_norm.replace(" ", "")):
                matched_boxes = _locate_boxes_for_tokens(page.words, target_tokens, compact_target)
                bbox = _union_bbox(matched_boxes)
                conf = _mean_ocr_conf(matched_boxes, page.ocr_confidence or 0.95)
                src = FieldSource(page=page.page_number, bbox=bbox, snippet=ln.strip()[:240])
                if not _is_prose_snippet(src.snippet):
                    return src, conf
                if prose_fallback is None:
                    prose_fallback = (src, conf)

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
                src = FieldSource(page=page.page_number, bbox=bbox, snippet=best_line[:240])
                conf = ocr_c * (best_score / 100.0)
                if not _is_prose_snippet(src.snippet):
                    return src, conf
                if prose_fallback is None:
                    prose_fallback = (src, conf)

    if prose_fallback is not None:
        return prose_fallback

    return None, 0.0


def _locate_boxes_for_tokens(
    words: list[WordBox],
    target_tokens: list[str],
    compact_target: str,
) -> list[WordBox]:
    if not words:
        return []
    n = len(target_tokens)
    norm_words = [normalize_text(wb.text) for wb in words]

    # 1. Exact full target contained inside a single WordBox (e.g. invoice numbers)
    for wb in words:
        wb_compact = normalize_text(wb.text).replace(" ", "")
        if compact_target and compact_target in wb_compact:
            return [wb]

    # 2. Exact contiguous multi-token window (e.g. "Crescent Traders Ltd.")
    if n > 0:
        for i in range(len(words) - n + 1):
            window = norm_words[i : i + n]
            if window == target_tokens:
                return words[i : i + n]

        # 3. Same-line best token coverage (prefers the line matching the most target tokens)
        best_line_boxes: list[WordBox] = []
        best_score = 0
        target_set = set(target_tokens)
        for wb, nw in zip(words, norm_words, strict=False):
            if not nw or nw not in target_set:
                continue
            y0 = wb.bbox[1]
            line_hits = [
                w
                for w, w_norm in zip(words, norm_words, strict=False)
                if abs(w.bbox[1] - y0) <= 0.025 and w_norm in target_set
            ]
            unique_matched = len({normalize_text(w.text) for w in line_hits})
            if unique_matched > best_score:
                best_score = unique_matched
                best_line_boxes = line_hits[: max(1, n + 1)]
        if best_line_boxes:
            return best_line_boxes

    # 4. Last-resort single-token partial match
    if n <= 1:
        for wb in words:
            wb_compact = normalize_text(wb.text).replace(" ", "")
            if compact_target and len(wb_compact) >= 4 and wb_compact in compact_target:
                return [wb]
    return []


def ground_extraction(
    result: InvoiceExtractionResult,
    pages: list[ParsedPage],
    method_agreement: dict[str, bool] | None = None,
) -> InvoiceExtractionResult:
    """Enforce ProofDesk's zero-hallucination grounding gate on every field and line item."""
    agreement = method_agreement or {}
    full_text = "\n".join(p.text for p in pages if p.status == "ok" and p.text)

    def _calibrate_confidence(
        base_ocr: float,
        agreed: bool,
        field_method: str,
        is_ambig: bool,
        prose_only: bool = False,
    ) -> float:
        score = max(0.0, min(1.0, base_ocr))
        if agreed and field_method == "both":
            score = min(0.99, score * 0.55 + 0.44)
        elif field_method == "llm":
            score = min(0.95, score * 0.93)
        elif field_method == "rule":
            score = min(0.94, score * 0.92)
        if is_ambig:
            score = min(score, 0.72)
        if prose_only:
            # A value that only appeared inside narrative prose must never show high confidence
            score = min(score, 0.45)
        return round(score, 4)

    def _verify_scalar(name: str, field: ExtractedField) -> ExtractedField:
        if field.value is None:
            return field

        if field.method == "spreadsheet" and field.source and field.source.cell_ref:
            return field

        src: FieldSource | None = None
        ground_conf = 0.0

        if isinstance(field.value, Decimal):
            src, ground_conf = _ground_decimal_value(field.value, pages)
        elif isinstance(field.value, date):
            src, ground_conf = _ground_date_value(field.value, pages, full_text)
        elif name == "currency":
            src, ground_conf = _ground_currency_value(str(field.value), pages)
        else:
            thresh = 94.0 if name == "invoice_number" else 86.0
            src, ground_conf = _ground_string_value(str(field.value), pages, fuzzy_threshold=thresh)

        if src is None:
            return ExtractedField(
                value=None,
                confidence=0.0,
                source=None,
                method=field.method,
                ungrounded_reason=(
                    f"Rejected ungrounded {name} value '{field.value}': "
                    "not found as a standalone match in source document text"
                ),
            )

        prose_only = _is_prose_snippet(src.snippet)
        calibrated = _calibrate_confidence(
            base_ocr=ground_conf,
            agreed=agreement.get(name, False),
            field_method=field.method,
            is_ambig=field.currency_ambiguous,
            prose_only=prose_only,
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

        amt_src, amt_conf = _ground_decimal_value(item.amount, pages) if item.amount is not None else (None, 0.0)
        desc_src, desc_conf = (
            _ground_string_value(item.description, pages, fuzzy_threshold=82.0) if item.description else (None, 0.0)
        )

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
        document_type=result.document_type,
        document_type_confidence=result.document_type_confidence,
        document_type_signals=result.document_type_signals,
    )
