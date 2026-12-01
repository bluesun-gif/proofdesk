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
_DMY_OR_MDY_RE = re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})\b")
_NORM_TEXT_RE = re.compile(r"[^a-z0-9]+")


def normalize_text(value: str | None) -> str:
    """Casefold and collapse punctuation/whitespace for deterministic comparison."""
    if not value:
        return ""
    return _NORM_TEXT_RE.sub(" ", value.lower()).strip()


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

    # Accounting negative notation: (1,234.50)
    is_negative = False
    if text.startswith("(") and text.endswith(")"):
        is_negative = True
        text = text[1:-1].strip()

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
            # 1.234,56 -> 1234.56
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            # 1,234.56 -> 1234.56
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts) == 2 and len(parts[1]) in {1, 2}:
            # 1234,56 -> 1234.56
            cleaned = parts[0] + "." + parts[1]
        elif all(len(p) == 3 for p in parts[1:]):
            # 1,234,567 -> 1234567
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


def parse_date_iso(raw: object) -> date | None:
    """Parse common international invoice date strings into a Python date (ISO 8601)."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw

    text = str(raw).strip()
    if not text or len(text) < 6:
        return None

    # Strict YYYY-MM-DD / YYYY/MM/DD / YYYY.MM.DD first
    m_iso = _ISO_DATE_RE.search(text)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        try:
            return date(y, mo, d)
        except ValueError:
            return None

    # Disambiguate DD/MM/YYYY vs MM/DD/YYYY when one side > 12
    m_num = _DMY_OR_MDY_RE.search(text)
    if m_num:
        a, b, y_raw = int(m_num.group(1)), int(m_num.group(2)), int(m_num.group(3))
        year = y_raw + 2000 if y_raw < 100 else y_raw
        if 1900 <= year <= 2100:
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

    # Month name or general dateutil fallback (reject pure integers/nonsense)
    if text.isdigit() and len(text) == 8:
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            return None
    if not re.search(r"[a-zA-Z/\-.]", text):
        return None

    try:
        parsed = dateutil_parser.parse(text, fuzzy=True, default=datetime(2000, 1, 1))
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

    # Check if an explicit ISO code appears inside candidate (e.g. "USD $")
    for code in ISO_CURRENCIES:
        if re.search(rf"\b{code}\b", upper):
            return code, False, None

    # Check explicit symbols inside candidate
    for sym, code in EXPLICIT_SYMBOL_TO_ISO.items():
        if sym in candidate and len(sym) <= 3:
            return code, False, None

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
