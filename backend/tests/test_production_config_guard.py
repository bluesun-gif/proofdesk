"""Production must refuse the documented development secrets."""

import secrets

import pytest
from pydantic import ValidationError

from app.config import Settings


def _strong(n: int = 48) -> str:
    return secrets.token_urlsafe(n)


def test_development_allows_dev_defaults():
    s = Settings(PROOFDESK_ENV="development")
    assert s.api_key == "proofdesk-dev-key-change-me"


def test_production_rejects_default_api_key_and_jwt_secret():
    with pytest.raises(ValidationError) as err:
        Settings(PROOFDESK_ENV="production", PROOFDESK_WEBHOOK_ALLOW_PRIVATE_URLS=False)
    msg = str(err.value)
    assert "PROOFDESK_API_KEY" in msg and "PROOFDESK_JWT_SECRET" in msg


def test_production_rejects_private_webhook_targets():
    with pytest.raises(ValidationError, match="ALLOW_PRIVATE_URLS"):
        Settings(
            PROOFDESK_ENV="production",
            PROOFDESK_API_KEY=_strong(),
            PROOFDESK_JWT_SECRET=_strong(),
            PROOFDESK_WEBHOOK_ALLOW_PRIVATE_URLS=True,
        )


def test_production_requires_webhook_secret_when_webhook_enabled():
    with pytest.raises(ValidationError, match="WEBHOOK_SECRET"):
        Settings(
            PROOFDESK_ENV="production",
            PROOFDESK_API_KEY=_strong(),
            PROOFDESK_JWT_SECRET=_strong(),
            PROOFDESK_WEBHOOK_ALLOW_PRIVATE_URLS=False,
            PROOFDESK_WEBHOOK_URL="https://hooks.example.com/proofdesk",
            PROOFDESK_WEBHOOK_SECRET="short",
        )


def test_production_accepts_strong_configuration():
    s = Settings(
        PROOFDESK_ENV="production",
        PROOFDESK_API_KEY=_strong(),
        PROOFDESK_JWT_SECRET=_strong(),
        PROOFDESK_WEBHOOK_ALLOW_PRIVATE_URLS=False,
    )
    assert s.proofdesk_env == "production"
