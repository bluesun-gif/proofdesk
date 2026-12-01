"""Image parser supporting JPG, PNG, and multi-frame TIFF files."""

from __future__ import annotations

import io
import logging

from PIL import Image, ImageSequence

from app.pipeline.ocr import OCREngine, get_ocr_engine
from app.pipeline.types import ParsedFileResult, ParsedPage

logger = logging.getLogger(__name__)


def _to_png_preview(img: Image.Image, max_width: int = 1240) -> bytes:
    rgb = img.convert("RGB")
    if rgb.width > max_width:
        ratio = max_width / float(rgb.width)
        rgb = rgb.resize((max_width, max(1, int(rgb.height * ratio))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    rgb.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def parse_image_bytes(
    data: bytes,
    detected_mime: str,
    ocr_engine: OCREngine | None = None,
    render_preview_images: bool = True,
) -> ParsedFileResult:
    """Decode JPG, PNG, or multi-frame TIFF and run OpenCV + RapidOCR per frame."""
    if not data:
        return ParsedFileResult(
            detected_mime=detected_mime,
            status="failed",
            failure_reason="Empty image file (0 bytes)",
        )

    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as exc:
        return ParsedFileResult(
            detected_mime=detected_mime,
            status="failed",
            failure_reason=f"Corrupted or unreadable image file: {exc}",
        )

    engine = ocr_engine or get_ocr_engine()
    pages: list[ParsedPage] = []
    warnings: list[str] = []
    failed_frames = 0

    try:
        frames = [frame.copy() for frame in ImageSequence.Iterator(img)]
    except Exception as exc:
        return ParsedFileResult(
            detected_mime=detected_mime,
            status="failed",
            failure_reason=f"Failed to iterate image frames: {exc}",
        )
    finally:
        img.close()

    if not frames:
        return ParsedFileResult(
            detected_mime=detected_mime,
            status="failed",
            failure_reason="Image contains 0 frames",
        )

    for idx, frame in enumerate(frames):
        page_num = idx + 1
        try:
            rgb = frame.convert("RGB")
            text, words, mean_conf = engine.recognize(rgb, page_number=page_num)
            preview = _to_png_preview(rgb) if render_preview_images else None
            pages.append(
                ParsedPage(
                    page_number=page_num,
                    width=float(rgb.width),
                    height=float(rgb.height),
                    text=text,
                    words=words,
                    ocr_used=True,
                    ocr_confidence=mean_conf,
                    image_bytes=preview,
                    status="ok",
                )
            )
        except Exception as exc:
            failed_frames += 1
            msg = f"Image frame {page_num} failed OCR: {exc}"
            logger.warning(msg)
            warnings.append(msg)
            pages.append(
                ParsedPage(
                    page_number=page_num,
                    status="failed",
                    error_message=str(exc)[:300],
                )
            )

    if failed_frames == len(frames):
        return ParsedFileResult(
            detected_mime=detected_mime,
            page_count=len(frames),
            pages=pages,
            warnings=warnings,
            status="failed",
            failure_reason=f"All {len(frames)} image frame(s) failed to process",
        )

    status = "partial_success" if failed_frames > 0 else "ok"
    return ParsedFileResult(
        detected_mime=detected_mime,
        page_count=len(frames),
        pages=pages,
        warnings=warnings,
        status=status,
    )
