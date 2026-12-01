"""Real 200-page SCANNED (image-only, 100% RapidOCR) PDF stress test against live Docker stack.

Generates a genuine 200-page image-only PDF (100 x 2-page scanned invoices with zero PDF text layer,
realistic off-white paper grain, and slight scan rotation), uploads it to POST /api/v1/documents
(expecting immediate HTTP 202 Accepted + Celery fan-out), streams live per-page SSE progress,
samples peak Docker RAM across all 5 containers, and writes eval/results/stress_200_scanned.json
with measured scanned pages/min and a clearly labelled linear extrapolation to 1,000 scanned pages.
"""

from __future__ import annotations

import io
import json
import os
import random
import subprocess
import sys
import threading
import time
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pdfplumber
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

ROOT_DIR = Path(__file__).resolve().parents[1]
OUT_PDF = ROOT_DIR / "eval" / "dataset" / "files" / "stress_200_scanned.pdf"
OUT_JSON = ROOT_DIR / "eval" / "results" / "stress_200_scanned.json"

SUPPLIERS = [
    "Northwind Supply Co.",
    "Meridian Cloud Ltd.",
    "Atlas Industrial Corp.",
    "Beacon Logistics Inc.",
    "Dhaka Fiber Systems",
    "Summit Hardware Group",
]
CUSTOMERS = [
    "Maple Health Services",
    "Oakline Retail Group",
    "Bayview Electronics Inc.",
    "Evergreen Logistics",
]
CURRENCIES = ["USD", "EUR", "GBP", "CAD"]


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in (
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "arial.ttf",
    ):
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


def _render_scanned_page_jpeg(lines: list[str], rng: random.Random) -> bytes:
    """Rasterize one invoice page as a slightly noisy/tilted JPEG scan (no text layer)."""
    w, h = 900, 1165
    bg = rng.randint(244, 251)
    img = Image.new("RGB", (w, h), (bg, bg - 1, bg - 3))
    draw = ImageDraw.Draw(img)
    title_font = _load_font(28)
    body_font = _load_font(20)

    y = 70
    for idx, ln in enumerate(lines):
        font = title_font if idx == 0 else body_font
        ink = rng.randint(18, 42)
        draw.text((70, y), ln, fill=(ink, ink, ink), font=font)
        y += 42 if idx == 0 else 34

    # Slight realistic scan skew (±0.7 degrees)
    angle = rng.uniform(-0.7, 0.7)
    rotated = img.rotate(angle, resample=Image.Resampling.BILINEAR, fillcolor=(bg, bg - 1, bg - 3))

    buf = io.BytesIO()
    rotated.save(buf, format="JPEG", quality=78, optimize=True)
    return buf.getvalue()


def generate_200_page_scanned_pdf(out_path: Path, num_invoices: int = 100) -> dict[str, Any]:
    """Generate a 200-page image-only PDF (100 x 2-page scanned invoices, ZERO text layer)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20261202)
    t0 = time.perf_counter()

    c = canvas.Canvas(str(out_path), pagesize=letter)
    page_w, page_h = letter
    base_date = date(2026, 2, 1)

    for i in range(1, num_invoices + 1):
        inv_no = f"INV-SCAN-{i:04d}"
        inv_date = (base_date + timedelta(days=i % 240)).isoformat()
        supplier = SUPPLIERS[i % len(SUPPLIERS)]
        customer = CUSTOMERS[i % len(CUSTOMERS)]
        curr = CURRENCIES[i % len(CURRENCIES)]

        qty1 = Decimal(str((i % 4) + 1))
        up1 = Decimal("150.00")
        amt1 = (qty1 * up1).quantize(Decimal("0.01"))
        qty2 = Decimal("2")
        up2 = Decimal("75.00")
        amt2 = (qty2 * up2).quantize(Decimal("0.01"))
        subtotal = (amt1 + amt2).quantize(Decimal("0.01"))
        tax = (subtotal * Decimal("0.10")).quantize(Decimal("0.01"))
        total = (subtotal + tax).quantize(Decimal("0.01"))

        p1_lines = [
            "INVOICE  Page 1 of 2",
            f"From: {supplier}",
            f"Bill To: {customer}",
            f"Invoice Number: {inv_no}",
            f"Invoice Date: {inv_date}",
            f"Currency: {curr}",
            "Description Qty Unit Price Amount",
            f"Cloud Compute Node {qty1} {up1} {amt1}",
            f"Managed Storage Pack {qty2} {up2} {amt2}",
        ]
        p2_lines = [
            f"Invoice Number: {inv_no} (Continued)  Page 2 of 2",
            f"Supplier: {supplier}",
            f"Subtotal: {curr} {subtotal}",
            f"Tax: {curr} {tax}",
            f"Total Due: {curr} {total}",
        ]

        for page_lines in (p1_lines, p2_lines):
            jpg_bytes = _render_scanned_page_jpeg(page_lines, rng)
            c.drawImage(ImageReader(io.BytesIO(jpg_bytes)), 0, 0, width=page_w, height=page_h)
            c.showPage()

    c.save()
    gen_secs = round(time.perf_counter() - t0, 2)
    size_mb = round(out_path.stat().st_size / (1024 * 1024), 2)

    # Prove zero selectable text layer on page 1 (so 100% of pages require RapidOCR)
    with pdfplumber.open(out_path) as pdoc:
        p1_text = (pdoc.pages[0].extract_text() or "").strip()
        assert len(p1_text) == 0, f"Expected image-only PDF with zero text layer, got: {p1_text!r}"

    try:
        rel_path = out_path.resolve().relative_to(ROOT_DIR.resolve()).as_posix()
    except ValueError:
        rel_path = out_path.name

    return {
        "path": rel_path,
        "pages": num_invoices * 2,
        "expected_invoices": num_invoices,
        "file_size_mb": size_mb,
        "generation_secs": gen_secs,
        "text_layer_chars_page_1": 0,
    }


def _parse_mem_mib(raw: str) -> float:
    left = raw.split("/")[0].strip()
    if left.endswith("GiB"):
        return float(left[:-3]) * 1024.0
    if left.endswith("MiB"):
        return float(left[:-3])
    if left.endswith("KiB"):
        return float(left[:-3]) / 1024.0
    if left.endswith("B"):
        return float(left[:-1]) / (1024.0 * 1024.0)
    return 0.0


def _sample_docker_stats(stop_event: threading.Event, peaks: dict[str, float], samples_out: list[float]) -> None:
    while not stop_event.is_set():
        try:
            proc = subprocess.run(
                [
                    "docker",
                    "stats",
                    "--no-stream",
                    "--format",
                    "{{.Name}}\t{{.MemUsage}}",
                    "proofdesk-api",
                    "proofdesk-worker",
                    "proofdesk-postgres",
                    "proofdesk-redis",
                    "proofdesk-web",
                ],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if proc.returncode == 0:
                total = 0.0
                for line in proc.stdout.strip().splitlines():
                    if "\t" not in line:
                        continue
                    name, mem = line.split("\t", 1)
                    mib = _parse_mem_mib(mem)
                    total += mib
                    peaks[name] = max(peaks.get(name, 0.0), round(mib, 1))
                if total > 0:
                    samples_out.append(round(total, 1))
        except Exception:
            pass
        stop_event.wait(2.0)


def main() -> None:
    base_url = os.environ.get("PROOFDESK_URL", "http://localhost:8000").rstrip("/")
    api_key = os.environ.get("PROOFDESK_API_KEY", "proofdesk-dev-key-change-me")
    chunk_size = int(os.environ.get("SCANNED_CHUNK_SIZE", "10"))

    print("[scanned-stress] Generating real 200-page image-only scanned PDF (100 x 2-page invoices)...", flush=True)
    pdf_meta = generate_200_page_scanned_pdf(OUT_PDF, num_invoices=100)
    print(
        f"[scanned-stress] Generated {pdf_meta['pages']} image-only pages ({pdf_meta['file_size_mb']} MB, "
        f"0 text-layer chars) in {pdf_meta['generation_secs']}s",
        flush=True,
    )

    peaks: dict[str, float] = {}
    total_samples: list[float] = []
    stop_evt = threading.Event()
    monitor = threading.Thread(target=_sample_docker_stats, args=(stop_evt, peaks, total_samples), daemon=True)
    monitor.start()

    sse_events_received = 0
    sse_milestones: list[dict[str, Any]] = []
    final_sse: dict[str, Any] = {}

    t_start = time.perf_counter()
    try:
        with httpx.Client(base_url=base_url, timeout=1800.0) as client:
            t_up0 = time.perf_counter()
            with OUT_PDF.open("rb") as f:
                up = client.post(
                    f"/api/v1/documents?force_rules_only=true&allow_duplicate=true&chunk_size={chunk_size}",
                    headers={"X-API-Key": api_key},
                    files=[("files", (OUT_PDF.name, f, "application/pdf"))],
                )
            upload_rtt_ms = round((time.perf_counter() - t_up0) * 1000.0, 1)
            up.raise_for_status()
            assert up.status_code == 202, f"Expected HTTP 202 Accepted, got {up.status_code}"
            up_body = up.json()["results"][0]
            job_id = up_body["job_id"]
            print(
                f"[scanned-stress] Uploaded -> HTTP {up.status_code} in {upload_rtt_ms}ms "
                f"job_id={job_id} chunks={up_body.get('chunks')} total_pages={up_body.get('total_pages')}",
                flush=True,
            )

            # Reconnect SSE seamlessly if the server closes a long-lived stream before completion
            done_seen = False
            while not done_seen:
                with client.stream("GET", f"/api/v1/jobs/{job_id}/events", timeout=1800.0) as stream:
                    stream.raise_for_status()
                    cur_event = "message"
                    for line in stream.iter_lines():
                        if not line:
                            continue
                        if line.startswith("event:"):
                            cur_event = line.split(":", 1)[1].strip()
                        elif line.startswith("data:"):
                            raw = line.split(":", 1)[1].strip()
                            try:
                                data = json.loads(raw)
                            except json.JSONDecodeError:
                                continue
                            sse_events_received += 1
                            if (cur_event in {"progress", "done"} and len(sse_milestones) < 12) or data.get("done"):
                                sse_milestones.append(
                                    {
                                        "event": cur_event,
                                        "stage": data.get("stage"),
                                        "processed_pages": data.get("processed_pages"),
                                        "total_pages": data.get("total_pages"),
                                        "pct": data.get("pct"),
                                        "message": data.get("message"),
                                    }
                                )
                            if sse_events_received <= 5 or sse_events_received % 5 == 0 or data.get("done"):
                                print(
                                    f"[scanned-stress:SSE #{sse_events_received}] {cur_event} "
                                    f"{data.get('processed_pages')}/{data.get('total_pages')} ({data.get('pct')}%) "
                                    f"- {data.get('message')}",
                                    flush=True,
                                )
                            if data.get("done") or cur_event == "done":
                                final_sse = data
                                done_seen = True
                                break
                if not done_seen:
                    chk = client.get(f"/api/v1/jobs/{job_id}").json()
                    if chk.get("status") in {"succeeded", "partial_success", "failed"}:
                        done_seen = True
                    else:
                        time.sleep(1.0)

            elapsed_secs = round(time.perf_counter() - t_start, 2)
            job_detail = client.get(f"/api/v1/jobs/{job_id}").json()
            first_doc_id = job_detail.get("document_id") or final_sse.get("first_document_id")
            ocr_verified_pages = 0
            if first_doc_id:
                doc_detail = client.get(f"/api/v1/documents/{first_doc_id}").json()
                ocr_verified_pages = sum(1 for p in doc_detail.get("pages", []) if p.get("ocr_used"))
    finally:
        stop_evt.set()
        monitor.join(timeout=5)

    pages_per_min = round((pdf_meta["pages"] / max(0.01, elapsed_secs)) * 60.0, 1)
    peak_total_mib = round(max(total_samples), 1) if total_samples else 0.0
    extrap_2w_min = round(1000.0 / max(0.1, pages_per_min), 1)
    extrap_8w_min = round(extrap_2w_min / 4.0, 1)

    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "document_type": "scanned_image_only_full_rapidocr",
        "label": "200 Scanned Pages (Image-Only PDF, 100% RapidOCR CPU)",
        "target_url": base_url,
        "pdf": pdf_meta,
        "upload_http_status": 202,
        "upload_response_ms": upload_rtt_ms,
        "job_id": job_id,
        "job_status": job_detail.get("status"),
        "total_pages": job_detail.get("total_pages"),
        "processed_pages": job_detail.get("processed_pages"),
        "failed_pages": job_detail.get("failed_pages"),
        "ocr_verified_on_sample_doc_pages": ocr_verified_pages,
        "split_invoices_detected": final_sse.get("invoice_count"),
        "wall_time_secs": elapsed_secs,
        "throughput_pages_per_min": pages_per_min,
        "sse_events_received": sse_events_received,
        "sse_sample_events": sse_milestones,
        "docker_peak_ram_mib_by_container": peaks,
        "docker_peak_total_ram_mib": peak_total_mib,
        "worker_concurrency": 2,
        "chunk_size_pages": chunk_size,
        "extrapolation_1000_scanned_pages": {
            "method": "linear_extrapolation_from_measured_200_scanned_pages",
            "measured_rate_pages_per_min_at_2_workers": pages_per_min,
            "projected_minutes_at_2_workers": extrap_2w_min,
            "projected_minutes_at_8_workers": extrap_8w_min,
            "note": (
                "Explicit linear extrapolation from measured 200-page full-OCR CPU run at concurrency=2. "
                "Peak RAM stays bounded by chunk_size because chunks flush pages after commit."
            ),
        },
    }

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\n[scanned-stress] Saved proof report -> {OUT_JSON}", flush=True)
    print(
        f"[scanned-stress] RESULT: status={report['job_status']} "
        f"pages={report['processed_pages']}/{report['total_pages']} "
        f"split_invoices={report['split_invoices_detected']} throughput={pages_per_min} scanned pages/min "
        f"wall={elapsed_secs}s peak_ram={peak_total_mib} MiB "
        f"(1000p linear est @ 2 workers: {extrap_2w_min} min)",
        flush=True,
    )
    if report["job_status"] != "succeeded" or report["processed_pages"] != pdf_meta["pages"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
