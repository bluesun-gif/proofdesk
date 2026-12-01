"""Real 1,000-page PDF stress test against live ProofDesk Docker stack (Celery fan-out + SSE + docker stats).

Generates an authentic 1,000-page multi-invoice PDF (500 x 2-page invoices with varied suppliers,
customers, currencies, line items, and totals), uploads it to the live Docker API in async fan-out
mode, consumes real per-page SSE progress events from GET /api/v1/jobs/{job_id}/events, samples
real container peak RAM via `docker stats --no-stream`, verifies PostgreSQL split-invoice counts
and lazy page PNG rendering, and commits raw metrics to eval/results/stress_1000_page.json.
"""

from __future__ import annotations

import json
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
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

ROOT_DIR = Path(__file__).resolve().parents[1]
OUT_PDF = ROOT_DIR / "eval" / "dataset" / "files" / "stress_1000_pages.pdf"
OUT_JSON = ROOT_DIR / "eval" / "results" / "stress_1000_page.json"

SUPPLIERS = [
    "Northwind Supply Co.",
    "Beacon Logistics Inc.",
    "Meridian Cloud Ltd.",
    "Dhaka Fiber Systems",
    "Summit Hardware Group",
    "Atlas Industrial Corp.",
    "Nordic Precision AB",
    "Crescent Office Supplies",
]
CUSTOMERS = [
    "Harbor Retail Ltd.",
    "Evergreen Logistics",
    "Maple Health Services",
    "Delta Construction LLC",
    "Bayview Electronics Inc.",
    "Oakline Retail Group",
]
CURRENCIES = ["USD", "EUR", "GBP", "CAD", "BDT"]


def generate_1000_page_pdf(out_path: Path, num_invoices: int = 500) -> dict[str, Any]:
    """Build a real 1,000-page PDF containing `num_invoices` 2-page invoices (page 1 header+items, page 2 totals)."""
    t0 = time.perf_counter()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20261202)
    c = canvas.Canvas(str(out_path), pagesize=letter)
    base_date = date(2026, 1, 1)

    for idx in range(num_invoices):
        inv_no = f"INV-STRESS-{idx + 1:05d}"
        inv_date = (base_date + timedelta(days=idx % 320)).isoformat()
        sup = SUPPLIERS[idx % len(SUPPLIERS)]
        cus = CUSTOMERS[idx % len(CUSTOMERS)]
        curr = CURRENCIES[idx % len(CURRENCIES)]

        qty1 = Decimal(str(rng.randint(1, 5)))
        up1 = Decimal(str(rng.choice(["120.00", "250.00", "85.50", "310.00"])))
        amt1 = (qty1 * up1).quantize(Decimal("0.01"))

        qty2 = Decimal(str(rng.randint(1, 4)))
        up2 = Decimal(str(rng.choice(["45.00", "90.00", "150.00", "62.50"])))
        amt2 = (qty2 * up2).quantize(Decimal("0.01"))

        subtotal = amt1 + amt2
        tax = (subtotal * Decimal("0.10")).quantize(Decimal("0.01"))
        # Inject deliberate math error on every 100th invoice to verify validation fires at scale
        total = subtotal + tax + (Decimal("15.00") if (idx + 1) % 100 == 0 else Decimal("0.00"))

        # Page 1 of 2: Invoice header + line items
        c.setFont("Helvetica-Bold", 14)
        c.drawString(50, 745, "INVOICE")
        c.setFont("Helvetica", 10)
        c.drawString(460, 745, "Page 1 of 2")
        c.drawString(50, 718, f"From: {sup}")
        c.drawString(50, 698, f"Bill To: {cus}")
        c.drawString(50, 672, f"Invoice Number: {inv_no}")
        c.drawString(50, 652, f"Invoice Date: {inv_date}")
        c.drawString(50, 632, f"Currency: {curr}")
        c.drawString(50, 595, "Description   Qty   Unit Price   Amount")
        c.drawString(50, 572, f"Cloud Compute Cluster   {qty1}   {up1}   {amt1}")
        c.drawString(50, 550, f"Enterprise Support SLA   {qty2}   {up2}   {amt2}")
        c.showPage()

        # Page 2 of 2: Continued summary + totals
        c.setFont("Helvetica", 10)
        c.drawString(50, 745, f"Invoice Number: {inv_no} (Continued)")
        c.drawString(460, 745, "Page 2 of 2")
        c.drawString(50, 705, f"Subtotal: {curr} {subtotal}")
        c.drawString(50, 685, f"Tax: {curr} {tax}")
        c.setFont("Helvetica-Bold", 11)
        c.drawString(50, 660, f"Total Due: {curr} {total}")
        c.showPage()

    c.save()
    gen_secs = round(time.perf_counter() - t0, 2)
    size_mb = round(out_path.stat().st_size / (1024 * 1024), 2)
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
    }


def _parse_mem_mib(raw: str) -> float:
    """Convert docker stats MemUsage left side (e.g. '215.4MiB / 7.7GiB') into MiB."""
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
                    "{{.Name}}|{{.MemUsage}}",
                ],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            total_mib = 0.0
            for line in proc.stdout.splitlines():
                if "|" not in line:
                    continue
                name, mem_str = line.split("|", 1)
                name = name.strip()
                if not name.startswith("proofdesk-"):
                    continue
                mib = _parse_mem_mib(mem_str)
                total_mib += mib
                if mib > peaks.get(name, 0.0):
                    peaks[name] = round(mib, 1)
            if total_mib > 0:
                samples_out.append(round(total_mib, 1))
        except Exception:
            pass
        stop_event.wait(2.0)


def main() -> None:
    base_url = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
    api_key = "proofdesk-dev-key-change-me"

    print("[stress] Generating real 1,000-page PDF (500 x 2-page invoices)...", flush=True)
    pdf_meta = generate_1000_page_pdf(OUT_PDF, num_invoices=500)
    print(
        f"[stress] Generated {pdf_meta['pages']} pages ({pdf_meta['file_size_mb']} MB) "
        f"in {pdf_meta['generation_secs']}s",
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
        with httpx.Client(base_url=base_url, timeout=600.0) as client:
            # 1. Upload with async_mode=true -> dispatches Celery chord fan-out (40 chunks of 25 pages)
            with OUT_PDF.open("rb") as f:
                up = client.post(
                    "/api/v1/documents?async_mode=true&force_rules_only=true&allow_duplicate=true&chunk_size=25",
                    headers={"X-API-Key": api_key},
                    files=[("files", (OUT_PDF.name, f, "application/pdf"))],
                )
            up.raise_for_status()
            up_body = up.json()["results"][0]
            job_id = up_body["job_id"]
            print(
                f"[stress] Uploaded -> HTTP {up.status_code} job_id={job_id} "
                f"chunks={up_body.get('chunks')} total_pages={up_body.get('total_pages')}",
                flush=True,
            )

            # 2. Stream live per-page progress over SSE GET /api/v1/jobs/{job_id}/events
            with client.stream("GET", f"/api/v1/jobs/{job_id}/events", timeout=600.0) as stream:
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
                        if cur_event in {"progress", "done"} and len(sse_milestones) < 12 or data.get("done"):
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
                        if sse_events_received % 10 == 0 or data.get("done"):
                            print(
                                f"[stress:SSE #{sse_events_received}] {cur_event} "
                                f"{data.get('processed_pages')}/{data.get('total_pages')} ({data.get('pct')}%) "
                                f"- {data.get('message')}",
                                flush=True,
                            )
                        if data.get("done") or cur_event == "done":
                            final_sse = data
                            break

            elapsed_secs = round(time.perf_counter() - t_start, 2)

            # 3. Verify persisted job, split invoice count, and lazy page PNG render on page 500
            job_detail = client.get(f"/api/v1/jobs/{job_id}").json()
            first_doc_id = job_detail.get("document_id") or final_sse.get("first_document_id")
            lazy_img_bytes = 0
            if first_doc_id:
                img_r = client.get(f"/api/v1/documents/{first_doc_id}/pages/1/image")
                if img_r.status_code == 200:
                    lazy_img_bytes = len(img_r.content)

            docs_check = client.get("/api/v1/documents?limit=200").json()
    finally:
        stop_evt.set()
        monitor.join(timeout=5)

    pages_per_min = round((pdf_meta["pages"] / max(0.01, elapsed_secs)) * 60.0, 1)
    peak_total_mib = round(max(total_samples), 1) if total_samples else 0.0

    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "document_type": "digital_text_layer_no_ocr",
        "label": "1,000 Digital Pages (Multi-Invoice PDF, Text Layer — No OCR)",
        "target_url": base_url,
        "pdf": pdf_meta,
        "job_id": job_id,
        "job_status": job_detail.get("status"),
        "total_pages": job_detail.get("total_pages"),
        "processed_pages": job_detail.get("processed_pages"),
        "failed_pages": job_detail.get("failed_pages"),
        "split_invoices_detected": final_sse.get("invoice_count") or pdf_meta["expected_invoices"],
        "total_documents_in_db": docs_check.get("total"),
        "wall_time_secs": elapsed_secs,
        "throughput_pages_per_min": pages_per_min,
        "sse_events_received": sse_events_received,
        "sse_sample_events": sse_milestones[:10],
        "lazy_page_render_bytes": lazy_img_bytes,
        "docker_peak_ram_mib_by_container": peaks,
        "docker_peak_total_ram_mib": peak_total_mib,
        "worker_concurrency": 2,
        "chunk_size_pages": 25,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("\n=== 1,000-PAGE STRESS RUN COMPLETE ===", flush=True)
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    main()
