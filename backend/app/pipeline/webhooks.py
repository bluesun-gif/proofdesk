"""Outgoing HMAC-SHA256 webhook signing, SSRF validation, delivery with retry, and lifecycle hooks."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import (
    Document,
    Extraction,
    FileRecord,
    LineItem,
    ValidationIssue,
    WebhookDelivery,
    WebhookEndpoint,
)

logger = logging.getLogger(__name__)

SUPPORTED_WEBHOOK_EVENTS: tuple[str, ...] = (
    "document.extracted",
    "document.needs_review",
    "document.failed",
    "document.approved",
    "webhook.test",
)

DEFAULT_SUBSCRIBED_EVENTS: list[str] = [
    "document.extracted",
    "document.needs_review",
    "document.failed",
    "document.approved",
]

_BLOCKED_METADATA_HOSTS = {
    "169.254.169.254",
    "169.254.170.2",
    "metadata.google.internal",
    "metadata.goog",
    "100.100.100.200",
}


def generate_webhook_secret() -> str:
    """Create a cryptographically random 32-byte signing secret."""
    return f"whsec_{secrets.token_hex(24)}"


def mask_webhook_secret(secret: str) -> str:
    """Return a display-safe masked secret so raw keys are never exposed in list views."""
    if not secret:
        return ""
    if len(secret) <= 10:
        return "****"
    prefix = "whsec_" if secret.startswith("whsec_") else secret[:4]
    return f"{prefix}****{secret[-4:]}"


def validate_webhook_url(url: str, *, allow_private_urls: bool = True) -> str:
    """Validate scheme and protect against cloud-metadata SSRF (and private IPs when locked down)."""
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ValueError("Webhook URL must be a valid http:// or https:// URL")

    host = parsed.hostname.lower().strip("[]")
    if host in _BLOCKED_METADATA_HOSTS:
        raise ValueError("Webhook URL target host is blocked (cloud metadata endpoint)")

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None

    if ip is not None:
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise ValueError("Webhook URL target IP address is not allowed")
        if not allow_private_urls and (ip.is_private or ip.is_loopback or ip.is_reserved):
            raise ValueError("Private or loopback webhook URLs are disabled by server policy")
    elif not allow_private_urls and host in {"localhost", "host.docker.internal"}:
        raise ValueError("Localhost webhook URLs are disabled by server policy")

    return cleaned


def validate_webhook_events(events: list[str] | None) -> list[str]:
    """Validate requested event subscriptions (defaults to all document lifecycle events)."""
    if not events:
        return list(DEFAULT_SUBSCRIBED_EVENTS)
    normalized: list[str] = []
    allowed = set(SUPPORTED_WEBHOOK_EVENTS) | {"*"}
    for ev in events:
        e = str(ev).strip()
        if e not in allowed:
            raise ValueError(f"Unsupported webhook event '{e}'. Allowed: {sorted(allowed)}")
        if e not in normalized:
            normalized.append(e)
    return normalized


def sign_webhook_payload(
    raw_body: bytes,
    secret: str,
    timestamp: int | None = None,
) -> tuple[int, str]:
    """Compute replay-protected HMAC-SHA256 signature header: `t=<unix>,v1=<hex>`."""
    ts = int(timestamp if timestamp is not None else time.time())
    signed_content = f"{ts}.".encode() + raw_body
    digest = hmac.new(secret.encode("utf-8"), signed_content, hashlib.sha256).hexdigest()
    return ts, f"t={ts},v1={digest}"


def verify_webhook_signature(
    raw_body: bytes,
    signature_header: str,
    secret: str,
    *,
    tolerance_seconds: int = 300,
    now: int | None = None,
) -> bool:
    """Verify `X-ProofDesk-Signature` header using constant-time HMAC comparison and timestamp tolerance."""
    if not signature_header or not secret:
        return False

    parts: dict[str, str] = {}
    for item in signature_header.split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            parts[k.strip()] = v.strip()

    ts_raw = parts.get("t")
    sig_v1 = parts.get("v1")
    if not ts_raw or not sig_v1:
        return False

    try:
        ts = int(ts_raw)
    except ValueError:
        return False

    current_ts = int(now if now is not None else time.time())
    if tolerance_seconds > 0 and abs(current_ts - ts) > tolerance_seconds:
        return False

    signed_content = f"{ts}.".encode() + raw_body
    expected = hmac.new(secret.encode("utf-8"), signed_content, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig_v1)


def _fmt_decimal(val: Decimal | None) -> str | None:
    if val is None:
        return None
    d = Decimal(str(val))
    q = d.quantize(Decimal("0.01"))
    return format(q, "f") if q == d else format(d.normalize(), "f")


def event_type_for_document(doc: Document) -> str:
    """Map a document terminal status to its webhook event name."""
    if doc.status == "approved":
        return "document.approved"
    if doc.status == "failed":
        return "document.failed"
    if doc.status == "needs_review":
        return "document.needs_review"
    return "document.extracted"


def build_document_webhook_payload(
    db: Session,
    doc: Document,
    *,
    event_type: str,
    delivery_id: str,
    job_id: str | None = None,
    frontend_url: str = "http://localhost:3000",
) -> dict[str, Any]:
    """Build a self-contained JSON payload for n8n / Zapier / ERP receivers."""
    file_rec = db.get(FileRecord, doc.file_id)
    ext = (
        db.execute(
            select(Extraction)
            .where(Extraction.document_id == doc.id, Extraction.is_current.is_(True))
            .order_by(Extraction.version.desc())
        )
        .scalars()
        .first()
    )
    issues = (
        db.execute(
            select(ValidationIssue)
            .where(ValidationIssue.document_id == doc.id, ValidationIssue.resolved.is_(False))
            .order_by(ValidationIssue.created_at.asc())
        )
        .scalars()
        .all()
    )
    line_items_count = 0
    if ext is not None:
        line_items_count = len(
            db.execute(select(LineItem.id).where(LineItem.extraction_id == ext.id)).scalars().all()
        )

    not_an_invoice = any(iss.rule_code == "NOT_AN_INVOICE" for iss in issues)
    base_url = frontend_url.rstrip("/")

    return {
        "event": event_type,
        "delivery_id": delivery_id,
        "timestamp": datetime.now(UTC).isoformat(),
        "job_id": job_id,
        "document": {
            "id": doc.id,
            "file_id": doc.file_id,
            "filename": file_rec.original_filename if file_rec else None,
            "detected_mime": file_rec.detected_mime if file_rec else None,
            "status": doc.status,
            "failure_reason": doc.failure_reason,
            "extraction_mode": doc.extraction_mode,
            "needs_review": doc.status == "needs_review",
            "not_an_invoice": not_an_invoice,
            "open_issues_count": len(issues),
            "review_url": f"{base_url}/documents/{doc.id}",
        },
        "extraction": (
            {
                "version": ext.version,
                "overall_confidence": ext.overall_confidence,
                "invoice_number": ext.invoice_number,
                "invoice_date": ext.invoice_date.isoformat() if ext.invoice_date else None,
                "supplier_name": ext.supplier_name,
                "customer_name": ext.customer_name,
                "subtotal": _fmt_decimal(ext.subtotal),
                "tax": _fmt_decimal(ext.tax),
                "total": _fmt_decimal(ext.total),
                "currency": ext.currency,
                "line_items_count": line_items_count,
            }
            if ext is not None
            else None
        ),
        "validation_issues": [
            {
                "rule_code": iss.rule_code,
                "severity": iss.severity,
                "field_name": iss.field_name,
                "message": iss.message,
            }
            for iss in issues
        ],
    }


def _endpoint_subscribes(events: list[str] | None, event_type: str) -> bool:
    if not events:
        return False
    return "*" in events or event_type in events


def deliver_webhook_record(
    db: Session,
    delivery: WebhookDelivery,
    *,
    secret: str,
    settings: Settings | None = None,
    http_client: httpx.Client | None = None,
    retry_backoff_seconds: float = 0.25,
) -> WebhookDelivery:
    """POST a signed JSON webhook payload with bounded retries and persist delivery outcome."""
    cfg = settings or get_settings()
    max_attempts = max(1, int(cfg.webhook_max_attempts))
    timeout = max(1.0, float(cfg.webhook_timeout_seconds))

    raw_body = json.dumps(delivery.payload_json, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ts, sig_header = sign_webhook_payload(raw_body, secret)
    delivery.signature_header = sig_header

    headers = {
        "Content-Type": "application/json",
        "User-Agent": f"ProofDesk-Webhook/{cfg.app_version}",
        "X-ProofDesk-Event": delivery.event_type,
        "X-ProofDesk-Delivery": delivery.id,
        "X-ProofDesk-Timestamp": str(ts),
        "X-ProofDesk-Signature": sig_header,
    }

    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=timeout, follow_redirects=False)
    try:
        last_err: str | None = None
        last_status: int | None = None
        last_excerpt: str | None = None

        for attempt in range(1, max_attempts + 1):
            delivery.attempt_count = attempt
            try:
                resp = client.post(delivery.target_url, content=raw_body, headers=headers)
                last_status = resp.status_code
                last_excerpt = (resp.text or "")[:500]
                if 200 <= resp.status_code < 300:
                    delivery.status = "succeeded"
                    delivery.http_status = resp.status_code
                    delivery.response_excerpt = last_excerpt
                    delivery.error_message = None
                    delivery.delivered_at = datetime.now(UTC)
                    db.commit()
                    db.refresh(delivery)
                    return delivery

                last_err = f"HTTP {resp.status_code}"
                # Retry only transient 429 or 5xx responses
                if resp.status_code not in {429, 500, 502, 503, 504}:
                    break
            except httpx.HTTPError as exc:
                last_err = f"{type(exc).__name__}: {exc}"

            if attempt < max_attempts and retry_backoff_seconds > 0:
                time.sleep(retry_backoff_seconds * attempt)

        delivery.status = "failed"
        delivery.http_status = last_status
        delivery.response_excerpt = last_excerpt
        delivery.error_message = (last_err or "Delivery failed")[:500]
        db.commit()
        db.refresh(delivery)
        return delivery
    finally:
        if owns_client:
            client.close()


def emit_document_webhooks(
    db: Session,
    documents: list[Document],
    *,
    job_id: str | None = None,
    settings: Settings | None = None,
    override_event: str | None = None,
    max_docs_per_batch: int = 25,
    http_client: httpx.Client | None = None,
) -> list[WebhookDelivery]:
    """Emit signed webhooks for one or more documents to all subscribed endpoints (non-fatal)."""
    if not documents:
        return []
    cfg = settings or get_settings()

    try:
        endpoints = (
            db.execute(select(WebhookEndpoint).where(WebhookEndpoint.enabled.is_(True)))
            .scalars()
            .all()
        )
    except Exception:
        logger.debug("Skipping webhook lookup (table not initialized yet)")
        return []

    env_url = cfg.webhook_url.strip()
    if not endpoints and not env_url:
        return []

    deliveries: list[WebhookDelivery] = []
    for doc in documents[:max_docs_per_batch]:
        ev_type = override_event or event_type_for_document(doc)

        for ep in endpoints:
            if not _endpoint_subscribes(ep.events, ev_type):
                continue
            delivery_id = str(uuid.uuid4())
            payload = build_document_webhook_payload(
                db,
                doc,
                event_type=ev_type,
                delivery_id=delivery_id,
                job_id=job_id,
                frontend_url=cfg.frontend_public_url,
            )
            rec = WebhookDelivery(
                id=delivery_id,
                endpoint_id=ep.id,
                target_url=ep.url,
                event_type=ev_type,
                document_id=doc.id,
                job_id=job_id,
                status="pending",
                payload_json=payload,
            )
            db.add(rec)
            db.commit()
            try:
                deliver_webhook_record(
                    db,
                    rec,
                    secret=ep.secret,
                    settings=cfg,
                    http_client=http_client,
                )
            except Exception as exc:
                logger.warning("Webhook delivery %s failed unexpectedly: %s", rec.id, exc)
            deliveries.append(rec)

        # Optional zero-registration env webhook (PROOFDESK_WEBHOOK_URL)
        if env_url:
            try:
                validated_env_url = validate_webhook_url(
                    env_url, allow_private_urls=cfg.webhook_allow_private_urls
                )
                delivery_id = str(uuid.uuid4())
                payload = build_document_webhook_payload(
                    db,
                    doc,
                    event_type=ev_type,
                    delivery_id=delivery_id,
                    job_id=job_id,
                    frontend_url=cfg.frontend_public_url,
                )
                rec = WebhookDelivery(
                    id=delivery_id,
                    endpoint_id=None,
                    target_url=validated_env_url,
                    event_type=ev_type,
                    document_id=doc.id,
                    job_id=job_id,
                    status="pending",
                    payload_json=payload,
                )
                db.add(rec)
                db.commit()
                deliver_webhook_record(
                    db,
                    rec,
                    secret=cfg.webhook_secret or cfg.api_key,
                    settings=cfg,
                    http_client=http_client,
                )
                deliveries.append(rec)
            except Exception as exc:
                logger.warning("Env webhook delivery failed for %s: %s", doc.id, exc)

    return deliveries
