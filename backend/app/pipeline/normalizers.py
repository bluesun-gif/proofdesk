"""Deterministic normalisers for dates (ISO 8601), amounts (Decimal), and currencies (ISO 4217)."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from dateutil import parser as dateutil_parser

ISO_CURRENCIES: set[str] = {
    "USD",
    "EUR",
    "GBP",
    "BDT",
    "MYR",
    "CAD",
    "AUD",
    "INR",
    "JPY",
    "CHF",
    "SAR",
    "AED",
    "SGD",
    "NZD",
    "CNY",
    "HKD",
    "SEK",
    "NOK",
    "DKK",
    "PLN",
    "MXN",
    "BRL",
    "ZAR",
    "THB",
    "IDR",
    "PHP",
    "PKR",
    "KRW",
    "TRY",
    "QAR",
    "KWD",
}

EXPLICIT_SYMBOL_TO_ISO: dict[str, str] = {
    "€": "EUR",
    "£": "GBP",
    "৳": "BDT",
    "₹": "INR",
    "¥": "JPY",
    "US$": "USD",
    "USD$": "USD",
    "CA$": "CAD",
    "CAD$": "CAD",
    "C$": "CAD",
    "A$": "AUD",
    "AU$": "AUD",
    "AUD$": "AUD",
    "NZ$": "NZD",
    "S$": "SGD",
    "HK$": "HKD",
    "RM": "MYR",
    "RM.": "MYR",
    "MYR": "MYR",
    "TK": "BDT",
    "TK.": "BDT",
    "BDT": "BDT",
    "RS": "INR",
    "RS.": "INR",
    "CHF": "CHF",
    "SAR": "SAR",
    "AED": "AED",
}

_CLEAN_AMOUNT_RE = re.compile(r"[^\d.,()\-+]")
_ISO_DATE_RE = re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b")
_DMY_OR_MDY_RE = re.compile(r"\b(\d{1,2})([-/.])(\d{1,2})\2(\d{2,4})\b")
_NORM_TEXT_RE = re.compile(r"[^a-z0-9]+")
_RM_PREFIX_RE = re.compile(r"\(\s*RM\.?\s*\)|(?<![A-Za-z])RM\.?(?=\s|\d|\)|:|$)", re.IGNORECASE)

# Non-US locale cues where slash/dot numeric dates are predominantly DD/MM/YYYY
_DAYFIRST_CONTEXT_RE = re.compile(
    r"\b(?:MYR|EUR|GBP|BDT|AUD|INR|SGD|NZD|AED|SAR|CHF|SDN\.?\s*BHD|BHD|GMBH|PTE\.?\s*LTD|"
    r"PTY\.?\s*LTD|VAT|GST|MALAYSIA|JOHOR|SELANGOR|KUALA\s+LUMPUR|PENANG|DHAKA|LONDON|"
    r"PERNIAGAAN|SYARIKAT)\b|[€£৳₹]|\(\s*RM\.?\s*\)|(?<![A-Za-z])RM\.?(?=\s|\d|\)|:)",
    re.IGNORECASE,
)
_US_CONTEXT_RE = re.compile(
    r"\b(?:USD|US\$|SALES\s+TAX|UNITED\s+STATES|USA|LLC)\b",
    re.IGNORECASE,
)


def normalize_text(value: str | None) -> str:
    """Casefold and collapse punctuation/whitespace for deterministic comparison."""
    if not value:
        return ""
    return _NORM_TEXT_RE.sub(" ", value.lower()).strip()


def infer_dayfirst_from_context(context_text: str) -> bool:
    """Infer whether numeric dates like 09/02/2018 use DD/MM/YYYY based on document locale cues."""
    if not context_text:
        return False
    has_dayfirst = bool(_DAYFIRST_CONTEXT_RE.search(context_text))
    if has_dayfirst:
        return True
    # European decimal formatting (e.g. 1.250,00 or 387,50) strongly indicates DD/MM/YYYY
    if re.search(r"\b\d{1,3}\.\d{3},\d{2}\b", context_text):
        return True
    if _US_CONTEXT_RE.search(context_text):
        return False
    return False


def parse_decimal(raw: object) -> Decimal | None:
    """Parse monetary or quantity strings into exact Decimal without float rounding."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw.quantize(Decimal("0.01")) if raw == raw.to_integral_value() else raw
    if isinstance(raw, int):
        return Decimal(raw)
    if isinstance(raw, float):
        return Decimal(str(raw))

    text = str(raw).strip()
    if not text:
        return None

    # Reject percentage tokens ("6%", "10.5%") and code-like hyphenated IDs ("65351-M", "07-388")
    if "%" in text:
        return None
    if re.search(r"\d-\s*[A-Za-z]|[A-Za-z]-\d|\d{2,}-\d{2,}", text):
        return None

    # Accounting negative notation: (1,234.50) — reject non-monetary parenthesized IDs like (65351-M)
    is_negative = False
    if text.startswith("(") and text.endswith(")"):
        inner = text[1:-1].strip()
        if not re.match(r"^(?:[A-Z]{2,3}\.?\s*|[€£$৳₹¥]\s*)?\d[\d,.]*$", inner):
            return None
        is_negative = True
        text = inner

    # Reject multi-number strings separated by whitespace (e.g. "1 350.00 350.00")
    num_chunks = re.findall(r"\d[\d,.]*", text)
    if len(num_chunks) > 1:
        # Allow French space-thousands ONLY like "1 250,00" (first chunk 1-3 digits, rest 3 digits)
        if not (
            len(num_chunks) == 2 and len(num_chunks[0]) <= 3 and re.match(r"^\d{3}(?:[.,]\d{1,2})?$", num_chunks[1])
        ):
            return None

    cleaned = _CLEAN_AMOUNT_RE.sub("", text).replace("(", "").replace(")", "")
    if not cleaned or cleaned in {"-", "+", ".", ","}:
        return None

    if cleaned.startswith("-"):
        is_negative = True
        cleaned = cleaned[1:]
    elif cleaned.startswith("+"):
        cleaned = cleaned[1:]

    # Handle European vs US thousands/decimal separators cleanly
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts) == 2 and len(parts[1]) in {1, 2}:
            cleaned = parts[0] + "." + parts[1]
        elif all(len(p) == 3 for p in parts[1:]):
            cleaned = "".join(parts)
        else:
            cleaned = cleaned.replace(",", "")
    elif cleaned.count(".") > 1:
        parts = cleaned.split(".")
        if len(parts[-1]) in {1, 2}:
            cleaned = "".join(parts[:-1]) + "." + parts[-1]
        else:
            cleaned = "".join(parts)

    try:
        dec = Decimal(cleaned)
    except InvalidOperation:
        return None

    if is_negative:
        dec = -abs(dec)
    return dec


def parse_date_iso(
    raw: object,
    *,
    context_text: str = "",
    dayfirst: bool | None = None,
) -> date | None:
    """Parse international invoice date strings into a Python date (ISO 8601) with locale awareness."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw

    text = str(raw).strip()
    if not text or len(text) < 6:
        return None

    # 1. Unambiguous ISO YYYY-MM-DD / YYYY/MM/DD / YYYY.MM.DD
    m_iso = _ISO_DATE_RE.search(text)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        if 1990 <= y <= 2100:
            try:
                return date(y, mo, d)
            except ValueError:
                return None

    use_dayfirst = dayfirst if dayfirst is not None else infer_dayfirst_from_context(context_text)

    # 2. Numeric DD/MM/YYYY, MM/DD/YYYY, DD.MM.YYYY, DD-MM-YY
    m_num = _DMY_OR_MDY_RE.search(text)
    if m_num:
        a, sep, b, y_raw = int(m_num.group(1)), m_num.group(2), int(m_num.group(3)), int(m_num.group(4))
        year = y_raw + 2000 if y_raw < 100 else y_raw
        if 1990 <= year <= 2100:
            # Dot-separated numeric dates (e.g. 09.02.2018) are DD.MM.YYYY internationally
            eff_dayfirst = True if sep == "." else use_dayfirst
            if a > 12 and 1 <= b <= 12:
                try:
                    return date(year, b, a)
                except ValueError:
                    return None
            if b > 12 and 1 <= a <= 12:
                try:
                    return date(year, a, b)
                except ValueError:
                    return None
            # Both a and b <= 12: respect locale dayfirst hint
            if 1 <= a <= 12 and 1 <= b <= 12:
                try:
                    return date(year, b, a) if eff_dayfirst else date(year, a, b)
                except ValueError:
                    return None

    # 3. Compact YYYYMMDD
    if text.isdigit() and len(text) == 8:
        try:
            y = int(text[:4])
            if 1990 <= y <= 2100:
                return date(y, int(text[4:6]), int(text[6:8]))
        except ValueError:
            return None

    if not re.search(r"[a-zA-Z/\-.]", text):
        return None

    # 4. Month-name dates (e.g. "15 Nov 2026", "Nov 15, 2026")
    try:
        parsed = dateutil_parser.parse(
            text,
            fuzzy=True,
            dayfirst=use_dayfirst,
            default=datetime(2000, 1, 1),
        )
        if 1990 <= parsed.year <= 2100:
            return parsed.date()
    except (ValueError, OverflowError):
        return None
    return None


def normalize_currency(
    raw: str | None,
    context_text: str = "",
) -> tuple[str | None, bool, str | None]:
    """Return (iso_code, is_ambiguous, note) from a raw token + surrounding invoice context."""
    candidate = (raw or "").strip()
    upper = candidate.upper()

    if upper in ISO_CURRENCIES:
        return upper, False, None

    if candidate in EXPLICIT_SYMBOL_TO_ISO:
        return EXPLICIT_SYMBOL_TO_ISO[candidate], False, None
    if upper in EXPLICIT_SYMBOL_TO_ISO:
        return EXPLICIT_SYMBOL_TO_ISO[upper], False, None

    # Check Malaysian Ringgit prefix (RM 38.90, RM193.00) strictly on word/prefix boundary
    if _RM_PREFIX_RE.search(candidate):
        return "MYR", False, None

    # Check explicit ISO code inside candidate (e.g. "USD $", "Total (MYR)")
    for code in ISO_CURRENCIES:
        if re.search(rf"\b{code}\b", upper):
            return code, False, None

    # Check non-letter currency symbols inside candidate
    for sym in ("US$", "CA$", "A$", "C$", "NZ$", "S$", "HK$", "€", "£", "৳", "₹", "¥"):
        if sym in candidate:
            return EXPLICIT_SYMBOL_TO_ISO[sym], False, None

    # Bare "$" — disambiguate using document context, otherwise flag ambiguity
    if "$" in candidate:
        ctx_upper = context_text.upper()
        for code in ("USD", "CAD", "AUD", "NZD", "SGD", "HKD"):
            if re.search(rf"\b{code}\b", ctx_upper):
                return code, False, None
        return (
            "USD",
            True,
            "Ambiguous bare '$' symbol without ISO code (defaulted to USD; review required)",
        )

    return None, False, None
