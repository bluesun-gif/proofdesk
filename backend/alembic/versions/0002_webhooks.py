"""Add webhook_endpoints and webhook_deliveries tables for outgoing HMAC webhooks.

Revision ID: 0002_webhooks
Revises: 0001_initial_schema
Create Date: 2026-12-02 00:00:00
"""

from __future__ import annotations

from alembic import op

from app.db import models  # noqa: F401
from app.db.models import WebhookDelivery, WebhookEndpoint

revision = "0002_webhooks"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    WebhookEndpoint.__table__.create(bind=bind, checkfirst=True)
    WebhookDelivery.__table__.create(bind=bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    WebhookDelivery.__table__.drop(bind=bind, checkfirst=True)
    WebhookEndpoint.__table__.drop(bind=bind, checkfirst=True)
