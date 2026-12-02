"""REST API routes for managing outgoing webhooks, test pings, delivery logs, and replays."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import WebhookDelivery, WebhookEndpoint
from app.db.session import get_db
from app.pipeline.webhooks import (
    SUPPORTED_WEBHOOK_EVENTS,
    deliver_webhook_record,
    generate_webhook_secret,
    mask_webhook_secret,
    validate_webhook_events,
    validate_webhook_url,
)
from app.security import require_write_auth

router = APIRouter(prefix="/api/v1/webhooks", tags=["webhooks"])


class WebhookCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    url: str = Field(min_length=8, max_length=1024)
    events: list[str] | None = None
    secret: str | None = Field(default=None, min_length=8, max_length=255)
    enabled: bool = True


class WebhookUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    url: str | None = Field(default=None, min_length=8, max_length=1024)
    events: list[str] | None = None
    enabled: bool | None = None


def _serialize_endpoint(ep: WebhookEndpoint, *, include_secret: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": ep.id,
        "name": ep.name,
        "url": ep.url,
        "events": ep.events,
        "enabled": ep.enabled,
        "secret_preview": mask_webhook_secret(ep.secret),
        "created_at": ep.created_at.isoformat(),
        "updated_at": ep.updated_at.isoformat(),
    }
    if include_secret:
        out["secret"] = ep.secret
    return out


def _serialize_delivery(d: WebhookDelivery) -> dict[str, Any]:
    return {
        "id": d.id,
        "endpoint_id": d.endpoint_id,
        "target_url": d.target_url,
        "event_type": d.event_type,
        "document_id": d.document_id,
        "job_id": d.job_id,
        "status": d.status,
        "attempt_count": d.attempt_count,
        "http_status": d.http_status,
        "response_excerpt": d.response_excerpt,
        "error_message": d.error_message,
        "signature_header": d.signature_header,
        "delivered_at": d.delivered_at.isoformat() if d.delivered_at else None,
        "created_at": d.created_at.isoformat(),
    }


@router.get("/events", summary="List supported outgoing webhook event names")
def list_supported_events() -> dict[str, Any]:
    return {"events": list(SUPPORTED_WEBHOOK_EVENTS)}


@router.post("", status_code=status.HTTP_201_CREATED, summary="Register an outgoing HMAC-SHA256 webhook endpoint")
def create_webhook(
    body: WebhookCreateRequest,
    _actor: str = Depends(require_write_auth),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    try:
        clean_url = validate_webhook_url(
            body.url, allow_private_urls=settings.webhook_allow_private_urls
        )
        clean_events = validate_webhook_events(body.events)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    secret = body.secret.strip() if body.secret else generate_webhook_secret()
    ep = WebhookEndpoint(
        name=body.name.strip(),
        url=clean_url,
        secret=secret,
        events=clean_events,
        enabled=body.enabled,
    )
    db.add(ep)
    db.commit()
    db.refresh(ep)
    return _serialize_endpoint(ep, include_secret=True)


@router.get("", summary="List configured outgoing webhook endpoints")
def list_webhooks(db: Session = Depends(get_db)) -> dict[str, Any]:
    eps = db.execute(select(WebhookEndpoint).order_by(WebhookEndpoint.created_at.desc())).scalars().all()
    return {"total": len(eps), "items": [_serialize_endpoint(ep) for ep in eps]}


@router.patch("/{webhook_id}", summary="Update webhook endpoint settings or toggle enabled")
def update_webhook(
    webhook_id: str,
    body: WebhookUpdateRequest,
    _actor: str = Depends(require_write_auth),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    ep = db.get(WebhookEndpoint, webhook_id)
    if ep is None:
        raise HTTPException(status_code=404, detail="Webhook endpoint not found")

    if body.name is not None:
        ep.name = body.name.strip()
    if body.url is not None:
        try:
            ep.url = validate_webhook_url(
                body.url, allow_private_urls=settings.webhook_allow_private_urls
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if body.events is not None:
        try:
            ep.events = validate_webhook_events(body.events)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if body.enabled is not None:
        ep.enabled = body.enabled

    db.commit()
    db.refresh(ep)
    return _serialize_endpoint(ep)


@router.delete("/{webhook_id}", status_code=status.HTTP_200_OK, summary="Delete a webhook endpoint")
def delete_webhook(
    webhook_id: str,
    _actor: str = Depends(require_write_auth),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    ep = db.get(WebhookEndpoint, webhook_id)
    if ep is None:
        raise HTTPException(status_code=404, detail="Webhook endpoint not found")
    db.delete(ep)
    db.commit()
    return {"deleted": True, "id": webhook_id}


@router.post("/{webhook_id}/test", summary="Send a live signed webhook.test ping to an endpoint")
def test_webhook(
    webhook_id: str,
    _actor: str = Depends(require_write_auth),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    ep = db.get(WebhookEndpoint, webhook_id)
    if ep is None:
        raise HTTPException(status_code=404, detail="Webhook endpoint not found")

    delivery_id = str(uuid.uuid4())
    payload = {
        "event": "webhook.test",
        "delivery_id": delivery_id,
        "timestamp": datetime.now(UTC).isoformat(),
        "endpoint": {"id": ep.id, "name": ep.name},
        "message": "ProofDesk signed webhook connectivity test",
    }
    rec = WebhookDelivery(
        id=delivery_id,
        endpoint_id=ep.id,
        target_url=ep.url,
        event_type="webhook.test",
        status="pending",
        payload_json=payload,
    )
    db.add(rec)
    db.commit()

    deliver_webhook_record(db, rec, secret=ep.secret, settings=settings)
    return _serialize_delivery(rec)


@router.get("/{webhook_id}/deliveries", summary="List recent delivery attempts for a webhook endpoint")
def list_webhook_deliveries(
    webhook_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    ep = db.get(WebhookEndpoint, webhook_id)
    if ep is None:
        raise HTTPException(status_code=404, detail="Webhook endpoint not found")

    rows = (
        db.execute(
            select(WebhookDelivery)
            .where(WebhookDelivery.endpoint_id == webhook_id)
            .order_by(WebhookDelivery.created_at.desc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    return {"total": len(rows), "items": [_serialize_delivery(r) for r in rows]}


@router.post("/deliveries/{delivery_id}/replay", summary="Replay a previous webhook delivery with a fresh signature")
def replay_webhook_delivery(
    delivery_id: str,
    _actor: str = Depends(require_write_auth),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    orig = db.get(WebhookDelivery, delivery_id)
    if orig is None:
        raise HTTPException(status_code=404, detail="Webhook delivery not found")

    secret = settings.webhook_secret or settings.api_key
    if orig.endpoint_id:
        ep = db.get(WebhookEndpoint, orig.endpoint_id)
        if ep is None:
            raise HTTPException(status_code=404, detail="Parent webhook endpoint no longer exists")
        secret = ep.secret

    new_id = str(uuid.uuid4())
    replayed_payload = dict(orig.payload_json or {})
    replayed_payload["delivery_id"] = new_id
    replayed_payload["replayed_from"] = orig.id
    replayed_payload["timestamp"] = datetime.now(UTC).isoformat()

    rec = WebhookDelivery(
        id=new_id,
        endpoint_id=orig.endpoint_id,
        target_url=orig.target_url,
        event_type=orig.event_type,
        document_id=orig.document_id,
        job_id=orig.job_id,
        status="pending",
        payload_json=replayed_payload,
    )
    db.add(rec)
    db.commit()

    deliver_webhook_record(db, rec, secret=secret, settings=settings)
    return _serialize_delivery(rec)
