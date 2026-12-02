"""PII-safe structured logging helpers."""

import logging
import re

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_SECRET_RE = re.compile(r"(AIza[0-9A-Za-z_-]{20,}|AQ\.[0-9A-Za-z_-]{20,}|sk-[0-9A-Za-z]{16,})")
# Any secret passed as a URL query parameter (e.g. Gemini's ?key=...).
_QUERY_SECRET_RE = re.compile(r"([?&](?:key|api_key|apikey|token|access_token)=)[^&\s\"']+", re.IGNORECASE)


def redact(text: str) -> str:
    text = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    text = _QUERY_SECRET_RE.sub(r"\1[REDACTED_TOKEN]", text)
    return _SECRET_RE.sub("[REDACTED_TOKEN]", text)


class PIIRedactionFilter(logging.Filter):
    """Redacts emails and API tokens before records are emitted."""

    def filter(self, record: logging.LogRecord) -> bool:
        # Redact the fully formatted message: secrets often arrive via %-args (httpx logs the URL that way).
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - never let logging crash the app
            return True
        record.msg, record.args = redact(message), None
        return True


def configure_logging() -> None:
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
        )
    redactor = PIIRedactionFilter()
    for handler in root.handlers:
        handler.addFilter(redactor)
    # httpx/httpcore log every request URL at INFO; LLM provider URLs carry the API key.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
        logging.getLogger(noisy).addFilter(redactor)
