"""OpenCV scan preprocessing and RapidOCR ONNX CPU engine with word bounding boxes."""

from __future__ import annotations

import hashlib
import io
import logging
from abc import ABC, abstractmethod
from functools import lru_cache
from typing import Any

import cv2
import numpy as np
from PIL import Image

from app.pipeline.types import WordBox

logger = logging.getLogger(__name__)


class OCREngine(ABC):
    """Pluggable OCR interface (RapidOCR ONNX default; Tesseract optional)."""

    @abstractmethod
    def recognize(self, image: Image.Image, page_number: int) -> tuple[str, list[WordBox], float]:
        """Return (reading_order_text, normalised_word_boxes, mean_confidence)."""


def _estimate_skew_angle(gray: np.ndarray) -> float:
    """Estimate document skew angle in degrees on a fast downscaled copy."""
    h, w = gray.shape[:2]
    max_dim = max(h, w)
    work = gray
    if max_dim > 900:
        scale = 900.0 / float(max_dim)
        work = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    inv = cv2.bitwise_not(work)
    _, thresh = cv2.threshold(inv, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    coords = np.column_stack(np.where(thresh > 0))
    if len(coords) < 200:
        return 0.0
    rect = cv2.minAreaRect(coords[:, ::-1].astype(np.float32))
    angle = rect[-1]
    if angle < -45:
        angle = 90 + angle
    elif angle > 45:
        angle = angle - 90
    if 0.6 <= abs(angle) <= 15.0:
        return float(angle)
    return 0.0


def _rotate_bound(img: np.ndarray, angle: float) -> np.ndarray:
    h, w = img.shape[:2]
    center = (w / 2.0, h / 2.0)
    mat = cv2.getRotationMatrix2D(center, angle, 1.0)
    cos = abs(mat[0, 0])
    sin = abs(mat[0, 1])
    new_w = int((h * sin) + (w * cos))
    new_h = int((h * cos) + (w * sin))
    mat[0, 2] += (new_w / 2.0) - center[0]
    mat[1, 2] += (new_h / 2.0) - center[1]
    return cv2.warpAffine(
        img,
        mat,
        (new_w, new_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )


def preprocess_image_for_ocr(pil_image: Image.Image) -> tuple[np.ndarray, float]:
    """Restore skewed, low-res, washed-out, or noisy scans while preserving clean scans."""
    rgb = pil_image.convert("RGB")
    arr = np.array(rgb)
    h, w = arr.shape[:2]

    # 1. Normalize resolution: upscale tiny scans, cap oversized renders at 1800px for fast CPU OCR
    if min(w, h) < 950:
        scale = min(2.0, 1200.0 / max(1, min(w, h)))
        arr = cv2.resize(arr, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    elif max(w, h) > 1800:
        scale = 1800.0 / float(max(w, h))
        arr = cv2.resize(arr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)

    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)

    # 2. Deskew if noticeable scan tilt is detected
    skew = _estimate_skew_angle(gray)
    if abs(skew) >= 0.6:
        arr = _rotate_bound(arr, skew)
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)

    # 3. Assess image contrast & noise; apply CLAHE + mild denoise only when degraded
    p5, p95 = np.percentile(gray, [5, 95])
    contrast_span = float(p95 - p5)
    laplacian_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())

    if contrast_span < 160 or laplacian_var < 120:
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        enhanced = clahe.apply(gray)
        if laplacian_var > 400:
            enhanced = cv2.bilateralFilter(enhanced, d=5, sigmaColor=35, sigmaSpace=35)
        arr = cv2.cvtColor(enhanced, cv2.COLOR_GRAY2RGB)

    return arr, skew


def _group_boxes_to_reading_order(words: list[WordBox]) -> str:
    """Cluster normalized word boxes into visual lines (y-center) then sort left-to-right."""
    if not words:
        return ""

    enriched = []
    for wb in words:
        x0, y0, x1, y1 = wb.bbox
        yc = (y0 + y1) / 2.0
        lh = max(0.006, y1 - y0)
        enriched.append((yc, x0, lh, wb.text))

    enriched.sort(key=lambda item: (item[0], item[1]))

    lines: list[list[tuple[float, float, float, str]]] = []
    for item in enriched:
        yc, _, lh, _ = item
        if not lines:
            lines.append([item])
            continue
        prev_line = lines[-1]
        prev_yc = sum(p[0] for p in prev_line) / len(prev_line)
        tol = max(0.009, max(lh, prev_line[0][2]) * 0.65)
        if abs(yc - prev_yc) <= tol:
            prev_line.append(item)
        else:
            lines.append([item])

    output_lines: list[str] = []
    for line in lines:
        line.sort(key=lambda item: item[1])
        output_lines.append(" ".join(item[3] for item in line if item[3].strip()))
    return "\n".join(output_lines)


def _polygon_to_norm_bbox(poly: Any, width: int, height: int) -> list[float]:
    xs = [float(pt[0]) for pt in poly]
    ys = [float(pt[1]) for pt in poly]
    w = max(1.0, float(width))
    h = max(1.0, float(height))
    return [
        round(max(0.0, min(1.0, min(xs) / w)), 5),
        round(max(0.0, min(1.0, min(ys) / h)), 5),
        round(max(0.0, min(1.0, max(xs) / w)), 5),
        round(max(0.0, min(1.0, max(ys) / h)), 5),
    ]


class RapidOCREngine(OCREngine):
    """Primary Apache-2.0 CPU OCR engine using RapidOCR ONNX (PP-OCRv4)."""

    def __init__(self) -> None:
        from rapidocr import RapidOCR

        self._engine = RapidOCR()
        self._cache: dict[str, tuple[str, list[WordBox], float]] = {}

    def recognize(self, image: Image.Image, page_number: int) -> tuple[str, list[WordBox], float]:
        # Hash-keyed cache avoids re-running OCR on identical page images
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        digest = hashlib.sha256(buf.getvalue()).hexdigest()
        if digest in self._cache:
            cached_text, cached_words, cached_conf = self._cache[digest]
            re_paged = [w.model_copy(update={"page": page_number}) for w in cached_words]
            return cached_text, re_paged, cached_conf

        processed_rgb, _skew = preprocess_image_for_ocr(image)
        h, w = processed_rgb.shape[:2]

        result = self._engine(processed_rgb)
        boxes = getattr(result, "boxes", None)
        txts = getattr(result, "txts", None)
        scores = getattr(result, "scores", None)

        word_boxes: list[WordBox] = []
        confidences: list[float] = []

        if boxes is not None and txts is not None:
            score_list = list(scores) if scores is not None else [0.85] * len(txts)
            for poly, txt, score in zip(boxes, txts, score_list, strict=False):
                clean_txt = str(txt).strip()
                if not clean_txt:
                    continue
                conf = round(max(0.0, min(1.0, float(score))), 4)
                confidences.append(conf)
                norm_bbox = _polygon_to_norm_bbox(poly, w, h)
                word_boxes.append(
                    WordBox(
                        text=clean_txt,
                        page=page_number,
                        bbox=norm_bbox,
                        confidence=conf,
                    )
                )

        mean_conf = round(sum(confidences) / len(confidences), 4) if confidences else 0.0
        ordered_text = _group_boxes_to_reading_order(word_boxes)

        if len(self._cache) < 256:
            self._cache[digest] = (ordered_text, word_boxes, mean_conf)

        return ordered_text, word_boxes, mean_conf


@lru_cache(maxsize=1)
def get_ocr_engine() -> OCREngine:
    return RapidOCREngine()
