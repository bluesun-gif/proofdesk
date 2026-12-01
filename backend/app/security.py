"""Security primitives: write authentication, filename sanitisation, and magic-byte detection."""

from __future__ import annotations

import hmac
import re
from pathlib import Path

import jwt
from fastapi import Depends, Header, HTTPException, status

from app.config import Settings, get_settings

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

MAGIC_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "application/pdf": (b"%PDF-",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/tiff": (b"II*\x00", b"MM\x00*"),
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": (b"PK\x03\x04",),
    "application/vnd.ms-excel": (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",),
}


def sanitize_filename(filename: str) -> str:
    """Strip path traversal components and non-safe characters."""
    base = Path(filename or "document").name
    cleaned = _SAFE_NAME_RE.sub("_", base).strip("._")
    return (cleaned or "document")[:180]


def detect_mime_from_bytes(header_bytes: bytes, filename: str = "") -> str | None:
    """Detect supported document MIME type from leading magic bytes (not extension alone)."""
    if not header_bytes:
        return None
    for mime, sigs in MAGIC_SIGNATURES.items():
        if any(header_bytes.startswith(sig) for sig in sigs):
            return mime
    # CSV fallback: verify valid decodable text with delimiter structure and no NUL bytes
    if b"\x00" not in header_bytes[:1024]:
        sample = header_bytes[:2048].decode("utf-8", errors="ignore")
        if any(sep in sample for sep in (",", ";", "\t")) and "\n" in sample:
            return "text/csv"
        if filename.lower().endswith(".csv") and sample.strip():
            return "text/csv"
    return None


def require_write_auth(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    authorization: str | None = Header(default=None, alias="Authorization"),
    settings: Settings = Depends(get_settings),
) -> str:
    """Protect write endpoints using either X-API-Key or Bearer JWT."""
    if x_api_key and hmac.compare_digest(x_api_key, settings.api_key):
        return "api-key"

    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
        try:
            payload = jwt.decode(
                token,
                settings.jwt_secret,
                algorithms=[settings.jwt_algorithm],
            )
            return str(payload.get("sub") or "jwt-user")
        except jwt.PyJWTError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired bearer token",
            ) from exc

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Write endpoints require X-API-Key or Bearer JWT",
    )
