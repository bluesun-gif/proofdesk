"""Celery application configured with dedicated document-pipeline queues."""

from celery import Celery
from kombu import Queue

from app.config import get_settings

settings = get_settings()

PIPELINE_QUEUES = (
    Queue("default"),
    Queue("ingest"),
    Queue("ocr"),
    Queue("extract"),
    Queue("validate"),
    Queue("embed"),
    Queue("reconcile"),
)

celery_app = Celery(
    "proofdesk",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.tasks.health", "app.tasks.pipeline"],
)

celery_app.conf.update(
    task_default_queue="default",
    task_queues=PIPELINE_QUEUES,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_reject_on_worker_lost=True,
    broker_connection_retry_on_startup=True,
)


def _install_log_redaction(logger, *args, **kwargs) -> None:
    """Celery builds its own handlers; attach the same secret/PII redaction used by the API."""
    import logging

    from app.logging_config import PIIRedactionFilter

    redactor = PIIRedactionFilter()
    for handler in logger.handlers:
        handler.addFilter(redactor)
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


from celery.signals import after_setup_logger, after_setup_task_logger  # noqa: E402

after_setup_logger.connect(_install_log_redaction)
after_setup_task_logger.connect(_install_log_redaction)
