"""Layer 1 deterministic rule & layout extractor (works 100% offline with zero API keys)."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from app.pipeline.normalizers import (
    ISO_CURRENCIES,
    normalize_currency,
    parse_date_iso,
    parse_decimal,
)
from app.pipeline.types import (
    ExtractedField,
    ExtractedLineItem,
    FieldSource,
    InvoiceExtractionResult,
    ParsedPage,
    StructuredSpreadsheetInvoice,
)

# Regex patterns engineered to work across diverse PDFs and noisy OCR scans
_INV_NO_PATTERNS = (
    re.compile(
        r"(?:invoice\s*(?:number|no\.?|#)|inv\.?\s*(?:number|no\.?|#)|"
        r"bill\s*(?:number|no\.?|#)|receipt\s*(?:number|no\.?|#)|"
        r"document\s*(?:number|no\.?|#)|doc\s*ref\.?)\s*[:#\-]?\s*([A-Z0-9][A-Z0-9\-/_.]{2,32})",
        re.IGNORECASE,
    ),
    re.compile(r"\b((?:INV|BILL|RCPT|REC|DOC|PEGIV)[-/]?\d{3,12}(?:[-/]\d{1,6})?)\b", re.IGNORECASE),
)

_INV_NO_STOPWORDS = {
    "DATE",
    "TOTAL",
    "DUE",
    "NUMBER",
    "AMOUNT",
    "PAGE",
    "SUBTOTAL",
    "TAX",
    "VAT",
    "GST",
    "CURRENCY",
    "SUMMARY",
    "DETAILS",
    "TO",
    "FROM",
    "BILL",
    "INVOICE",
}

_INV_DATE_PATTERNS = (
    re.compile(
        r"(?:invoice\s*date|date\s*of\s*issue|issue\s*date|bill\s*date|issued(?:\s*on)?|"
        r"posting\s*date|receipt\s*date|dated)\s*[:\-]?\s*"
        r"([A-Za-z0-9,./\-\s]{6,26})",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?<!due\s)(?<!payment\s)\bdate\s*[:\-]\s*([A-Za-z0-9,./\-\s]{6,26})",
        re.IGNORECASE,
    ),
)

_SUPPLIER_LABELS = re.compile(
    r"^(?:from|supplier|vendor|seller|issued\s*by|remit\s*to|merchant|company)\s*[:\-]\s*(.*)$",
    re.IGNORECASE,
)
_CUSTOMER_LABELS = re.compile(
    r"^(?:bill\s*to|billed\s*to|sold\s*to|customer|client|buyer|ship\s*to|to|invoice\s*to)"
    r"\s*[:\-]\s*(.*)$",
    re.IGNORECASE,
)

# Strictly single-token monetary matcher (no whitespace inside digits, never captures percentages!)
_AMOUNT_TOKEN = (
    r"([(\-]?(?:(?:US\$|CA\$|A\$|C\$|HK\$|S\$|NZ\$|RM\.?|TK\.?|RS\.?|[A-Z]{3}\s+|[€£$৳₹¥])\s*)?"
    r"(?:\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)\)?)(?![%A-Za-z0-9/\-])"
)

_SUBTOTAL_RE = re.compile(
    rf"(?:sub\s*[-]?\s*total|net\s*amount|net\s*total|taxable\s*amount|amount\s*before\s*tax|"
    rf"total\s*exclude\s*gst|total\s*excl\.?\s*(?:gst|vat|tax))"
    rf"(?:\s*\([A-Za-z]{{2,5}}\))?[^\d(\-€£$৳₹¥]{{0,18}}{_AMOUNT_TOKEN}",
    re.IGNORECASE,
)
_TAX_RE = re.compile(
    rf"(?:^|\b)(?:sales\s*tax|sales\s*levy|total\s*tax|total\s*gst|tax|vat|gst)"
    rf"(?:\s*\([^)]*\)|\s*@?\s*\d+(?:\.\d+)?%)?\s*[:\-]?\s*{_AMOUNT_TOKEN}",
    re.IGNORECASE,
)
_TOTAL_RE = re.compile(
    rf"(?:grand\s*total|total\s*due|amount\s*due|balance\s*due|invoice\s*total|"
    rf"total\s*payable|net\s*payable|total\s*inclusive\s*gst|total\s*incl\.?\s*(?:gst|vat|tax)|"
    rf"total\s*\([A-Z]{{2,4}}\)|^total\b|\btotal\s*[:\-])"
    rf"(?!\s*(?:gst|vat|tax)\s*@)[^\d(\-€£$৳₹¥]{{0,24}}{_AMOUNT_TOKEN}",
    re.IGNORECASE,
)
_CURRENCY_LABEL_RE = re.compile(
    r"(?:currency|curr\.?|ccy)\s*[:\-]?\s*([A-Z]{3}|US\$|CA\$|A\$|RM\.?|[€£$৳₹¥])",
    re.IGNORECASE,
)

_TABLE_HEADER_RE = re.compile(
    r"(?:description|item|service|product|particulars).*(?:qty|quantity|hours|units|"
    r"rate|unit\s*price|price|amount|total|ext\.)",
    re.IGNORECASE,
)
_TABLE_STOP_RE = re.compile(
    r"^\s*(?:sub\s*[-]?\s*total|tax|vat|gst|sales\s*tax|sales\s*levy|grand\s*total|total\s*due|"
    r"amount\s*due|balance\s*due|invoice\s*total|net\s*amount|net\s*payable|total\s*[:\-]|"
    r"notes\s*:|payment\s*terms|bank\s*details|thank\s*you)",
    re.IGNORECASE,
)
_LINE_ROW_FULL_RE = re.compile(
    r"^(?P<desc>.+?)\s+(?P<qty>\d+(?:[.,]\d+)?)(?:\s+x\s*|\s*x\s+|\s+)"
    r"(?P<c1>[€£$৳₹¥]|RM\.?|USD|EUR|GBP|BDT|MYR|CAD|AUD)?\s*(?P<up>\d[\d,.]*)"
    r"(?:\s*=\s*|\s+)(?P<c2>[€£$৳₹¥]|RM\.?|USD|EUR|GBP|BDT|MYR|CAD|AUD)?\s*(?P<amt>\d[\d,.]*)\s*$",
    re.IGNORECASE,
)
_LINE_ROW_SIMPLE_RE = re.compile(
    r"^(?P<desc>[A-Za-z][A-Za-z0-9\s\-/,().#&]{2,90}?)\s+"
    r"(?P<c2>[€£$৳₹¥]|RM\.?|USD|EUR|GBP|BDT|MYR|CAD|AUD)?\s*(?P<amt>\d[\d,]*[.,]\d{2})\s*$",
    re.IGNORECASE,
)

_HEADER_SKIP_RE = re.compile(
    r"^(?:\*+|invoice|tax\s*invoice|receipt|credit\s*note|statement|bill|cash\s*bill|"
    r"copy|original|duplicate|paid|page\s+\d|date|due\s*date|invoice\s*(?:#|no)|inv-|www\.|http|"
    r"tel\b|phone\b|fax\b|email\b|vat\b|gst\b|tin\b|abn\b|roc\b|reg\.?\s*no|co\.?\s*no|"
    r"lot\s+\d|no\.?\s*\d|jalan\b|jln\b|street\b|road\b)",
    re.IGNORECASE,
)

_COMPANY_SUFFIX_RE = re.compile(
    r"\b(?:sdn\.?\s*bhd\.?|bhd\.?|ltd\.?|limited|inc\.?|corp\.?|corporation|llc|llp|"
    r"gmbh|pte\.?\s*ltd\.?|pty\.?\s*ltd\.?|enterprise|enterprises|trading|marketing|"
    r"co\.|group|systems|solutions|services|perniagaan|syarikat|restaurant|mart|"
    r"pharmacy|stationery|industries|holdings|supply|logistics|packaging|hardware|"
    r"devices|foods|retail|clinic|bakery|supermarket|store)\b",
    re.IGNORECASE,
)

_PARTY_FIELD_LIST_VOCAB = {
    "name",
    "subtotal",
    "tax",
    "total",
    "vat",
    "gst",
    "date",
    "number",
    "currency",
    "amount",
    "price",
    "quantity",
    "qty",
    "description",
    "items",
    "item",
    "line",
    "invoice",
    "receipt",
    "supplier",
    "customer",
    "vendor",
    "client",
    "buyer",
    "seller",
}

_PARTY_BANNED_SINGLE_WORDS = {
    "invoice",
    "receipt",
    "document",
    "summary",
    "details",
    "notes",
    "description",
    "scenario",
    "assignment",
    "deliverables",
    "requirements",
    "task",
    "project",
    "extract",
    "extracted",
    "return",
    "build",
    "design",
    "implement",
    "submit",
    "please",
    "verify",
    "handle",
    "process",
    "create",
    "update",
    "delete",
    "review",
    "check",
    "evaluate",
    "write",
    "total",
    "subtotal",
    "tax",
    "amount",
    "date",
    "name",
    "page",
    "copy",
    "draft",
    "paid",
    "cash",
    "card",
    "user",
    "admin",
    "cashier",
    "from",
    "to",
    "bill",
    "supplier",
    "customer",
    "vendor",
    "client",
    "buyer",
    "none",
    "null",
    "unknown",
    "n/a",
}

_PARTY_PROSE_STOPWORDS = {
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
    "using",
    "manually",
    "automatically",
    "extract",
    "validate",
    "implement",
    "please",
    "verify",
    "enter",
    "information",
    "internal",
    "systems",
    "employees",
    "candidate",
    "candidates",
}


def _is_prose_sentence_line(line: str) -> bool:
    """Return True if a line looks like body prose rather than a header/label/address line."""
    stripped = line.strip()
    words = stripped.split()
    if len(words) >= 12:
        return True
    lower_words = [w.strip(".,;:()[]{}\"'").lower() for w in words]
    prose_hits = sum(1 for w in lower_words if w in _PARTY_PROSE_STOPWORDS)
    if prose_hits >= 2 and not _COMPANY_SUFFIX_RE.search(stripped):
        return True
    # Comma-separated list of schema/field words (e.g. "supplier name, customer name, subtotal, tax, total")
    if stripped.count(",") >= 2:
        field_hits = sum(1 for w in lower_words if w in _PARTY_FIELD_LIST_VOCAB)
        if field_hits >= 3:
            return True
    return False


def _clean_party_name(raw: str) -> str | None:
    text = raw.strip(" :-\t|,*#")
    if not text or len(text) < 3:
        return None
    text = re.split(
        r"\s{2,}|\b(?:invoice\s*(?:no|#|number|date)|due\s*date|date\s*:|bill\s*to\s*:|po\s*#|roc\s*no|reg\.?\s*no|gst\s*(?:id|no))\b",
        text,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip(" :-\t|,*#")
    if not text or len(text) < 3:
        return None

    # Reject purely numeric / code-like junk such as "102038", "538358-H", "(65351-M)", or OCR noise
    alpha_count = sum(ch.isalpha() for ch in text)
    digit_count = sum(ch.isdigit() for ch in text)
    non_space = sum(not ch.isspace() for ch in text)
    if alpha_count < 3 or (alpha_count / max(1, non_space)) < 0.50:
        return None
    if digit_count > alpha_count:
        return None
    # Reject single garbled mixed-case OCR artifact words (e.g. "BEocoy") with no spaces
    if " " not in text and len(text) <= 8 and any(c.isupper() for c in text[1:]) and any(c.islower() for c in text):
        return None

    if _HEADER_SKIP_RE.match(text):
        return None

    lowered = text.lower()
    if lowered in {"invoice", "tax invoice", "receipt", "bill to", "from", "supplier", "customer", "copy"}:
        return None

    tokens = [t.strip(".,;:()[]{}\"'") for t in text.split() if t.strip(".,;:()[]{}\"'")]
    if not tokens:
        return None
    lower_tokens = [t.lower() for t in tokens]

    # Reject all-lowercase strings (e.g. "name, subtotal, tax, total" or prose fragments)
    if text == lowered and not _COMPANY_SUFFIX_RE.search(text):
        return None

    # Reject comma lists of schema/field names (e.g. "name, subtotal, tax, total")
    if text.count(",") >= 2 and sum(1 for t in lower_tokens if t in _PARTY_FIELD_LIST_VOCAB) >= 2:
        return None
    if len(tokens) >= 2 and all(t in _PARTY_FIELD_LIST_VOCAB for t in lower_tokens):
        return None

    # Reject banned common single words / imperative verbs (e.g. "Extract", "Return", "Task")
    if len(tokens) == 1:
        tok = lower_tokens[0]
        if tok in _PARTY_BANNED_SINGLE_WORDS or tok in _PARTY_FIELD_LIST_VOCAB:
            return None
        # Reject lowercase single words completely
        if tokens[0][0].islower():
            return None

    # Reject paragraph/prose sentences masquerading as a party name
    if len(tokens) > 8 and not _COMPANY_SUFFIX_RE.search(text):
        return None
    prose_hits = sum(1 for t in lower_tokens if t in _PARTY_PROSE_STOPWORDS)
    if prose_hits >= 2 and not _COMPANY_SUFFIX_RE.search(text):
        return None
    if lower_tokens[0] in {"extract", "return", "build", "design", "implement", "write", "submit", "please", "verify"}:
        return None

    return text[:180]


def _extract_invoice_number(lines: list[tuple[int, str]]) -> tuple[str | None, int | None, str | None]:
    for pat in _INV_NO_PATTERNS:
        for page_num, line in lines:
            m = pat.search(line)
            if not m:
                continue
            cand = m.group(1).strip(" .,:;#")
            if cand.upper() in _INV_NO_STOPWORDS:
                continue
            if len(cand) >= 3 and any(ch.isdigit() for ch in cand):
                return cand, page_num, line.strip()
    return None, None, None


def _extract_invoice_date(
    lines: list[tuple[int, str]],
    full_text: str,
) -> tuple[Any, int | None, str | None]:
    for pat in _INV_DATE_PATTERNS:
        for page_num, line in lines:
            if re.search(r"\bdue\s*date\b", line, re.IGNORECASE) and not re.search(
                r"\binvoice\s*date\b|\bissue\s*date\b|\bposting\s*date\b", line, re.IGNORECASE
            ):
                continue
            m = pat.search(line)
            if not m:
                continue
            raw_cand = re.split(
                r"\s{2,}|\b(?:due|inv|invoice|po|ref|total|currency|cashier|time)\b",
                m.group(1),
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0]
            parsed = parse_date_iso(raw_cand, context_text=full_text)
            if parsed is not None:
                return parsed, page_num, line.strip()

    # Fallback: first parseable date in top 25 lines (excluding due date lines)
    date_fallback_re = re.compile(
        r"\b(\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|"
        r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}|"
        r"\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4})\b",
        re.IGNORECASE,
    )
    for page_num, line in lines[:25]:
        if re.search(r"\bdue\b", line, re.IGNORECASE):
            continue
        m_iso = date_fallback_re.search(line)
        if m_iso:
            parsed = parse_date_iso(m_iso.group(1), context_text=full_text)
            if parsed is not None:
                return parsed, page_num, line.strip()
    return None, None, None


def _extract_parties(
    lines: list[tuple[int, str]],
) -> tuple[tuple[str | None, int | None, str | None], tuple[str | None, int | None, str | None]]:
    supplier: tuple[str | None, int | None, str | None] = (None, None, None)
    customer: tuple[str | None, int | None, str | None] = (None, None, None)

    for idx, (page_num, line) in enumerate(lines):
        stripped = line.strip()
        if not stripped or _is_prose_sentence_line(stripped):
            continue

        # Only split two-column "From: ... Bill To: ..." lines when explicit structured labels
        # appear (never prose sentences mentioning "supplier" and "customer").
        if re.match(r"^(?:from|supplier|vendor|seller|billed\s*from)\s*[:\-]", stripped, re.IGNORECASE) and re.search(
            r"(?:\s{2,}|\|)\s*(?:bill\s*to|billed\s*to|sold\s*to|customer|buyer)\s*[:\-]?",
            stripped,
            re.IGNORECASE,
        ):
            parts = re.split(
                r"(?=\b(?:bill\s*to|billed\s*to|sold\s*to|customer|buyer)\s*[:\-]?)",
                stripped,
                maxsplit=1,
                flags=re.IGNORECASE,
            )
            if len(parts) == 2:
                left_val = re.sub(
                    r"^(?:from|supplier|vendor|seller|billed\s*from)\s*[:\-]?\s*", "", parts[0], flags=re.I
                )
                right_val = re.sub(
                    r"^(?:bill\s*to|billed\s*to|sold\s*to|customer|buyer)\s*[:\-]?\s*", "", parts[1], flags=re.I
                )
                if supplier[0] is None:
                    c_left = _clean_party_name(left_val)
                    if c_left:
                        supplier = (c_left, page_num, stripped)
                if customer[0] is None:
                    c_right = _clean_party_name(right_val)
                    if c_right:
                        customer = (c_right, page_num, stripped)
                continue

        if supplier[0] is None:
            m_sup = _SUPPLIER_LABELS.match(stripped)
            if m_sup:
                inline = _clean_party_name(m_sup.group(1))
                if inline:
                    supplier = (inline, page_num, stripped)
                elif idx + 1 < len(lines):
                    nxt_page, nxt_line = lines[idx + 1]
                    if not _is_prose_sentence_line(nxt_line):
                        nxt = _clean_party_name(nxt_line)
                        if nxt:
                            supplier = (nxt, nxt_page, nxt_line.strip())

        if customer[0] is None:
            m_cus = _CUSTOMER_LABELS.match(stripped)
            if m_cus:
                inline = _clean_party_name(m_cus.group(1))
                if inline:
                    customer = (inline, page_num, stripped)
                elif idx + 1 < len(lines):
                    nxt_page, nxt_line = lines[idx + 1]
                    if not _is_prose_sentence_line(nxt_line):
                        nxt = _clean_party_name(nxt_line)
                        if nxt:
                            customer = (nxt, nxt_page, nxt_line.strip())

    # Letterhead heuristic for supplier when no explicit label appeared:
    # Pass 1: strongly prefer a line with a recognized company suffix (SDN BHD, Ltd., Inc., Corp., etc.)
    if supplier[0] is None:
        for page_num, line in lines[:10]:
            stripped = line.strip()
            if not stripped or len(stripped) > 95 or "@" in stripped or _is_prose_sentence_line(stripped):
                continue
            if re.search(r"\b\d[\d,]*\.\d{2}\b", stripped):
                continue
            if _COMPANY_SUFFIX_RE.search(stripped):
                cand = _clean_party_name(stripped)
                if cand and cand != customer[0]:
                    supplier = (cand, page_num, stripped)
                    break

    # Pass 2: fallback to first clean non-address, non-prose letterhead line
    if supplier[0] is None:
        for page_num, line in lines[:8]:
            stripped = line.strip()
            if not stripped or len(stripped) > 85 or "@" in stripped or _is_prose_sentence_line(stripped):
                continue
            if re.match(r"^\d+[\s,]", stripped) or re.search(r"\b\d[\d,]*\.\d{2}\b", stripped):
                continue
            cand = _clean_party_name(stripped)
            if cand and cand != customer[0]:
                supplier = (cand, page_num, stripped)
                break

    return supplier, customer


_TAX_SUMMARY_HEADER_RE = re.compile(
    r"^\s*(?:gst|vat|tax|sst)\s*summary\b",
    re.IGNORECASE,
)
_TWO_AMOUNT_TOTAL_ROW_RE = re.compile(
    r"^\s*total\s*[:\-]?\s*\d[\d,]*\.\d{2}\s+\d[\d,]*\.\d{2}\s*$",
    re.IGNORECASE,
)


def _lines_outside_tax_summary(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Exclude footer GST/VAT/Tax Summary breakdown tables (e.g. 'Total: 411.50 24.69') from grand-total matching."""
    filtered: list[tuple[int, str]] = []
    in_tax_summary = False
    for page_num, line in lines:
        stripped = line.strip()
        if _TAX_SUMMARY_HEADER_RE.search(stripped):
            in_tax_summary = True
            continue
        if in_tax_summary:
            if re.search(
                r"\b(?:thank\s*you|goods\s*sold|please\s*come|welcome|powered\s*by|invoice\s*(?:no|#))\b",
                stripped,
                re.IGNORECASE,
            ):
                in_tax_summary = False
            else:
                continue
        filtered.append((page_num, line))
    return filtered


def _extract_money_field(
    lines: list[tuple[int, str]],
    pattern: re.Pattern[str],
    exclude_re: re.Pattern[str] | None = None,
    prefer_last: bool = True,
) -> tuple[Decimal | None, int | None, str | None, str | None]:
    matches: list[tuple[Decimal, int, str, str]] = []
    for page_num, line in lines:
        if exclude_re is not None and exclude_re.search(line):
            continue
        m = pattern.search(line)
        if not m:
            continue
        raw_tok = m.group(1).strip()
        dec = parse_decimal(raw_tok)
        if dec is not None:
            matches.append((dec, page_num, line.strip(), raw_tok))
    if not matches:
        return None, None, None, None
    picked = matches[-1] if prefer_last else matches[0]
    return picked[0], picked[1], picked[2], picked[3]


def _extract_currency(
    lines: list[tuple[int, str]],
    full_text: str,
    amount_tokens: list[str],
) -> tuple[str | None, bool, int | None, str | None]:
    # 1. Explicit currency label
    for page_num, line in lines:
        m = _CURRENCY_LABEL_RE.search(line)
        if m:
            code, ambig, _ = normalize_currency(m.group(1), context_text=full_text)
            if code:
                return code, ambig, page_num, line.strip()

    # 2. Primary ISO currency codes anywhere in document (high-confidence major currencies)
    primary_iso = ("USD", "EUR", "GBP", "BDT", "MYR", "CAD", "AUD", "INR", "JPY", "CHF", "SAR", "AED", "SGD", "NZD")
    for page_num, line in lines:
        for iso in primary_iso:
            if re.search(rf"\b{iso}\b", line):
                return iso, False, page_num, line.strip()

    # 3. Malaysian Ringgit "(RM)" or "RM" prefix anywhere in document (prioritized over secondary codes)
    rm_re = re.compile(r"\(\s*RM\.?\s*\)|(?<![A-Za-z])RM\.?(?=\s|\d|\)|:|$)", re.IGNORECASE)
    for page_num, line in lines:
        if rm_re.search(line):
            return "MYR", False, page_num, line.strip()

    # 4. Secondary ISO codes only with a monetary cue or decimal (avoids product SKUs like "KWD 805")
    secondary_iso = ISO_CURRENCIES - set(primary_iso)
    money_context_re = re.compile(
        r"\b(?:total|subtotal|amount|price|rate|currency|curr|net|due|payable|tax|vat|gst)\b|\d+\.\d{2}",
        re.IGNORECASE,
    )
    for page_num, line in lines:
        if not money_context_re.search(line):
            continue
        for iso in secondary_iso:
            if re.search(rf"\b{iso}\b", line):
                return iso, False, page_num, line.strip()

    # 5. Currency symbol attached to extracted total/subtotal/tax tokens
    for tok in amount_tokens:
        code, ambig, _ = normalize_currency(tok, context_text=full_text)
        if code:
            for page_num, line in lines:
                if tok.strip() in line:
                    return code, ambig, page_num, line.strip()
            return code, ambig, lines[0][0] if lines else 1, tok

    # 6. Any currency symbol in document text
    for sym in ("US$", "CA$", "A$", "€", "£", "৳", "₹", "¥", "$"):
        for page_num, line in lines:
            if sym in line:
                code, ambig, _ = normalize_currency(sym, context_text=full_text)
                if code:
                    return code, ambig, page_num, line.strip()

    return None, False, None, None


def _extract_line_items(
    lines: list[tuple[int, str]],
    default_currency: str | None,
) -> list[ExtractedLineItem]:
    items: list[ExtractedLineItem] = []
    in_table = False
    line_idx = 0

    for page_num, raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue

        if _TABLE_HEADER_RE.search(line):
            in_table = True
            continue

        if in_table and _TABLE_STOP_RE.search(line):
            in_table = False
            continue

        m_full = _LINE_ROW_FULL_RE.match(line)
        if m_full and (in_table or len(m_full.group("desc").strip()) >= 3):
            desc = m_full.group("desc").strip(" -|")
            if _TABLE_STOP_RE.search(desc) or re.search(r"\b(subtotal|total|tax|vat|gst|invoice)\b", desc, re.I):
                continue
            qty = parse_decimal(m_full.group("qty"))
            up = parse_decimal(m_full.group("up"))
            amt = parse_decimal(m_full.group("amt"))
            if qty is not None and up is not None and amt is not None:
                c_raw = m_full.group("c2") or m_full.group("c1")
                c_iso, _, _ = normalize_currency(c_raw, context_text=line) if c_raw else (default_currency, False, None)
                items.append(
                    ExtractedLineItem(
                        line_index=line_idx,
                        description=desc,
                        quantity=qty,
                        unit_price=up,
                        amount=amt,
                        currency=c_iso or default_currency,
                        confidence=0.82,
                        source=FieldSource(page=page_num, snippet=line),
                        method="rule",
                    )
                )
                line_idx += 1
                continue

        if in_table:
            m_simple = _LINE_ROW_SIMPLE_RE.match(line)
            if m_simple:
                desc = m_simple.group("desc").strip(" -|")
                if _TABLE_STOP_RE.search(desc):
                    continue
                amt = parse_decimal(m_simple.group("amt"))
                if amt is not None:
                    c_raw = m_simple.group("c2")
                    c_iso, _, _ = (
                        normalize_currency(c_raw, context_text=line) if c_raw else (default_currency, False, None)
                    )
                    items.append(
                        ExtractedLineItem(
                            line_index=line_idx,
                            description=desc,
                            quantity=None,
                            unit_price=None,
                            amount=amt,
                            currency=c_iso or default_currency,
                            confidence=0.74,
                            source=FieldSource(page=page_num, snippet=line),
                            method="rule",
                        )
                    )
                    line_idx += 1

    return items


def extract_from_pages_rules(pages: list[ParsedPage]) -> InvoiceExtractionResult:
    """Run deterministic rules across one logical invoice's pages."""
    lines: list[tuple[int, str]] = []
    full_parts: list[str] = []
    for p in pages:
        if p.status != "ok":
            continue
        full_parts.append(p.text)
        for ln in p.text.splitlines():
            if ln.strip():
                lines.append((p.page_number, ln))
    full_text = "\n".join(full_parts)

    inv_no, inv_no_p, inv_no_s = _extract_invoice_number(lines)
    inv_date, inv_date_p, inv_date_s = _extract_invoice_date(lines, full_text)
    (sup_val, sup_p, sup_s), (cus_val, cus_p, cus_s) = _extract_parties(lines)

    sub_val, sub_p, sub_s, sub_tok = _extract_money_field(lines, _SUBTOTAL_RE)
    tax_val, tax_p, tax_s, tax_tok = _extract_money_field(
        lines,
        _TAX_RE,
        exclude_re=re.compile(
            r"\b(?:tax\s*invoice|tax\s*id|vat\s*(?:id|no|number|#)|gst\s*(?:id|no|reg)|taxable|"
            r"excl(?:ude|uded|uding)?\.?\s*(?:gst|vat|tax)|incl(?:ude|uded|uding)?\.?\s*(?:gst|vat|tax)|"
            r"before\s*tax|pre\s*[-]?\s*tax|without\s*tax|sub\s*[-]?\s*total)\b",
            re.I,
        ),
    )
    total_candidate_lines = [
        (p, ln) for p, ln in _lines_outside_tax_summary(lines) if not _TWO_AMOUNT_TOTAL_ROW_RE.match(ln.strip())
    ]
    tot_val, tot_p, tot_s, tot_tok = _extract_money_field(
        total_candidate_lines,
        _TOTAL_RE,
        exclude_re=re.compile(
            r"\bsub\s*[-]?\s*total\b|\bline\s*total\b|\btotal\s*(?:tax|gst|vat|qty|quantity|items?|units?)\b|"
            r"\bexcl(?:uded|uding)?\.?\s*(?:gst|vat|tax)\b|\btotal\s*excl(?:ude|uded|uding)?\b|"
            r"\bbefore\s*tax\b|\bpre\s*[-]?\s*tax\b|\bwithout\s*tax\b|\btaxable\b",
            re.I,
        ),
    )

    amt_tokens = [t for t in (tot_tok, sub_tok, tax_tok) if t]
    curr_val, curr_ambig, curr_p, curr_s = _extract_currency(lines, full_text, amt_tokens)
    line_items = _extract_line_items(lines, default_currency=curr_val)

    def _mk(val: Any, page: int | None, snippet: str | None, conf: float, ambig: bool = False) -> ExtractedField:
        if val is None:
            return ExtractedField(value=None, confidence=0.0, method="rule")
        return ExtractedField(
            value=val,
            confidence=conf,
            source=FieldSource(page=page, snippet=snippet),
            method="rule",
            currency_ambiguous=ambig,
        )

    return InvoiceExtractionResult(
        invoice_number=_mk(inv_no, inv_no_p, inv_no_s, 0.88),
        invoice_date=_mk(inv_date, inv_date_p, inv_date_s, 0.86),
        supplier_name=_mk(sup_val, sup_p, sup_s, 0.80),
        customer_name=_mk(cus_val, cus_p, cus_s, 0.80),
        subtotal=_mk(sub_val, sub_p, sub_s, 0.87),
        tax=_mk(tax_val, tax_p, tax_s, 0.85),
        total=_mk(tot_val, tot_p, tot_s, 0.90),
        currency=_mk(curr_val, curr_p, curr_s, 0.72 if curr_ambig else 0.92, ambig=curr_ambig),
        line_items=line_items,
        extraction_mode="rules_only",
    )


def extract_from_spreadsheet_invoice(rec: StructuredSpreadsheetInvoice) -> InvoiceExtractionResult:
    """Convert a structured spreadsheet record into a grounded InvoiceExtractionResult."""
    fields = rec.fields
    prov = rec.provenance

    def _cell_source(key: str) -> FieldSource | None:
        p = prov.get(key)
        if not p:
            return None
        return FieldSource(page=1, cell_ref=p.cell_ref, snippet=f"{p.cell_ref}: {p.raw_value}")

    def _mk_scalar(key: str, val: Any, conf: float = 0.97, ambig: bool = False) -> ExtractedField:
        if val is None or (isinstance(val, str) and not val.strip()):
            return ExtractedField(value=None, confidence=0.0, method="spreadsheet")
        return ExtractedField(
            value=val,
            confidence=conf,
            source=_cell_source(key),
            method="spreadsheet",
            currency_ambiguous=ambig,
        )

    inv_no = str(fields["invoice_number"]).strip() if fields.get("invoice_number") is not None else None
    inv_date = parse_date_iso(fields.get("invoice_date"), context_text=rec.raw_text)
    supplier = str(fields["supplier_name"]).strip() if fields.get("supplier_name") is not None else None
    customer = str(fields["customer_name"]).strip() if fields.get("customer_name") is not None else None
    subtotal = parse_decimal(fields.get("subtotal"))
    tax = parse_decimal(fields.get("tax"))
    total = parse_decimal(fields.get("total"))

    raw_curr = str(fields.get("currency") or "")
    if not raw_curr:
        for k in ("total", "subtotal", "tax"):
            if fields.get(k) is not None:
                raw_curr = str(fields[k])
                if any(sym in raw_curr for sym in ("$", "€", "£", "৳", "₹", "¥", "RM")):
                    break
    curr_code, curr_ambig, _ = normalize_currency(raw_curr, context_text=rec.raw_text)

    line_items: list[ExtractedLineItem] = []
    for idx, li in enumerate(rec.line_items):
        line_items.append(
            ExtractedLineItem(
                line_index=idx,
                description=li.get("description"),
                quantity=parse_decimal(li.get("quantity")),
                unit_price=parse_decimal(li.get("unit_price")),
                amount=parse_decimal(li.get("amount")),
                currency=curr_code,
                confidence=0.96,
                source=FieldSource(
                    page=1,
                    cell_ref=li.get("cell_ref"),
                    snippet=li.get("snippet"),
                ),
                method="spreadsheet",
            )
        )

    return InvoiceExtractionResult(
        invoice_number=_mk_scalar("invoice_number", inv_no),
        invoice_date=_mk_scalar("invoice_date", inv_date),
        supplier_name=_mk_scalar("supplier_name", supplier),
        customer_name=_mk_scalar("customer_name", customer),
        subtotal=_mk_scalar("subtotal", subtotal),
        tax=_mk_scalar("tax", tax),
        total=_mk_scalar("total", total),
        currency=_mk_scalar(
            "currency",
            curr_code,
            conf=0.72 if curr_ambig else 0.97,
            ambig=curr_ambig,
        ),
        line_items=line_items,
        overall_confidence=0.96,
        extraction_mode="rules_only",
    )
