"""Measure real LLM Cascade speed-up & API-call savings on a mixed 20-document batch.

Compares `always_llm` (use_cascade=False) vs `smart_cascade` (use_cascade=True) across:
  - 10 clean digital PDFs (where Layer 1 rules are high-confidence, grounded, and valid)
  - 5 held-out unseen layout docs (ERP / POS / tilted scans)
  - 5 real-world ICDAR 2019 SROIE receipts
Saves committed proof to eval/results/cascade_benchmark.json.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
for _p in (str(ROOT_DIR), str(BACKEND_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.config import get_settings  # noqa: E402
from app.pipeline.extractor import extract_invoice_from_pages  # noqa: E402
from app.pipeline.llm_providers import GeminiProvider  # noqa: E402
from app.pipeline.parsers.pdf_parser import split_pages_into_invoices  # noqa: E402
from app.pipeline.parsers.router import parse_file_bytes  # noqa: E402
from eval.run_eval import SCALAR_FIELDS, _compare_field  # noqa: E402

MANIFEST_PATH = ROOT_DIR / "eval" / "dataset" / "manifest.json"
DATASET_DIR = ROOT_DIR / "eval" / "dataset"
OUT_PATH = ROOT_DIR / "eval" / "results" / "cascade_benchmark.json"


def _run_mode(
    parsed_batch: list[tuple[dict[str, Any], list[Any]]],
    *,
    api_key: str,
    model: str,
    use_cascade: bool,
) -> dict[str, Any]:
    provider = GeminiProvider(api_key=api_key, model=model, max_retries=3, base_backoff_secs=2.0)
    t0 = time.perf_counter()
    correct_norm = 0
    total_fields = 0
    escalated_docs = 0
    skipped_docs = 0
    reasons: dict[str, int] = {}

    for doc_meta, groups in parsed_batch:
        gt = doc_meta["invoices"][0]
        ext = extract_invoice_from_pages(groups[0], llm_provider=provider, use_cascade=use_cascade)
        if ext.cascade_used_llm:
            escalated_docs += 1
        else:
            skipped_docs += 1
        r = ext.cascade_reason or "unknown"
        reasons[r] = reasons.get(r, 0) + 1

        for fname in SCALAR_FIELDS:
            gt_val = gt.get(fname)
            if gt_val is None:
                continue
            total_fields += 1
            pred_val = getattr(ext, fname).value
            _ex, norm_ok = _compare_field(fname, pred_val, gt_val)
            if norm_ok:
                correct_norm += 1

    wall_secs = round(time.perf_counter() - t0, 2)
    acc = round((correct_norm / max(1, total_fields)) * 100.0, 2)
    return {
        "use_cascade": use_cascade,
        "docs": len(parsed_batch),
        "llm_calls_made": provider.calls_made,
        "rate_limit_429_retries": provider.rate_limit_retries,
        "docs_escalated_to_llm": escalated_docs,
        "docs_served_by_rules_only": skipped_docs,
        "wall_time_secs": wall_secs,
        "mean_ms_per_doc": round((wall_secs * 1000.0) / max(1, len(parsed_batch)), 1),
        "field_normalized_accuracy_pct": acc,
        "cascade_reasons": reasons,
    }


def main() -> None:
    cfg = get_settings()
    if not cfg.gemini_api_key.strip():
        print(
            "[cascade] GEMINI_API_KEY not set; cannot run live Gemini cascade benchmark.",
            flush=True,
        )
        sys.exit(1)

    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    docs = manifest["documents"]
    batch = [
        *[d for d in docs if d["format"] == "pdf_digital"][:10],
        *[d for d in docs if d["format"] == "heldout_erp_pdf"][:3],
        *[d for d in docs if d["format"] == "heldout_pos_png"][:2],
        *[d for d in docs if d["format"] == "sroie_real_jpg"][:5],
    ]
    print(
        f"[cascade] Pre-parsing {len(batch)} mixed docs (10 clean digital + 5 held-out + 5 SROIE)...",
        flush=True,
    )
    parsed_batch = []
    for d in batch:
        fpath = DATASET_DIR / d["relative_path"]
        parsed = parse_file_bytes(fpath.read_bytes(), filename=fpath.name, render_preview_images=True)
        groups = split_pages_into_invoices(parsed.pages)
        parsed_batch.append((d, groups))

    print(f"[cascade] Running always_llm ({cfg.gemini_model})...", flush=True)
    res_always = _run_mode(
        parsed_batch,
        api_key=cfg.gemini_api_key,
        model=cfg.gemini_model,
        use_cascade=False,
    )
    print(f"[cascade] Running smart_cascade ({cfg.gemini_model})...", flush=True)
    res_cascade = _run_mode(
        parsed_batch,
        api_key=cfg.gemini_api_key,
        model=cfg.gemini_model,
        use_cascade=True,
    )

    speedup = round(res_always["wall_time_secs"] / max(0.01, res_cascade["wall_time_secs"]), 2)
    calls_saved_pct = round(
        ((res_always["llm_calls_made"] - res_cascade["llm_calls_made"]) / max(1, res_always["llm_calls_made"])) * 100.0,
        1,
    )
    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "model": cfg.gemini_model,
        "batch_composition": {
            "clean_digital_pdfs": 10,
            "heldout_unseen_layouts": 5,
            "real_world_sroie": 5,
            "total": len(batch),
        },
        "always_llm": res_always,
        "smart_cascade": res_cascade,
        "speedup_factor": speedup,
        "api_calls_saved_pct": calls_saved_pct,
    }
    OUT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("\n=== LLM CASCADE BENCHMARK ===", flush=True)
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    main()
