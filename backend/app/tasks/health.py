"""Worker liveness verification task."""

from datetime import UTC, datetime

from app.celery_app import celery_app


@celery_app.task(name="proofdesk.health.ping", queue="default")
def ping() -> dict[str, str]:
    return {
        "status": "pong",
        "timestamp": datetime.now(UTC).isoformat(),
    }
