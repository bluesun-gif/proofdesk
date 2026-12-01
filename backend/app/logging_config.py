"""PII-safe structured logging helpers."""

import logging
import re

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_SECRET_RE = re.compile(r"(AIza[0-9A-Za-z_-]{20,}|sk-[0-9A-Za-z]{16,})")


class PIIRedactionFilter(logging.Filter):
    """Redacts emails and API tokens before records are emitted."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            sanitized = _EMAIL_RE.sub("[REDACTED_EMAIL]", record.msg)
            sanitized = _SECRET_RE.sub("[REDACTED_TOKEN]", sanitized)
            record.msg = sanitized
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
