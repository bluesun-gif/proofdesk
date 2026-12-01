"""Spreadsheet & CSV parser (XLSX multi-sheet cached values, legacy XLS, encoding-sniffed CSV)."""

from __future__ import annotations

import csv
import io
import logging
import re
from collections.abc import Callable
from typing import Any

import charset_normalizer
import defusedxml
import openpyxl
import xlrd
from openpyxl.utils import get_column_letter

from app.pipeline.normalizers import normalize_text
from app.pipeline.types import (
    ParsedFileResult,
    SpreadsheetCellProvenance,
    StructuredSpreadsheetInvoice,
)

# Harden stdlib XML parsers before openpyxl parses XLSX archives
defusedxml.defuse_stdlib()

logger = logging.getLogger(__name__)

COLUMN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "invoice_number": (
        "invoice number",
        "invoice no",
        "invoice #",
        "inv no",
        "inv #",
        "inv num",
        "invoice id",
        "bill no",
        "bill #",
        "bill number",
        "doc no",
        "document no",
        "receipt no",
        "invoice_number",
    ),
    "invoice_date": (
        "invoice date",
        "date",
        "issue date",
        "date of issue",
        "bill date",
        "posting date",
        "doc date",
        "transaction date",
        "invoice_date",
    ),
    "supplier_name": (
        "supplier",
        "supplier name",
        "vendor",
        "vendor name",
        "seller",
        "merchant",
        "from",
        "issuer",
        "provider",
        "supplier_name",
    ),
    "customer_name": (
        "customer",
        "customer name",
        "client",
        "client name",
        "buyer",
        "bill to",
        "billed to",
        "recipient",
        "account",
        "customer_name",
    ),
    "subtotal": (
        "subtotal",
        "sub total",
        "sub-total",
        "net amount",
        "net total",
        "amount before tax",
        "taxable amount",
        "pretax",
    ),
    "tax": (
        "tax",
        "vat",
        "gst",
        "sales tax",
        "tax amount",
        "vat amount",
        "gst amount",
        "total tax",
    ),
    "total": (
        "total",
        "grand total",
        "invoice total",
        "total amount",
        "total due",
        "amount due",
        "gross amount",
        "gross total",
        "balance due",
    ),
    "currency": (
        "currency",
        "curr",
        "ccy",
        "currency code",
    ),
    "description": (
        "description",
        "item",
        "item description",
        "line description",
        "product",
        "service",
        "particulars",
        "details",
    ),
    "quantity": (
        "qty",
        "quantity",
        "units",
        "count",
        "hours",
    ),
    "unit_price": (
        "unit price",
        "rate",
        "price",
        "unit cost",
        "unit rate",
        "price each",
        "unit_price",
    ),
    "line_amount": (
        "line amount",
        "line total",
        "item total",
        "extended price",
        "ext price",
        "line_amount",
        "amount",
    ),
}


def _match_header_to_canonical(header: str) -> str | None:
    norm = normalize_text(header)
    if not norm:
        return None
    for canonical, synonyms in COLUMN_SYNONYMS.items():
        for syn in synonyms:
            if norm == normalize_text(syn):
                return canonical
    # Partial token match for headers like "Total (USD)" or "VAT 10%"
    for canonical, synonyms in COLUMN_SYNONYMS.items():
        for syn in synonyms:
            syn_norm = normalize_text(syn)
            if len(syn_norm) >= 4 and re.search(rf"\b{re.escape(syn_norm)}\b", norm):
                return canonical
    return None


def _detect_header_and_map(
    rows: list[list[Any]],
    llm_column_mapper: Callable[[list[str], list[list[str]]], dict[str, str]] | None = None,
) -> tuple[int, dict[str, int]]:
    """Find best header row in first 10 rows and return (header_row_index, {canonical: col_idx})."""
    best_row_idx = -1
    best_mapping: dict[str, int] = {}

    scan_limit = min(len(rows), 10)
    for r_idx in range(scan_limit):
        row = rows[r_idx]
        mapping: dict[str, int] = {}
        for c_idx, cell in enumerate(row):
            if cell is None:
                continue
            header_str = str(cell).strip()
            if not header_str:
                continue
            canonical = _match_header_to_canonical(header_str)
            if canonical and canonical not in mapping:
                mapping[canonical] = c_idx
        if len(mapping) > len(best_mapping):
            best_mapping = mapping
            best_row_idx = r_idx

    # Optional LLM fallback if deterministic synonyms found fewer than 2 known columns
    if len(best_mapping) < 2 and llm_column_mapper is not None and rows:
        for r_idx in range(min(len(rows), 5)):
            headers = [str(c).strip() for c in rows[r_idx] if c is not None and str(c).strip()]
            if len(headers) >= 3:
                sample_rows = [
                    [str(c) if c is not None else "" for c in row[: len(rows[r_idx])]]
                    for row in rows[r_idx + 1 : r_idx + 4]
                ]
                try:
                    llm_map = llm_column_mapper(headers, sample_rows)
                    resolved: dict[str, int] = {}
                    raw_headers = [str(c).strip() if c is not None else "" for c in rows[r_idx]]
                    for canonical, orig_header in llm_map.items():
                        if canonical in COLUMN_SYNONYMS and orig_header in raw_headers:
                            resolved[canonical] = raw_headers.index(orig_header)
                    if len(resolved) > len(best_mapping):
                        best_mapping = resolved
                        best_row_idx = r_idx
                except Exception as exc:
                    logger.warning("LLM spreadsheet column mapper fallback failed: %s", exc)
                break

    return best_row_idx, best_mapping


def _extract_invoices_from_sheet_rows(
    sheet_name: str,
    rows: list[list[Any]],
    llm_column_mapper: Callable[[list[str], list[list[str]]], dict[str, str]] | None = None,
) -> list[StructuredSpreadsheetInvoice]:
    header_idx, col_map = _detect_header_and_map(rows, llm_column_mapper=llm_column_mapper)
    if header_idx < 0 or len(col_map) < 2:
        return []

    has_line_cols = any(k in col_map for k in ("description", "quantity", "unit_price", "line_amount"))
    grouped: dict[str, StructuredSpreadsheetInvoice] = {}
    ordered_keys: list[str] = []

    header_fields = (
        "invoice_number",
        "invoice_date",
        "supplier_name",
        "customer_name",
        "subtotal",
        "tax",
        "total",
        "currency",
    )

    for offset, row in enumerate(rows[header_idx + 1 :], start=header_idx + 2):
        if not any(cell is not None and str(cell).strip() != "" for cell in row):
            continue

        def _get(field: str, _row: list[Any] = row, _offset: int = offset) -> tuple[Any, str | None]:
            c_idx = col_map.get(field)
            if c_idx is None or c_idx >= len(_row):
                return None, None
            val = _row[c_idx]
            if val is None or str(val).strip() == "":
                return None, None
            col_letter = get_column_letter(c_idx + 1)
            return val, f"{sheet_name}!{col_letter}{_offset}"

        inv_val, _ = _get("invoice_number")
        row_key = (
            f"inv::{str(inv_val).strip()}"
            if (inv_val is not None and has_line_cols)
            else f"row::{sheet_name}::{offset}"
        )

        # Avoid collapsing two distinct single-row invoices that share no line columns
        if row_key not in grouped:
            fields: dict[str, Any] = {}
            prov: dict[str, SpreadsheetCellProvenance] = {}
            raw_parts: list[str] = []

            for f_name in header_fields:
                val, ref = _get(f_name)
                if val is not None and ref is not None:
                    fields[f_name] = val
                    c_idx = col_map[f_name]
                    prov[f_name] = SpreadsheetCellProvenance(
                        sheet=sheet_name,
                        row=offset,
                        col=get_column_letter(c_idx + 1),
                        cell_ref=ref,
                        raw_value=str(val),
                    )
                    raw_parts.append(f"{f_name}: {val}")

            inv_record = StructuredSpreadsheetInvoice(
                sheet_name=sheet_name,
                row_start=offset,
                row_end=offset,
                fields=fields,
                provenance=prov,
                line_items=[],
                raw_text=" | ".join(raw_parts),
            )
            grouped[row_key] = inv_record
            ordered_keys.append(row_key)
        else:
            inv_record = grouped[row_key]
            inv_record.row_end = offset
            # Fill any missing header field from subsequent rows of the same invoice
            for f_name in header_fields:
                if f_name not in inv_record.fields:
                    val, ref = _get(f_name)
                    if val is not None and ref is not None:
                        c_idx = col_map[f_name]
                        inv_record.fields[f_name] = val
                        inv_record.provenance[f_name] = SpreadsheetCellProvenance(
                            sheet=sheet_name,
                            row=offset,
                            col=get_column_letter(c_idx + 1),
                            cell_ref=ref,
                            raw_value=str(val),
                        )

        if has_line_cols:
            desc_val, desc_ref = _get("description")
            qty_val, _ = _get("quantity")
            up_val, _ = _get("unit_price")
            amt_val, amt_ref = _get("line_amount")
            if any(v is not None for v in (desc_val, qty_val, up_val, amt_val)):
                inv_record.line_items.append(
                    {
                        "description": str(desc_val).strip() if desc_val is not None else None,
                        "quantity": qty_val,
                        "unit_price": up_val,
                        "amount": amt_val,
                        "cell_ref": desc_ref or amt_ref or f"{sheet_name}!A{offset}",
                        "snippet": " | ".join(str(v) for v in (desc_val, qty_val, up_val, amt_val) if v is not None),
                    }
                )
                inv_record.raw_text += (
                    f"\nLine: {desc_val or ''} qty={qty_val or ''} unit_price={up_val or ''} amount={amt_val or ''}"
                )

    return [grouped[k] for k in ordered_keys if grouped[k].fields or grouped[k].line_items]


def parse_xlsx_bytes(
    data: bytes,
    llm_column_mapper: Callable[[list[str], list[list[str]]], dict[str, str]] | None = None,
) -> ParsedFileResult:
    """Parse all sheets of an XLSX workbook reading ONLY cached values (zero macro/formula exec)."""
    mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if not data:
        return ParsedFileResult(detected_mime=mime, status="failed", failure_reason="Empty XLSX file")

    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        return ParsedFileResult(
            detected_mime=mime,
            status="failed",
            failure_reason=f"Corrupted or unreadable XLSX workbook: {exc}",
        )

    invoices: list[StructuredSpreadsheetInvoice] = []
    warnings: list[str] = []
    sheet_count = len(wb.sheetnames)
    try:
        for name in wb.sheetnames:
            try:
                ws = wb[name]
                rows = [list(r) for r in ws.iter_rows(values_only=True)]
                found = _extract_invoices_from_sheet_rows(
                    name,
                    rows,
                    llm_column_mapper=llm_column_mapper,
                )
                invoices.extend(found)
            except Exception as sheet_exc:
                warnings.append(f"Sheet '{name}' failed to parse: {sheet_exc}")
    finally:
        wb.close()

    if not invoices:
        return ParsedFileResult(
            detected_mime=mime,
            page_count=sheet_count,
            warnings=warnings,
            status="failed",
            failure_reason="No recognizable invoice header columns or data rows found in XLSX",
        )

    return ParsedFileResult(
        detected_mime=mime,
        page_count=sheet_count,
        spreadsheet_invoices=invoices,
        warnings=warnings,
        status="partial_success" if warnings else "ok",
    )


def parse_xls_bytes(
    data: bytes,
    llm_column_mapper: Callable[[list[str], list[list[str]]], dict[str, str]] | None = None,
) -> ParsedFileResult:
    """Parse all sheets of a legacy binary XLS workbook via xlrd."""
    mime = "application/vnd.ms-excel"
    if not data:
        return ParsedFileResult(detected_mime=mime, status="failed", failure_reason="Empty XLS file")

    try:
        wb = xlrd.open_workbook(file_contents=data)
    except Exception as exc:
        return ParsedFileResult(
            detected_mime=mime,
            status="failed",
            failure_reason=f"Corrupted or unreadable XLS workbook: {exc}",
        )

    invoices: list[StructuredSpreadsheetInvoice] = []
    warnings: list[str] = []
    for sheet in wb.sheets():
        try:
            rows: list[list[Any]] = []
            for r in range(sheet.nrows):
                row_vals: list[Any] = []
                for c in range(sheet.ncols):
                    cell = sheet.cell(r, c)
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        dt = xlrd.xldate_as_datetime(cell.value, wb.datemode)
                        row_vals.append(dt.date().isoformat())
                    else:
                        row_vals.append(cell.value)
                rows.append(row_vals)
            invoices.extend(
                _extract_invoices_from_sheet_rows(
                    sheet.name,
                    rows,
                    llm_column_mapper=llm_column_mapper,
                )
            )
        except Exception as sheet_exc:
            warnings.append(f"Sheet '{sheet.name}' failed to parse: {sheet_exc}")

    if not invoices:
        return ParsedFileResult(
            detected_mime=mime,
            page_count=wb.nsheets,
            warnings=warnings,
            status="failed",
            failure_reason="No recognizable invoice columns or rows found in XLS",
        )

    return ParsedFileResult(
        detected_mime=mime,
        page_count=wb.nsheets,
        spreadsheet_invoices=invoices,
        warnings=warnings,
        status="partial_success" if warnings else "ok",
    )


def parse_csv_bytes(
    data: bytes,
    llm_column_mapper: Callable[[list[str], list[list[str]]], dict[str, str]] | None = None,
) -> ParsedFileResult:
    """Parse CSV with encoding sniffing (charset-normalizer) and delimiter sniffing."""
    mime = "text/csv"
    if not data or not data.strip():
        return ParsedFileResult(detected_mime=mime, status="failed", failure_reason="Empty CSV file")

    best = charset_normalizer.from_bytes(data).best()
    encoding = best.encoding if best is not None else "utf-8"
    try:
        text = data.decode(encoding, errors="replace").lstrip("\ufeff")
    except Exception as exc:
        return ParsedFileResult(
            detected_mime=mime,
            status="failed",
            failure_reason=f"Could not decode CSV text: {exc}",
        )

    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel

    reader = csv.reader(io.StringIO(text), dialect=dialect)
    rows = [list(r) for r in reader if any(cell.strip() for cell in r)]
    if not rows:
        return ParsedFileResult(
            detected_mime=mime,
            status="failed",
            failure_reason="CSV contains no non-empty rows",
        )

    invoices = _extract_invoices_from_sheet_rows(
        "CSV",
        rows,
        llm_column_mapper=llm_column_mapper,
    )
    if not invoices:
        return ParsedFileResult(
            detected_mime=mime,
            page_count=1,
            status="failed",
            failure_reason="No recognizable invoice header columns found in CSV",
        )

    return ParsedFileResult(
        detected_mime=mime,
        page_count=1,
        spreadsheet_invoices=invoices,
        status="ok",
    )
