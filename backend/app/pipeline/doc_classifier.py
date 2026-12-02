"""Pre-extraction document-type classifier (invoice | receipt | other).

Prevents non-financial prose documents (specifications, letters, CVs, blank forms) from
producing fabricated or prose-scraped invoice fields.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from app.pipeline.normalizers import parse_date_iso
from app.pipeline.types import ParsedPage

DocumentType = Literal["invoice", "receipt", "other"]


@dataclass(frozen=True)
class DocumentClassification:
    """Result of deterministic pre-extraction document-type scoring."""

    document_type: DocumentType
    score: float
    confidence: float
    signals: list[str] = field(default_factory=list)


# Two-decimal monetary tokens or currency-prefixed numbers (excludes version strings like "Task 1.3")
_MONEY_DECIMAL_RE = re.compile(
    r"(?:(?:US\$|CA\$|A\$|HK\$|S\$|RM\.?|USD|EUR|GBP|CAD|AUD|MYR|BDT|[€£$৳₹¥])\s*\d[\d,]*(?:[.,]\d{1,2})?|"
    r"(?<![A-Za-z0-9.])\d{1,3}(?:,\d{3})*\.\d{2}(?![%A-Za-z0-9.])|"
    r"(?<![A-Za-z0-9.])\d{1,3}(?:\.\d{3})*,\d{2}(?![%A-Za-z0-9.])|"
    r"(?<![A-Za-z0-9.])\d+\.\d{2}(?![%A-Za-z0-9.]))",
    re.IGNORECASE,
)

# Standalone / header-line invoice or receipt title keywords (short lines, not prose paragraphs)
_INVOICE_TITLE_RE = re.compile(
    r"\b(?:tax\s*invoice|simplified\s*tax\s*invoice|commercial\s*invoice|proforma\s*invoice|"
    r"invoice|billing\s*statement|statement\s*of\s*account|credit\s*note|debit\s*note|"
    r"bill\s*to|billed\s*to|sold\s*to|remit\s*to)\b",
    re.IGNORECASE,
)
_RECEIPT_TITLE_RE = re.compile(
    r"\b(?:official\s*receipt|sales\s*receipt|cash\s*receipt|receipt|cash\s*bill|"
    r"pos\b|cashier\s*:|change\s*(?:\([a-z]{2,4}\))?\s*[:\-]|gst\s*summary|"
    r"goods\s*sold\s*are\s*not\s*returnable|thank\s*you\s*(?:for\s*(?:shopping|your\s*purchase))?)\b",
    re.IGNORECASE,
)

# Explicit total / subtotal / payable / cash label paired with an actual number on the same line
_TOTAL_WITH_NUMBER_RE = re.compile(
    r"(?:grand\s*total|total\s*due|amount\s*due|balance\s*due|invoice\s*total|total\s*payable|"
    r"net\s*payable|settlement\s*balance|total\s*incl\.?\s*(?:gst|vat|tax)|"
    r"total\s*excl\.?\s*(?:gst|vat|tax)|sub\s*[-]?\s*total|net\s*amount|charges\s*before\s*tax|"
    r"total\s*\([A-Z]{2,4}\)|^\s*total\b|\btotal\s*[:\-]|^\s*cash\s*[:\-]|"
    r"total\s*(?:gst|vat|tax)|sales\s*tax|statutory\s*levy)"
    r"[^\n\r\d]{0,28}(?:[€£$৳₹¥]|RM\.?|USD|EUR|GBP|MYR|BDT|CAD|AUD)?\s*\d[\d,.]*",
    re.IGNORECASE,
)

# Explicit invoice / receipt / doc number WITH digits
_DOC_NUMBER_RE = re.compile(
    r"(?:invoice\s*(?:number|no\.?|#)|inv\.?\s*(?:number|no\.?|#)|"
    r"receipt\s*(?:number|no\.?|#)|recelpt\s*#|bill\s*(?:number|no\.?|#)|"
    r"doc(?:ument)?\s*(?:number|no\.?|#|ref\.?)|reference\s*/\s*folio|ref\s*code)\s*[:#\-]?\s*"
    r"(?=[A-Z0-9\-/_.]{3,32}\b)[A-Z0-9\-/_.]*\d[A-Z0-9\-/_.]*",
    re.IGNORECASE,
)
_PREFIXED_INV_CODE_RE = re.compile(
    r"\b(?:INV|BILL|RCPT|REC|DOC|REF|PEGIV)[-/]\d{3,12}(?:[-/]\d{1,6})?\b",
    re.IGNORECASE,
)

# Date near header
_DATE_TOKEN_RE = re.compile(
    r"\b(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}|"
    r"\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4})\b",
    re.IGNORECASE,
)
_DATE_LABEL_RE = re.compile(
    r"\b(?:invoice\s*date|issue\s*date|bill\s*date|receipt\s*date|txn\s*date|booked\s*on|"
    r"dated|issued|date)\s*[:.\-]",
    re.IGNORECASE,
)

# Line-item table header or priced row
_TABLE_HEADER_RE = re.compile(
    r"(?:description|item|service|product|particulars).{0,50}"
    r"(?:qty|quantity|hours|units|rate|unit\s*price|unit\s*cost|price|amount|amt|total|ext\.)",
    re.IGNORECASE,
)
_PRICED_ROW_RE = re.compile(
    r"^[A-Za-z][A-Za-z0-9\s\-/,().#&]{2,70}\s+(?:\d+(?:[.,]\d+)?\s*(?:x\s*)?)?"
    r"(?:[€£$৳₹¥]|RM\.?|USD|EUR|GBP|MYR|BDT|CAD|AUD)?\s*\d[\d,]*[.,]\d{2}\s*$",
    re.IGNORECASE,
)

# Currency + number or tax rate cue
_CURRENCY_WITH_NUM_RE = re.compile(
    r"(?:(?:US\$|CA\$|A\$|RM\.?|USD|EUR|GBP|MYR|BDT|CAD|AUD|[€£$৳₹¥])\s*\d[\d,.]*|"
    r"\(\s*(?:RM|USD|EUR|GBP|MYR|BDT|CAD)\s*\)|"
    r"\b(?:gst|vat|sst)\s*(?:id|no|reg|@\s*\d))",
    re.IGNORECASE,
)

# Structured party label with a real value on a short header line
_STRUCTURED_PARTY_LABEL_RE = re.compile(
    r"^\s*(?:from|supplier|vendor|seller|merchant|bill\s*to|billed\s*to|sold\s*to|ship\s*to|"
    r"customer|client|buyer|account\s*holder)\s*[:\-]\s*\S+",
    re.IGNORECASE,
)

# Non-invoice cues (CVs, letters, task specifications, blank forms)
_NON_INVOICE_CUES_RE = re.compile(
    r"\b(?:curriculum\s*vitae|resume|work\s*experience|professional\s*summary|education|"
    r"dear\s+(?:sir|madam|mr|ms|mrs|dr|team|hiring)|sincerely\s*,|best\s*regards\s*,|"
    r"submission\s*deadline|assignment|deliverables|technology\s*requirements|"
    r"applicant\s*signature|please\s*fill\s*(?:out|in)|blank\s*form)\b",
    re.IGNORECASE,
)

_BLANK_PLACEHOLDER_LINE_RE = re.compile(r"_{4,}|\.{6,}|\[\s*\]")


def _is_short_structured_line(line: str) -> bool:
    """True when a line looks like a header/metadata/receipt line rather than a prose paragraph."""
    stripped = line.strip()
    if not stripped or len(stripped) > 95:
        return False
    words = stripped.split()
    if len(words) > 10:
        return False
    # Reject lines that look like mid-paragraph sentences (multiple lowercase function words)
    lower_words = [w.strip(".,;:()").lower() for w in words]
    prose_fn = {
        "the",
        "that",
        "which",
        "where",
        "with",
        "into",
        "should",
        "must",
        "without",
        "including",
        "between",
        "through",
        "manually",
        "automatically",
        "employees",
        "candidate",
        "candidates",
        "system",
    }
    if sum(1 for w in lower_words if w in prose_fn) >= 2:
        return False
    return True


def classify_document_type(pages: list[ParsedPage]) -> DocumentClassification:
    """Classify a parsed page group as 'invoice', 'receipt', or 'other' before extraction."""
    ok_pages = [p for p in pages if p.status == "ok" and p.text and p.text.strip()]
    if not ok_pages:
        return DocumentClassification(
            document_type="other",
            score=0.0,
            confidence=0.95,
            signals=["empty_text"],
        )

    all_lines: list[str] = []
    for p in ok_pages:
        for ln in p.text.splitlines():
            s = ln.strip()
            if s:
                all_lines.append(s)

    if not all_lines:
        return DocumentClassification(
            document_type="other",
            score=0.0,
            confidence=0.95,
            signals=["empty_lines"],
        )

    full_text = "\n".join(all_lines)
    signals: list[str] = []
    score = 0.0
    receipt_bias = 0.0
    invoice_bias = 0.0

    # 1. Count genuine monetary amounts (two-decimal or currency-prefixed)
    money_matches = _MONEY_DECIMAL_RE.findall(full_text)
    money_count = len(money_matches)
    if money_count >= 3:
        score += 2.5
        signals.append(f"monetary_amounts:{money_count}")
    elif money_count >= 1:
        score += 1.5
        signals.append(f"monetary_amounts:{money_count}")

    # 2. Total / payable / subtotal / cash label paired with a number (strongest financial anchor)
    has_total_with_num = False
    for ln in all_lines:
        if _TOTAL_WITH_NUMBER_RE.search(ln) and not _BLANK_PLACEHOLDER_LINE_RE.search(ln):
            has_total_with_num = True
            break
    # Also check adjacent-line label + amount (common in multi-column OCR / receipts)
    if not has_total_with_num:
        total_label_only = re.compile(
            r"^\s*(?:grand\s*total|total\s*due|amount\s*due|balance\s*due|invoice\s*total|"
            r"total\s*payable|total\s*incl\.?\s*(?:gst|vat|tax)|sub\s*[-]?\s*total|total\s*(?:\([A-Z]{2,4}\))?)\s*[:\-]?\s*$",
            re.IGNORECASE,
        )
        for idx, ln in enumerate(all_lines[:-1]):
            if total_label_only.match(ln) and _MONEY_DECIMAL_RE.search(all_lines[idx + 1]):
                has_total_with_num = True
                break
    if has_total_with_num:
        score += 3.0
        signals.append("total_label_with_amount")

    # 3. Header / title keywords on short structured lines (ignores prose mentions like "including invoices, receipts")
    has_inv_title = False
    has_rcpt_title = False
    for ln in all_lines[:40]:
        if not _is_short_structured_line(ln):
            continue
        if _INVOICE_TITLE_RE.search(ln):
            has_inv_title = True
            invoice_bias += 1.0
        if _RECEIPT_TITLE_RE.search(ln):
            has_rcpt_title = True
            receipt_bias += 1.2
    if has_inv_title or has_rcpt_title:
        score += 1.5
        signals.append("header_invoice_or_receipt_keyword")

    # 4. Invoice / receipt number with digits
    has_doc_num = bool(_DOC_NUMBER_RE.search(full_text) or _PREFIXED_INV_CODE_RE.search(full_text))
    if has_doc_num:
        score += 1.5
        invoice_bias += 0.5
        signals.append("document_number")

    # 5. Date near header (top 30 lines or next to a date label)
    has_header_date = False
    for idx, ln in enumerate(all_lines[:35]):
        if idx < 25 or _DATE_LABEL_RE.search(ln):
            m = _DATE_TOKEN_RE.search(ln)
            if m and parse_date_iso(m.group(0), context_text=full_text) is not None:
                has_header_date = True
                break
    if has_header_date:
        score += 0.8
        signals.append("header_date")

    # 6. Line-item table header or priced item rows
    has_table_header = any(_TABLE_HEADER_RE.search(ln) and len(ln) <= 110 for ln in all_lines)
    priced_rows = sum(1 for ln in all_lines if _PRICED_ROW_RE.match(ln))
    if has_table_header:
        score += 1.5
        signals.append("line_item_table_header")
    elif priced_rows >= 1:
        score += 1.2
        signals.append(f"priced_line_rows:{priced_rows}")

    # 7. Currency + amount or tax-ID/rate signals
    has_curr_or_tax = bool(_CURRENCY_WITH_NUM_RE.search(full_text))
    if has_curr_or_tax:
        score += 1.0
        signals.append("currency_or_tax_marker")

    # 8. Structured party labels on short lines (not blank underscores)
    party_label_hits = sum(
        1
        for ln in all_lines[:35]
        if _STRUCTURED_PARTY_LABEL_RE.match(ln)
        and _is_short_structured_line(ln)
        and not _BLANK_PLACEHOLDER_LINE_RE.search(ln)
    )
    if party_label_hits >= 1:
        score += 0.8
        signals.append(f"structured_party_labels:{party_label_hits}")

    # 9. Non-invoice / prose-heavy document checks
    long_prose_lines = sum(
        1 for ln in all_lines if len(ln.split()) >= 11 and not _MONEY_DECIMAL_RE.search(ln)
    )
    prose_ratio = long_prose_lines / max(1, len(all_lines))
    non_invoice_cue_hits = len(_NON_INVOICE_CUES_RE.findall(full_text))
    blank_lines = sum(1 for ln in all_lines if _BLANK_PLACEHOLDER_LINE_RE.search(ln))

    # Hard financial anchor requirement: a doc with ZERO prices, ZERO total-with-amount,
    # ZERO invoice/receipt number, and ZERO priced line items cannot be an invoice or receipt.
    has_financial_anchor = (
        money_count >= 1 or has_total_with_num or has_doc_num or priced_rows >= 1
    )

    if non_invoice_cue_hits >= 2 and not has_total_with_num:
        score -= 2.5
        signals.append(f"non_invoice_cues:{non_invoice_cue_hits}")
    elif non_invoice_cue_hits >= 1 and money_count == 0:
        score -= 1.5
        signals.append(f"non_invoice_cues:{non_invoice_cue_hits}")

    if prose_ratio >= 0.40 and not has_total_with_num and priced_rows == 0:
        score -= 2.0
        signals.append(f"prose_heavy:{prose_ratio:.2f}")

    if blank_lines >= 2 and money_count == 0 and not has_total_with_num:
        score -= 2.0
        signals.append(f"blank_form_placeholders:{blank_lines}")

    # Final decision
    if not has_financial_anchor or score < 3.0:
        conf = min(0.98, max(0.75, 0.95 - max(0.0, score) * 0.06))
        return DocumentClassification(
            document_type="other",
            score=round(score, 2),
            confidence=round(conf, 4),
            signals=signals or ["no_invoice_signals"],
        )

    # Distinguish receipt vs invoice
    if receipt_bias > invoice_bias and has_rcpt_title:
        doc_type: DocumentType = "receipt"
    else:
        doc_type = "invoice"

    conf = min(0.99, max(0.65, 0.55 + score * 0.05))
    return DocumentClassification(
        document_type=doc_type,
        score=round(score, 2),
        confidence=round(conf, 4),
        signals=signals,
    )
