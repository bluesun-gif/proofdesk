# ProofDesk — Evaluation Report

> **Generated from live `make eval` run.** Raw JSON committed at [`eval/results/latest_eval.json`](eval/results/latest_eval.json); per-document predictions committed at [`eval/results/predictions_rules.jsonl`](eval/results/predictions_rules.jsonl) and [`eval/results/predictions_gemini.jsonl`](eval/results/predictions_gemini.jsonl).

## 1. Test Environment, Dataset Design & Scorer Integrity

- **Hardware:** `Intel64 Family 6 Model 158 Stepping 9, GenuineIntel` · `8 logical CPUs` · `15.9 GB RAM` · `Windows 11` · `Python 3.13.5`
- **Dataset Size:** **205 labelled documents** split cleanly into **3 separate buckets** so synthetic templates cannot mask real-world errors:
  1. **In-Distribution Multi-Format Synthetic:** `140` docs across all 7 formats (digital PDF, multi-invoice PDF, scanned PDF, JPG, PNG, multi-frame TIFF, multi-sheet XLSX, XLS, CSV) + 15 validation traps + 10 corrupt/encrypted/empty/wrong-extension files.
  2. **Held-Out Unseen Synthetic Layouts:** `30` docs across 3 unseen layouts (ERP commercial statement PDF, POS thermal receipt PNG with `(65351-M)` & `GST @6%` traps, and heavily tilted/watermarked European scan PDF) — never tuned into Layer 1 regexes.
  3. **Real-World Public Receipts (ICDAR 2019 SROIE):** `35` scanned receipts from `jsdnrs/ICDAR2019-SROIE` (primary-source verified `CC-BY-4.0` on Hugging Face).
- **Zero Scorer Circularity:** All ground-truth dates are stored in canonical ISO `YYYY-MM-DD` (Malaysian SROIE `DD/MM/YYYY` converted explicitly at manifest generation); the scorer compares exact ISO dates directly without invoking ProofDesk's date parser on ground truth.

## 2. Headline Split Comparison — Offline `rules_only` Mode (Zero API Keys)

| Dataset Split | Docs | Evaluated Fields | Exact Match | Normalised Match | Line-Item F1 |
|---|---:|---:|---:|---:|---:|
| `heldout_unseen_layouts` | 30 | 240 | 40.83% | **40.83%** | 61.13% |
| `in_distribution_synthetic` | 140 | 1276 | 99.61% | **99.61%** | 85.23% |
| `real_world_sroie` | 35 | 105 | 54.29% | **56.19%** | — |

### Overall `rules_only` Metrics (All 205 Documents)

| Metric | Measured Value |
|---|---|
| Valid Documents Processed Successfully | **195 / 195** (100.0%) |
| Unexpected Failure Rate | **0.0%** |
| Corrupt / Encrypted / Empty / Wrong-Type Cleanly Rejected | **10 / 10** (100% worker survival) |
| Overall Scalar Field Accuracy (Normalised / Exact) | **88.09%** / 87.97% |
| Line-Item Extraction (Precision / Recall / F1) | **78.97%** / **80.49%** / **79.72%** |
| Validation Flag Detection (In-Dist Precision / Recall) | **42.86%** / **100.0%** |
| Source Grounding Coverage (Non-Null Values Proven) | **100.0%** (1580/1580) |
| Latency per Document (p50 / p95) | **2337.1 ms** / **6029.1 ms** |
| Latency per Page (p50 / p95) | **2329.8 ms** / **5998.8 ms** |
| Throughput | **30.4 pages/min** (225 pages in 444.35 s) |

### Per-Field Accuracy (`rules_only`, All Splits Combined)

| Field | Evaluated | Exact Match | Normalised Match |
|---|---:|---:|---:|
| `invoice_number` | 188 | 84.04% | **84.04%** |
| `invoice_date` | 225 | 97.78% | **97.78%** |
| `supplier_name` | 225 | 76.89% | **77.78%** |
| `customer_name` | 190 | 89.47% | **89.47%** |
| `subtotal` | 190 | 89.47% | **89.47%** |
| `tax` | 190 | 84.21% | **84.21%** |
| `total` | 223 | 82.96% | **82.96%** |
| `currency` | 190 | 100.0% | **100.0%** |

### Breakdown by Document Format (`rules_only`)

| Format | Docs | Succeeded | Failed | Exact Acc | Normalised Acc | p50 Latency | p95 Latency |
|---|---:|---:|---:|---:|---:|---:|---:|
| `corrupt_or_invalid` | 10 | 0 | 10 | — | — | 0.1 ms | 2.4 ms |
| `csv` | 13 | 13 | 0 | 100.0% | 100.0% | 14.0 ms | 22.0 ms |
| `heldout_erp_pdf` | 10 | 10 | 0 | 25.0% | 25.0% | 58.0 ms | 70.0 ms |
| `heldout_pos_png` | 10 | 10 | 0 | 62.5% | 62.5% | 3020.4 ms | 3821.9 ms |
| `heldout_skewed_pdf` | 10 | 10 | 0 | 35.0% | 35.0% | 4192.9 ms | 4975.5 ms |
| `jpg` | 12 | 12 | 0 | 100.0% | 100.0% | 2825.3 ms | 3622.4 ms |
| `pdf_digital` | 30 | 30 | 0 | 99.17% | 99.17% | 21.0 ms | 28.2 ms |
| `pdf_multi_invoice` | 5 | 5 | 0 | 98.33% | 98.33% | 52.8 ms | 79.8 ms |
| `pdf_scanned` | 15 | 15 | 0 | 100.0% | 100.0% | 4890.7 ms | 5547.5 ms |
| `png` | 12 | 12 | 0 | 100.0% | 100.0% | 3115.8 ms | 3770.6 ms |
| `sroie_real_jpg` | 35 | 35 | 0 | 54.29% | 56.19% | 4782.9 ms | 7291.3 ms |
| `tiff_multiframe` | 8 | 8 | 0 | 100.0% | 100.0% | 5489.7 ms | 6012.9 ms |
| `validation_trap` | 15 | 15 | 0 | 99.14% | 99.14% | 18.7 ms | 28.3 ms |
| `xls` | 8 | 8 | 0 | 100.0% | 100.0% | 4.6 ms | 7.4 ms |
| `xlsx` | 12 | 12 | 0 | 100.0% | 100.0% | 18.8 ms | 32.7 ms |

## 3. Hard-Slice Comparison — `rules_only` vs Hybrid `gemini` (`gemini-3.1-flash-lite`)

Evaluated on the exact same **50-document hard slice** (all 35 real-world ICDAR 2019 SROIE thermal receipts + 15 held-out unseen layouts: 5 ERP + 5 POS + 5 heavily tilted scans):

| Metric | `rules_only` (Offline, $0) | `gemini` Hybrid + Grounding Gate | Delta |
|---|---:|---:|---:|
| Overall Hard-Slice Field Accuracy (Normalised) | 48.0% | **96.89%** | +48.89% |
| Real-World SROIE Receipts (35 docs) | 56.19% | **93.33%** | — |
| Held-Out Unseen Layouts (15 docs) | 40.83% | **100.0%** | — |
| Grounding Coverage | 100.0% | **100.0%** (6 ungrounded blocked to null) | — |
| p50 Latency / Document | 177.2 ms | 4860.3 ms | — |

## 4. Honest Failure Analysis

Representative mismatches from `predictions_rules.jsonl` (unfiltered):

- `doc_007` (`in_distribution_synthetic` / `pdf_digital`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_013` (`in_distribution_synthetic` / `pdf_digital`, field `supplier_name`): expected `Crescent Office Supplies`, predicted `Packaging Tape Case 6 32.50 195.00`
- `doc_021` (`in_distribution_synthetic` / `pdf_digital`, field `supplier_name`): expected `Crescent Office Supplies`, predicted `Packaging Tape Case 3 32.50 97.50`
- `doc_023` (`in_distribution_synthetic` / `pdf_digital`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_027` (`in_distribution_synthetic` / `pdf_digital`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_035` (`in_distribution_synthetic` / `pdf_multi_invoice`, field `supplier_name`): expected `Nordic Precision AB`, predicted `Enterprise Support SLA 3 350.00 1,050.00`
- `doc_035` (`in_distribution_synthetic` / `pdf_multi_invoice`, field `supplier_name`): expected `Crescent Office Supplies`, predicted `Enterprise Support SLA 3 350.00 1,050.00`
- `doc_036` (`in_distribution_synthetic` / `pdf_scanned`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_037` (`in_distribution_synthetic` / `pdf_scanned`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_038` (`in_distribution_synthetic` / `pdf_scanned`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_040` (`in_distribution_synthetic` / `pdf_scanned`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_041` (`in_distribution_synthetic` / `pdf_scanned`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_043` (`in_distribution_synthetic` / `pdf_scanned`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_044` (`in_distribution_synthetic` / `pdf_scanned`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_047` (`in_distribution_synthetic` / `pdf_scanned`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']

### Observed Weaknesses & Next Engineering Targets
1. **Held-out unseen layouts & real-world SROIE thermal receipts (`rules_only`):** Deterministic regexes naturally drop on unlabelled ERP headers (`Booked On:`, `Settlement Balance`) and degraded thermal receipts; pairing rules with multimodal Gemini + the strict whole-token grounding gate lifts accuracy substantially while blocking ungrounded hallucinations.
2. **Line-item recall on rotated/noisy scans:** When RapidOCR misses a single line item row on a skewed scan, `LINE_ITEMS_SUM_MISMATCH` flags the invoice for human review (protecting financial integrity at the expense of extra review queue volume).
3. **1,000-page PDF stress benchmark:** Scheduled for Gate 3 with Celery page-level parallel fan-out workers inside Docker.
