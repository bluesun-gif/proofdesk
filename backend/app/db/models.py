"""Core ProofDesk relational + full-text + vector schema (12 tables)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

from app.db.base import Base

JSONVariant = JSON().with_variant(JSONB(), "postgresql")
TSVectorVariant = Text().with_variant(TSVECTOR(), "postgresql")
EmbeddingVectorVariant = JSON().with_variant(Vector(384), "postgresql")
UUIDVariant = String(36).with_variant(UUID(as_uuid=False), "postgresql")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _uuid_str() -> str:
    return str(uuid.uuid4())


class FileRecord(Base):
    __tablename__ = "files"

    id: Mapped[str] = mapped_column(UUIDVariant, primary_key=True, default=_uuid_str)
    sha256: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(512), unique=True, nullable=False)
    detected_mime: Mapped[str] = mapped_column(String(128), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    documents: Mapped[list[Document]] = relationship(back_populates="file", cascade="all, delete-orphan")
    pages: Mapped[list[Page]] = relationship(back_populates="file", cascade="all, delete-orphan")


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(UUIDVariant, primary_key=True, default=_uuid_str)
    file_id: Mapped[str] = mapped_column(
        UUIDVariant, ForeignKey("files.id", ondelete="CASCADE"), nullable=False, index=True
    )
    parent_document_id: Mapped[str | None] = mapped_column(
        UUIDVariant, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    invoice_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    page_start: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    page_end: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False, index=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    extraction_mode: Mapped[str] = mapped_column(String(32), default="rules_only", nullable=False)
    raw_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    search_tsv: Mapped[Any] = mapped_column(TSVectorVariant, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    file: Mapped[FileRecord] = relationship(back_populates="documents")
    extractions: Mapped[list[Extraction]] = relationship(back_populates="document", cascade="all, delete-orphan")
    validation_issues: Mapped[list[ValidationIssue]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )
    corrections: Mapped[list[Correction]] = relationship(back_populates="document", cascade="all, delete-orphan")
    embeddings: Mapped[list[Embedding]] = relationship(back_populates="document", cascade="all, delete-orphan")


class Page(Base):
    __tablename__ = "pages"
    __table_args__ = (UniqueConstraint("file_id", "page_number", name="uq_pages_file_page_num"),)

    id: Mapped[str] = mapped_column(UUIDVariant, primary_key=True, default=_uuid_str)
    file_id: Mapped[str] = mapped_column(
        UUIDVariant, ForeignKey("files.id", ondelete="CASCADE"), nullable=False, index=True
    )
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    width: Mapped[float | None] = mapped_column(Float, nullable=True)
    height: Mapped[float | None] = mapped_column(Float, nullable=True)
    text_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    word_boxes_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONVariant, nullable=True)
    ocr_used: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ocr_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    image_storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="ok", nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    file: Mapped[FileRecord] = relationship(back_populates="pages")


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(UUIDVariant, primary_key=True, default=_uuid_str)
    document_id: Mapped[str | None] = mapped_column(
        UUIDVariant, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    job_type: Mapped[str] = mapped_column(String(32), default="ingest", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False, index=True)
    total_pages: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    processed_pages: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_pages: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    celery_task_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    events: Mapped[list[JobEvent]] = relationship(back_populates="job", cascade="all, delete-orphan")


class JobEvent(Base):
    __tablename__ = "job_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(
        UUIDVariant, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    stage: Mapped[str] = mapped_column(String(48), nullable=False)
    level: Mapped[str] = mapped_column(String(16), default="info", nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    job: Mapped[Job] = relationship(back_populates="events")


class Extraction(Base):
    __tablename__ = "extractions"
    __table_args__ = (UniqueConstraint("document_id", "version", name="uq_extractions_doc_version"),)

    id: Mapped[str] = mapped_column(UUIDVariant, primary_key=True, default=_uuid_str)
    document_id: Mapped[str] = mapped_column(
        UUIDVariant, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    invoice_number: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    invoice_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    supplier_name: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    customer_name: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    subtotal: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    tax: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    total: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True, index=True)
    currency: Mapped[str | None] = mapped_column(String(12), nullable=True, index=True)
    fields_meta: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    overall_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64), default="system", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    document: Mapped[Document] = relationship(back_populates="extractions")
    line_items: Mapped[list[LineItem]] = relationship(back_populates="extraction", cascade="all, delete-orphan")


class LineItem(Base):
    __tablename__ = "line_items"

    id: Mapped[str] = mapped_column(UUIDVariant, primary_key=True, default=_uuid_str)
    extraction_id: Mapped[str] = mapped_column(
        UUIDVariant, ForeignKey("extractions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    line_index: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(12), nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_meta: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)

    extraction: Mapped[Extraction] = relationship(back_populates="line_items")


class ValidationIssue(Base):
    __tablename__ = "validation_issues"

    id: Mapped[str] = mapped_column(UUIDVariant, primary_key=True, default=_uuid_str)
    document_id: Mapped[str] = mapped_column(
        UUIDVariant, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    extraction_id: Mapped[str] = mapped_column(
        UUIDVariant, ForeignKey("extractions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    rule_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    field_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONVariant, nullable=True)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    document: Mapped[Document] = relationship(back_populates="validation_issues")


class Correction(Base):
    __tablename__ = "corrections"

    id: Mapped[str] = mapped_column(UUIDVariant, primary_key=True, default=_uuid_str)
    document_id: Mapped[str] = mapped_column(
        UUIDVariant, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    from_extraction_id: Mapped[str | None] = mapped_column(
        UUIDVariant, ForeignKey("extractions.id", ondelete="SET NULL"), nullable=True
    )
    to_extraction_id: Mapped[str] = mapped_column(
        UUIDVariant, ForeignKey("extractions.id", ondelete="CASCADE"), nullable=False
    )
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    changes_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    document: Mapped[Document] = relationship(back_populates="corrections")


class Embedding(Base):
    __tablename__ = "embeddings"

    id: Mapped[str] = mapped_column(UUIDVariant, primary_key=True, default=_uuid_str)
    document_id: Mapped[str] = mapped_column(
        UUIDVariant, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chunk_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    content_text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[Any] = mapped_column(EmbeddingVectorVariant, nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), default="BAAI/bge-small-en-v1.5", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    document: Mapped[Document] = relationship(back_populates="embeddings")


class Reconciliation(Base):
    __tablename__ = "reconciliations"

    id: Mapped[str] = mapped_column(UUIDVariant, primary_key=True, default=_uuid_str)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    source_a_label: Mapped[str] = mapped_column(String(128), nullable=False)
    source_b_label: Mapped[str] = mapped_column(String(128), nullable=False)
    source_a_doc_ids: Mapped[list[str]] = mapped_column(JSONVariant, default=list, nullable=False)
    source_b_doc_ids: Mapped[list[str]] = mapped_column(JSONVariant, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    summary_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    items: Mapped[list[ReconciliationItem]] = relationship(
        back_populates="reconciliation", cascade="all, delete-orphan"
    )


class ReconciliationItem(Base):
    __tablename__ = "reconciliation_items"

    id: Mapped[str] = mapped_column(UUIDVariant, primary_key=True, default=_uuid_str)
    reconciliation_id: Mapped[str] = mapped_column(
        UUIDVariant,
        ForeignKey("reconciliations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    match_status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    match_method: Mapped[str] = mapped_column(String(32), nullable=False)
    match_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    doc_a_id: Mapped[str | None] = mapped_column(
        UUIDVariant, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    doc_b_id: Mapped[str | None] = mapped_column(
        UUIDVariant, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    field_diffs: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)

    reconciliation: Mapped[Reconciliation] = relationship(back_populates="items")


class WebhookEndpoint(Base):
    __tablename__ = "webhook_endpoints"

    id: Mapped[str] = mapped_column(UUIDVariant, primary_key=True, default=_uuid_str)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    secret: Mapped[str] = mapped_column(String(255), nullable=False)
    events: Mapped[list[str]] = mapped_column(JSONVariant, default=list, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    deliveries: Mapped[list[WebhookDelivery]] = relationship(
        back_populates="endpoint", cascade="all, delete-orphan"
    )


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"

    id: Mapped[str] = mapped_column(UUIDVariant, primary_key=True, default=_uuid_str)
    endpoint_id: Mapped[str | None] = mapped_column(
        UUIDVariant,
        ForeignKey("webhook_endpoints.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    target_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    document_id: Mapped[str | None] = mapped_column(
        UUIDVariant, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False, index=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    signature_header: Mapped[str | None] = mapped_column(String(160), nullable=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    endpoint: Mapped[WebhookEndpoint | None] = relationship(back_populates="deliveries")


Index("ix_documents_search_tsv", Document.search_tsv, postgresql_using="gin")
