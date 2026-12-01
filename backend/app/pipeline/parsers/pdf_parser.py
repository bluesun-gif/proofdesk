"""PDF parser using pypdf (encryption/integrity) + pdfplumber (text/boxes) + pypdfium2 + RapidOCR."""

from __future__ import annotations

import io
import logging
import re
from typing import Any

import pdfplumber
import pypdf
import pypdfium2 as pdfium
from PIL import Image

from app.pipeline.ocr import OCREngine, get_ocr_engine
from app.pipeline.types import ParsedFileResult, ParsedPage, WordBox

logger = logging.getLogger(__name__)

_CID_GARBAGE_RE = re.compile(r"\(cid:\d+\)")
_INVOICE_NO_BOUNDARY_RE = re.compile(
    r"(?:invoice\s*(?:no\.?|number|#)|inv\s*(?:no\.?|#)|bill\s*(?:no\.?|#)|receipt\s*(?:no\.?|#))"
    r"\s*[:#\-]?\s*([A-Z0-9][A-Z0-9\-/]{2,32})",
    re.IGNORECASE,
)
_CONTINUED_RE = re.compile(r"\b(?:continued|cont\.|page\s+[2-9]\d*\s+of)\b", re.IGNORECASE)
_PAGE_ONE_RE = re.compile(r"\bpage\s+1\s+of\b", re.IGNORECASE)


def _is_garbage_or_empty_text(text: str) -> bool:
    """Return True when a PDF page text layer is empty, too sparse, or CID-corrupted."""
    stripped = text.strip()
    if len(stripped) < 20:
        return True
    cid_hits = len(_CID_GARBAGE_RE.findall(stripped))
    if cid_hits >= 3:
        return True
    alnum = sum(ch.isalnum() for ch in stripped)
    if alnum < 12 or (alnum / max(1, len(stripped))) < 0.25:
        return True
    return False


def _render_pdf_page_image(
    pdf_doc: pdfium.PdfDocument,
    page_index: int,
    dpi: int = 300,
) -> Image.Image:
    page = pdf_doc[page_index]
    try:
        bitmap = page.render(scale=dpi / 72.0)
        return bitmap.to_pil().convert("RGB")
    finally:
        page.close()


def _pil_to_png_bytes(img: Image.Image, max_width: int = 1240) -> bytes:
    out = img
    if img.width > max_width:
        ratio = max_width / float(img.width)
        out = img.resize((max_width, max(1, int(img.height * ratio))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def inspect_pdf_preflight(data: bytes) -> tuple[int, str | None]:
    """Fast PDF preflight check returning (page_count, failure_reason_or_None)."""
    if not data:
        return 0, "Empty PDF file (0 bytes)"
    try:
        reader = pypdf.PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            return 0, "PDF is password-protected / encrypted and cannot be read"
        num_pages = len(reader.pages)
        if num_pages == 0:
            return 0, "PDF contains 0 pages"
        return num_pages, None
    except Exception as exc:
        return 0, f"Corrupted or unreadable PDF structure: {exc}"


def render_single_pdf_page_png(data: bytes, page_number: int, dpi: int = 150) -> bytes:
    """Lazily render a single 1-indexed PDF page to PNG bytes for the Review Workspace."""
    pdfium_doc = pdfium.PdfDocument(data)
    try:
        idx = max(0, min(len(pdfium_doc) - 1, page_number - 1))
        img = _render_pdf_page_image(pdfium_doc, idx, dpi=dpi)
        return _pil_to_png_bytes(img)
    finally:
        pdfium_doc.close()


def parse_pdf_page_range(
    data: bytes,
    start_page: int,
    end_page: int,
    *,
    ocr_engine: OCREngine | None = None,
    render_preview_images: bool = False,
    ocr_dpi: int = 300,
) -> tuple[list[ParsedPage], list[str], int]:
    """Parse an inclusive 1-indexed slice of PDF pages with low memory footprint & failure isolation."""
    pages: list[ParsedPage] = []
    warnings: list[str] = []
    failed_count = 0

    pdfium_doc: pdfium.PdfDocument | None = None
    plumber_doc: Any = None

    try:
        try:
            plumber_doc = pdfplumber.open(io.BytesIO(data))
        except Exception as exc:
            warnings.append(f"pdfplumber open warning: {exc}")

        total_pages = len(plumber_doc.pages) if plumber_doc is not None else 0
        if total_pages == 0:
            try:
                pdfium_doc = pdfium.PdfDocument(data)
                total_pages = len(pdfium_doc)
            except Exception as exc:
                warnings.append(f"pypdfium2 open warning: {exc}")

        s_idx = max(0, start_page - 1)
        e_idx = min(total_pages, end_page)

        for idx in range(s_idx, e_idx):
            page_num = idx + 1
            try:
                page_width = 0.0
                page_height = 0.0
                text = ""
                words: list[WordBox] = []
                ocr_used = False
                ocr_conf: float | None = None
                preview_bytes: bytes | None = None

                if plumber_doc is not None and idx < len(plumber_doc.pages):
                    p_page = plumber_doc.pages[idx]
                    page_width = float(p_page.width or 0.0)
                    page_height = float(p_page.height or 0.0)
                    text = p_page.extract_text(layout=False) or ""
                    if not _is_garbage_or_empty_text(text):
                        raw_words = p_page.extract_words(
                            use_text_flow=True,
                            keep_blank_chars=False,
                        )
                        w_div = max(1.0, page_width)
                        h_div = max(1.0, page_height)
                        for rw in raw_words:
                            token = str(rw.get("text", "")).strip()
                            if not token:
                                continue
                            bbox = [
                                round(max(0.0, min(1.0, float(rw["x0"]) / w_div)), 5),
                                round(max(0.0, min(1.0, float(rw["top"]) / h_div)), 5),
                                round(max(0.0, min(1.0, float(rw["x1"]) / w_div)), 5),
                                round(max(0.0, min(1.0, float(rw["bottom"]) / h_div)), 5),
                            ]
                            words.append(
                                WordBox(
                                    text=token,
                                    page=page_num,
                                    bbox=bbox,
                                    confidence=1.0,
                                )
                            )
                    # Free pdfplumber per-page object caches to keep 1,000-page RAM flat
                    if hasattr(p_page, "flush_cache"):
                        p_page.flush_cache()

                if _is_garbage_or_empty_text(text):
                    if pdfium_doc is None:
                        pdfium_doc = pdfium.PdfDocument(data)
                    hi_img = _render_pdf_page_image(pdfium_doc, idx, dpi=ocr_dpi)
                    page_width = float(hi_img.width)
                    page_height = float(hi_img.height)
                    engine = ocr_engine or get_ocr_engine()
                    text, words, ocr_conf = engine.recognize(hi_img, page_number=page_num)
                    ocr_used = True
                    if render_preview_images:
                        preview_bytes = _pil_to_png_bytes(hi_img)
                elif render_preview_images:
                    if pdfium_doc is None:
                        pdfium_doc = pdfium.PdfDocument(data)
                    prev_img = _render_pdf_page_image(pdfium_doc, idx, dpi=150)
                    preview_bytes = _pil_to_png_bytes(prev_img)

                pages.append(
                    ParsedPage(
                        page_number=page_num,
                        width=page_width,
                        height=page_height,
                        text=text,
                        words=words,
                        ocr_used=ocr_used,
                        ocr_confidence=ocr_conf,
                        image_bytes=preview_bytes,
                        status="ok",
                    )
                )
            except Exception as page_exc:
                failed_count += 1
                msg = f"Page {page_num} failed to parse: {page_exc}"
                logger.warning(msg)
                warnings.append(msg)
                pages.append(
                    ParsedPage(
                        page_number=page_num,
                        status="failed",
                        error_message=str(page_exc)[:300],
                    )
                )
    finally:
        if plumber_doc is not None:
            plumber_doc.close()
        if pdfium_doc is not None:
            pdfium_doc.close()

    return pages, warnings, failed_count


def parse_pdf_bytes(
    data: bytes,
    ocr_engine: OCREngine | None = None,
    render_preview_images: bool = True,
    ocr_dpi: int = 300,
) -> ParsedFileResult:
    """Parse digital and scanned PDFs with per-page OCR fallback and page-level failure isolation."""
    num_pages, preflight_err = inspect_pdf_preflight(data)
    if preflight_err:
        return ParsedFileResult(
            detected_mime="application/pdf",
            status="failed",
            failure_reason=preflight_err,
        )

    pages, warnings, failed_count = parse_pdf_page_range(
        data,
        start_page=1,
        end_page=num_pages,
        ocr_engine=ocr_engine,
        render_preview_images=render_preview_images,
        ocr_dpi=ocr_dpi,
    )

    if failed_count == num_pages:
        return ParsedFileResult(
            detected_mime="application/pdf",
            page_count=num_pages,
            pages=pages,
            warnings=warnings,
            status="failed",
            failure_reason=f"All {num_pages} page(s) failed to parse",
        )

    status = "partial_success" if failed_count > 0 else "ok"
    return ParsedFileResult(
        detected_mime="application/pdf",
        page_count=num_pages,
        pages=pages,
        warnings=warnings,
        status=status,
    )


def _extract_page_invoice_marker(text: str) -> str | None:
    """Return normalized invoice number candidate found in the upper portion of a page."""
    top_slice = "\n".join(text.splitlines()[:25])
    m = _INVOICE_NO_BOUNDARY_RE.search(top_slice)
    if m:
        candidate = m.group(1).strip().upper()
        if any(ch.isdigit() for ch in candidate):
            return candidate
    return None


def split_pages_into_invoices(pages: list[ParsedPage]) -> list[list[ParsedPage]]:
    """Split a multi-page PDF into logical invoice page groups by detecting invoice boundaries."""
    valid_pages = [p for p in pages if p.status == "ok"]
    if len(valid_pages) <= 1:
        return [pages] if pages else []

    groups: list[list[ParsedPage]] = []
    current_group: list[ParsedPage] = []
    current_inv_no: str | None = None

    for page in pages:
        if page.status != "ok":
            # Keep failed pages attached to current group so page ranges stay contiguous
            if not current_group:
                current_group.append(page)
            else:
                current_group.append(page)
            continue

        marker = _extract_page_invoice_marker(page.text)
        top_lines = "\n".join(page.text.splitlines()[:12])
        has_header = bool(re.search(r"\b(invoice|tax invoice|receipt|credit note)\b", top_lines, re.I))
        is_continued = bool(_CONTINUED_RE.search(top_lines))
        is_page_one = bool(_PAGE_ONE_RE.search(top_lines))

        if not current_group:
            current_group = [page]
            current_inv_no = marker
            continue

        start_new = False
        if marker and current_inv_no and marker != current_inv_no:
            start_new = True
        elif is_page_one and has_header and not is_continued:
            start_new = True
        elif marker and not current_inv_no and has_header and not is_continued:
            start_new = True

        if start_new:
            groups.append(current_group)
            current_group = [page]
            current_inv_no = marker
        else:
            current_group.append(page)
            if not current_inv_no and marker:
                current_inv_no = marker

    if current_group:
        groups.append(current_group)

    return groups
