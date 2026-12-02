"""Typed data contracts shared across ingestion, OCR, extraction, grounding, and validation."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

ExtractionMethod = Literal["rule", "llm", "both", "spreadsheet", "manual"]
IssueSeverity = Literal["error", "warning"]


class WordBox(BaseModel):
    """A single token/span with normalised [x0, y0, x1, y1] coordinates in [0.0, 1.0]."""

    text: str
    page: int
    bbox: list[float]  # [x0, y0, x1, y1] normalized to page width/height
    confidence: float = 1.0


class ParsedPage(BaseModel):
    """Uniform per-page output produced by PDF and image/TIFF parsers."""

    page_number: int
    width: float = 0.0
    height: float = 0.0
    text: str = ""
    words: list[WordBox] = Field(default_factory=list)
    ocr_used: bool = False
    ocr_confidence: float | None = None
    image_bytes: bytes | None = Field(default=None, exclude=True)
    status: Literal["ok", "failed"] = "ok"
    error_message: str | None = None


class SpreadsheetCellProvenance(BaseModel):
    sheet: str
    row: int
    col: str
    cell_ref: str
    raw_value: str


class StructuredSpreadsheetInvoice(BaseModel):
    """One logical invoice parsed directly from XLSX/XLS/CSV sheets."""

    sheet_name: str
    row_start: int
    row_end: int
    fields: dict[str, Any] = Field(default_factory=dict)
    provenance: dict[str, SpreadsheetCellProvenance] = Field(default_factory=dict)
    line_items: list[dict[str, Any]] = Field(default_factory=list)
    raw_text: str = ""


class ParsedFileResult(BaseModel):
    """Output of Stage 1 ingestion across any of the 7 supported file formats."""

    detected_mime: str
    page_count: int = 0
    pages: list[ParsedPage] = Field(default_factory=list)
    spreadsheet_invoices: list[StructuredSpreadsheetInvoice] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    status: Literal["ok", "partial_success", "failed"] = "ok"
    failure_reason: str | None = None


class FieldSource(BaseModel):
    """Verifiable pointer back to the exact origin in the source document."""

    page: int | None = None
    bbox: list[float] | None = None  # [x0, y0, x1, y1] normalized [0..1]
    snippet: str | None = None
    cell_ref: str | None = None


class ExtractedField(BaseModel):
    """Single extracted invoice field with confidence, method, and proof."""

    value: Any = None
    confidence: float = 0.0
    source: FieldSource | None = None
    method: ExtractionMethod = "rule"
    ungrounded_reason: str | None = None
    currency_ambiguous: bool = False


class ExtractedLineItem(BaseModel):
    """Single extracted invoice line item with optional source bounding box."""

    line_index: int
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None
    currency: str | None = None
    confidence: float = 0.0
    source: FieldSource | None = None
    method: ExtractionMethod = "rule"
    ungrounded_reason: str | None = None


class InvoiceExtractionResult(BaseModel):
    """Complete structured extraction for one invoice record."""

    invoice_number: ExtractedField = Field(default_factory=ExtractedField)
    invoice_date: ExtractedField = Field(default_factory=ExtractedField)
    supplier_name: ExtractedField = Field(default_factory=ExtractedField)
    customer_name: ExtractedField = Field(default_factory=ExtractedField)
    subtotal: ExtractedField = Field(default_factory=ExtractedField)
    tax: ExtractedField = Field(default_factory=ExtractedField)
    total: ExtractedField = Field(default_factory=ExtractedField)
    currency: ExtractedField = Field(default_factory=ExtractedField)
    line_items: list[ExtractedLineItem] = Field(default_factory=list)
    overall_confidence: float = 0.0
    extraction_mode: str = "rules_only"
    llm_model: str | None = None
    cascade_used_llm: bool = False
    cascade_reason: str | None = None
    document_type: Literal["invoice", "receipt", "other"] = "invoice"
    document_type_confidence: float = 1.0
    document_type_signals: list[str] = Field(default_factory=list)

    def scalar_fields(self) -> dict[str, ExtractedField]:
        return {
            "invoice_number": self.invoice_number,
            "invoice_date": self.invoice_date,
            "supplier_name": self.supplier_name,
            "customer_name": self.customer_name,
            "subtotal": self.subtotal,
            "tax": self.tax,
            "total": self.total,
            "currency": self.currency,
        }

    def to_flat_values(self) -> dict[str, Any]:
        def _norm(val: Any) -> Any:
            if isinstance(val, Decimal):
                return str(val)
            if isinstance(val, date):
                return val.isoformat()
            return val

        return {
            "invoice_number": _norm(self.invoice_number.value),
            "invoice_date": _norm(self.invoice_date.value),
            "supplier_name": _norm(self.supplier_name.value),
            "customer_name": _norm(self.customer_name.value),
            "subtotal": _norm(self.subtotal.value),
            "tax": _norm(self.tax.value),
            "total": _norm(self.total.value),
            "currency": _norm(self.currency.value),
            "line_items": [
                {
                    "line_index": item.line_index,
                    "description": item.description,
                    "quantity": _norm(item.quantity),
                    "unit_price": _norm(item.unit_price),
                    "amount": _norm(item.amount),
                    "currency": item.currency,
                    "confidence": round(item.confidence, 4),
                    "source": item.source.model_dump() if item.source else None,
                    "ungrounded_reason": item.ungrounded_reason,
                }
                for item in self.line_items
            ],
        }


class ValidationIssueResult(BaseModel):
    rule_code: str
    severity: IssueSeverity
    field_name: str | None = None
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
