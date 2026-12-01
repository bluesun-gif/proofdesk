# ProofDesk — Evaluation Report

> **Generated from live `make eval` run.** Raw JSON committed at [`eval/results/latest_eval.json`](eval/results/latest_eval.json); per-document predictions committed at [`eval/results/predictions_rules.jsonl`](eval/results/predictions_rules.jsonl) and [`eval/results/predictions_gemini.jsonl`](eval/results/predictions_gemini.jsonl).

## 1. Test Environment, Dataset Design & Scorer Integrity

- **Hardware:** `Intel64 Family 6 Model 158 Stepping 9, GenuineIntel` · `8 logical CPUs` · `15.9 GB RAM` · `Windows 11` · `Python 3.13.5`
- **Dataset Size:** **275 labelled documents** split cleanly into **3 separate buckets** so synthetic templates cannot mask real-world errors:
  1. **In-Distribution Multi-Format Synthetic:** `140` docs across all 7 formats (digital PDF, multi-invoice PDF, scanned PDF, JPG, PNG, multi-frame TIFF, multi-sheet XLSX, XLS, CSV) + 15 validation traps + 10 corrupt/encrypted/empty/wrong-extension files.
  2. **Held-Out Unseen Synthetic Layouts:** `30` docs across 3 unseen layouts (ERP commercial statement PDF, POS thermal receipt PNG with `(65351-M)` & `GST @6%` traps, and heavily tilted/watermarked European scan PDF) — never tuned into Layer 1 regexes.
  3. **Real-World Public Receipts (ICDAR 2019 SROIE):** `105` scanned receipts from `jsdnrs/ICDAR2019-SROIE` (primary-source verified `CC-BY-4.0` on Hugging Face).
- **Zero Scorer Circularity:** All ground-truth dates are stored in canonical ISO `YYYY-MM-DD` (Malaysian SROIE `DD/MM/YYYY` converted explicitly at manifest generation); the scorer compares exact ISO dates directly without invoking ProofDesk's date parser on ground truth.

## 2. Headline Split Comparison — Offline `rules_only` Mode (Zero API Keys)

| Dataset Split | Docs | Evaluated Fields | Exact Match | Normalised Match | Line-Item F1 |
|---|---:|---:|---:|---:|---:|
| `heldout_unseen_layouts` | 30 | 240 | 45.0% | **45.0%** | 75.34% |
| `in_distribution_synthetic` | 140 | 1276 | 100.0% | **100.0%** | 89.3% |
| `real_world_sroie` | 105 | 315 | 58.41% | **61.59%** | — |

### Overall `rules_only` Metrics (All 275 Documents)

| Metric | Measured Value |
|---|---|
| Valid Documents Processed Successfully | **265 / 265** (100.0%) |
| Unexpected Failure Rate | **0.0%** |
| Corrupt / Encrypted / Empty / Wrong-Type Cleanly Rejected | **10 / 10** (100% worker survival) |
| Overall Scalar Field Accuracy (Normalised / Exact) | **86.18%** / 85.64% |
| Line-Item Extraction (Precision / Recall / F1) | **91.12%** / **82.23%** / **86.45%** |
| Validation Flag Detection (In-Dist Precision / Recall) | **100.0%** / **100.0%** |
| Source Grounding Coverage (Non-Null Values Proven) | **100.0%** (1898/1898) |
| Latency per Document (p50 / p95) | **4919.7 ms** / **11993.9 ms** |
| Latency per Page (p50 / p95) | **4740.8 ms** / **11993.9 ms** |
| Throughput | **14.2 pages/min** (295 pages in 1244.11 s) |

### Per-Field Accuracy (`rules_only`, All Splits Combined)

| Field | Evaluated | Exact Match | Normalised Match |
|---|---:|---:|---:|
| `invoice_number` | 188 | 84.04% | **84.04%** |
| `invoice_date` | 295 | 93.9% | **93.9%** |
| `supplier_name` | 295 | 70.85% | **74.24%** |
| `customer_name` | 190 | 89.47% | **89.47%** |
| `subtotal` | 190 | 89.47% | **89.47%** |
| `tax` | 190 | 89.47% | **89.47%** |
| `total` | 293 | 76.45% | **76.45%** |
| `currency` | 190 | 100.0% | **100.0%** |

### Breakdown by Document Format (`rules_only`)

| Format | Docs | Succeeded | Failed | Exact Acc | Normalised Acc | p50 Latency | p95 Latency |
|---|---:|---:|---:|---:|---:|---:|---:|
| `corrupt_or_invalid` | 10 | 0 | 10 | — | — | 0.2 ms | 33.5 ms |
| `csv` | 13 | 13 | 0 | 100.0% | 100.0% | 32.9 ms | 64.0 ms |
| `heldout_erp_pdf` | 10 | 10 | 0 | 25.0% | 25.0% | 87.9 ms | 111.2 ms |
| `heldout_pos_png` | 10 | 10 | 0 | 75.0% | 75.0% | 5053.9 ms | 6557.6 ms |
| `heldout_skewed_pdf` | 10 | 10 | 0 | 35.0% | 35.0% | 5737.6 ms | 7489.2 ms |
| `jpg` | 12 | 12 | 0 | 100.0% | 100.0% | 4017.8 ms | 6760.1 ms |
| `pdf_digital` | 30 | 30 | 0 | 100.0% | 100.0% | 159.2 ms | 362.1 ms |
| `pdf_multi_invoice` | 5 | 5 | 0 | 100.0% | 100.0% | 415.9 ms | 653.7 ms |
| `pdf_scanned` | 15 | 15 | 0 | 100.0% | 100.0% | 7431.3 ms | 21710.9 ms |
| `png` | 12 | 12 | 0 | 100.0% | 100.0% | 4180.8 ms | 7062.1 ms |
| `sroie_real_jpg` | 105 | 105 | 0 | 58.41% | 61.59% | 6916.3 ms | 12872.1 ms |
| `tiff_multiframe` | 8 | 8 | 0 | 100.0% | 100.0% | 7808.4 ms | 8542.8 ms |
| `validation_trap` | 15 | 15 | 0 | 100.0% | 100.0% | 48.6 ms | 63.2 ms |
| `xls` | 8 | 8 | 0 | 100.0% | 100.0% | 11.5 ms | 14.9 ms |
| `xlsx` | 12 | 12 | 0 | 100.0% | 100.0% | 39.8 ms | 80.8 ms |

## 3. Hard-Slice Comparison — `rules_only` vs Hybrid `gemini` (`gemini-3.1-flash-lite`)

Evaluated on the exact same **50-document hard slice** (first 35 real-world ICDAR 2019 SROIE thermal receipts + 15 held-out unseen layouts: 5 ERP + 5 POS + 5 heavily tilted scans):

| Metric | `rules_only` (Offline, $0) | `gemini` Hybrid + Grounding Gate | Delta |
|---|---:|---:|---:|
| Overall Hard-Slice Field Accuracy (Normalised) | 51.11% | **92.89%** | +41.78% |
| Real-World SROIE Receipts (35 docs) | 58.1% | **84.76%** | — |
| Held-Out Unseen Layouts (15 docs) | 45.0% | **100.0%** | — |
| Grounding Coverage | 100.0% | **100.0%** (5 ungrounded blocked to null) | — |
| p50 Latency / Document | 141.7 ms | 4262.4 ms | — |

## 4. Stress & Scaling Benchmarks (Measured on Live Docker Stack)

| Benchmark | Document Type | Pages Processed | Split Invoices | Throughput | Wall Time | Peak 5-Container RAM | Raw Proof |
|---|---|---:|---:|---:|---:|---:|---|
| **1,000 Digital Pages** | Digital PDF (text layer — no OCR) | 1000/1000 (0 failed) | 500 | **257.6 digital pages/min** | 232.93 s | 1168.5 MiB | `eval/results/stress_1000_page.json` |
| **200 Scanned OCR Pages** | Image-only PDF (100% RapidOCR CPU) | 200/200 (0 failed) | 100 | **9.9 scanned pages/min** | 1217.7 s | 2431.2 MiB | `eval/results/stress_200_scanned.json` |

- **Extrapolation to 1,000 Scanned OCR Pages (clearly labelled linear estimate):** At the measured `9.9 scanned pages/min` on 2 CPU Celery workers, 1,000 image-only scanned pages projects to **`101.0 min`** (or **`~25.2 min`** scaled horizontally to 8 CPU workers), with RAM staying bounded by `chunk_size=10`.

### Smart LLM Cascade Efficiency (`eval/results/cascade_benchmark.json`)

- **20-doc mixed batch** (10 clean digital PDFs + 5 held-out unseen + 5 real SROIE on `gemini-3.1-flash-lite`):
  - `always_llm`: `20/20` calls · `188.26 s` · `98.52%` norm acc.
  - `smart_cascade`: **`10/20` calls (`50.0%` API quota saved)** · `146.69 s` (**`1.28x` speed-up**) · `97.78%` norm acc.

## 5. Honest Failure Analysis

Representative mismatches from `predictions_rules.jsonl` (unfiltered):

- `ho_141` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `invoice_number`): expected `REF-4000`, predicted `None`
- `ho_141` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `supplier_name`): expected `Summit Hardware Group`, predicted `Summit Hardware Group | COMMERCIAL BILLING STATEMENT`
- `ho_141` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `customer_name`): expected `Evergreen Foods Corp.`, predicted `None`
- `ho_141` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `subtotal`): expected `415.00`, predicted `None`
- `ho_141` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `tax`): expected `41.50`, predicted `None`
- `ho_141` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `total`): expected `456.50`, predicted `None`
- `ho_142` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `invoice_number`): expected `REF-4001`, predicted `None`
- `ho_142` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `supplier_name`): expected `Crescent Office Supplies`, predicted `Crescent Office Supplies | COMMERCIAL BILLING STATEMENT`
- `ho_142` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `customer_name`): expected `Oak Street Hospitality`, predicted `None`
- `ho_142` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `subtotal`): expected `1632.00`, predicted `None`
- `ho_142` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `tax`): expected `244.80`, predicted `None`
- `ho_142` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `total`): expected `1876.80`, predicted `None`
- `ho_143` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `invoice_number`): expected `REF-4002`, predicted `None`
- `ho_143` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `supplier_name`): expected `Northwind Supply Co.`, predicted `Northwind Supply Co. | COMMERCIAL BILLING STATEMENT`
- `ho_143` (`heldout_unseen_layouts` / `heldout_erp_pdf`, field `customer_name`): expected `Starlight Apparel Co.`, predicted `None`

### Observed Weaknesses & Production Improvement Path
1. **Held-out unseen layouts & real-world SROIE thermal receipts (`rules_only`):** Deterministic regexes naturally drop on unlabelled ERP headers (`Booked On:`, `Settlement Balance`) and degraded thermal receipts; pairing rules with multimodal Gemini + the strict whole-token grounding gate lifts hard-slice accuracy dramatically while blocking ungrounded hallucinations.
2. **Line-item recall on rotated/noisy scans:** When RapidOCR misses a line item row on a heavily tilted scan, ProofDesk emits a non-blocking `LINE_ITEMS_SUM_MISMATCH` warning when header totals reconcile cleanly, and escalates to an `error` only when line items exceed the subtotal/total or header math disagrees.
3. **OCR faint-date visibility:** On degraded thermal receipts where RapidOCR drops a faded printed date, multimodal Gemini can read the image visually, but the strict text-grounding gate conservatively forces the field to `null` (`UNGROUNDED_FIELD`) rather than trusting an uncorroborated value — routing it safely to human review.
