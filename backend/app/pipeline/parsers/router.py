"""Magic-byte dispatcher routing uploaded bytes to the right format parser."""

from __future__ import annotations

from collections.abc import Callable

from app.pipeline.ocr import OCREngine
from app.pipeline.parsers.image_parser import parse_image_bytes
from app.pipeline.parsers.pdf_parser import parse_pdf_bytes
from app.pipeline.parsers.spreadsheet_parser import (
    parse_csv_bytes,
    parse_xls_bytes,
    parse_xlsx_bytes,
)
from app.pipeline.types import ParsedFileResult
from app.security import detect_mime_from_bytes

SUPPORTED_MIMES = {
    "application/pdf",
    "image/jpeg",
    "image/png",
    "image/tiff",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel",
    "text/csv",
}


def parse_file_bytes(
    data: bytes,
    filename: str = "",
    ocr_engine: OCREngine | None = None,
    render_preview_images: bool = True,
    llm_column_mapper: Callable[[list[str], list[list[str]]], dict[str, str]] | None = None,
) -> ParsedFileResult:
    """Detect type strictly by magic bytes and invoke the matching format parser."""
    if not data:
        return ParsedFileResult(
            detected_mime="application/octet-stream",
            status="failed",
            failure_reason="Empty file (0 bytes)",
        )

    mime = detect_mime_from_bytes(data[:4096], filename=filename)
    if mime not in SUPPORTED_MIMES:
        return ParsedFileResult(
            detected_mime=mime or "application/octet-stream",
            status="failed",
            failure_reason=(
                f"Unsupported or mismatched file format (magic bytes did not match "
                f"PDF, JPG, PNG, TIFF, XLSX, XLS, or CSV; filename='{filename}')"
            ),
        )

    if mime == "application/pdf":
        return parse_pdf_bytes(
            data,
            ocr_engine=ocr_engine,
            render_preview_images=render_preview_images,
        )
    if mime in {"image/jpeg", "image/png", "image/tiff"}:
        return parse_image_bytes(
            data,
            detected_mime=mime,
            ocr_engine=ocr_engine,
            render_preview_images=render_preview_images,
        )
    if mime == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
        return parse_xlsx_bytes(data, llm_column_mapper=llm_column_mapper)
    if mime == "application/vnd.ms-excel":
        return parse_xls_bytes(data, llm_column_mapper=llm_column_mapper)
    if mime == "text/csv":
        return parse_csv_bytes(data, llm_column_mapper=llm_column_mapper)

    return ParsedFileResult(
        detected_mime=mime,
        status="failed",
        failure_reason=f"No parser registered for {mime}",
    )
