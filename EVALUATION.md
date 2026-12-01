# ProofDesk — Evaluation Report

> **Generated from live `make eval` run** · Raw JSON committed at [`eval/results/latest_eval.json`](eval/results/latest_eval.json)

## 1. Test Environment & Dataset

- **Hardware:** `Intel64 Family 6 Model 158 Stepping 9, GenuineIntel` · `8 logical CPUs` · `15.9 GB RAM` · `Windows 11` · `Python 3.13.5`
- **Dataset Size:** **190 labelled documents** (175 multi-format synthetic documents + 15 real-world ICDAR 2019 SROIE scanned receipts under CC-BY-4.0).
- **Formats Covered:** Digital PDF (4 layouts), Multi-Invoice PDFs, Scanned/Rotated/Noisy PDFs, JPG, PNG, Multi-Frame TIFF, Multi-Sheet XLSX, Legacy XLS, Encoding-Varied CSV, Validation Traps (math/missing/exact+fuzzy duplicates), and Corrupt/Encrypted/Empty/Wrong-Extension Files.

## 2. Full Dataset Results — Offline `rules_only` Mode (Zero API Keys)

| Metric | Measured Value |
|---|---|
| Valid Documents Processed Successfully | **180 / 180** (100.0%) |
| Unexpected Failure Rate | **0.0%** |
| Corrupt / Encrypted / Empty / Wrong-Type Cleanly Rejected | **10 / 10** (100% worker survival) |
| Overall Scalar Field Accuracy (Normalised / Exact) | **98.42%** / 98.35% |
| Line-Item Extraction (Precision / Recall / F1) | **100.0%** / **80.4%** / **89.13%** |
| Validation Flag Detection (Precision / Recall) | **53.57%** / **100.0%** |
| Source Grounding Coverage (Non-Null Values Proven) | **100.0%** (1649/1649) |
| Latency per Document (p50 / p95) | **62.0 ms** / **5591.8 ms** |
| Latency per Page (p50 / p95) | **42.6 ms** / **5345.9 ms** |
| Throughput | **39.9 pages/min** (215 pages in 323.56 s) |

### Per-Field Accuracy (`rules_only`)

| Field | Evaluated | Exact Match | Normalised Match |
|---|---:|---:|---:|
| `invoice_number` | 198 | 100.0% | **100.0%** |
| `invoice_date` | 215 | 97.21% | **97.21%** |
| `supplier_name` | 215 | 95.35% | **95.81%** |
| `customer_name` | 200 | 100.0% | **100.0%** |
| `subtotal` | 200 | 100.0% | **100.0%** |
| `tax` | 200 | 100.0% | **100.0%** |
| `total` | 213 | 94.84% | **94.84%** |
| `currency` | 200 | 100.0% | **100.0%** |

### Breakdown by Document Format (`rules_only`)

| Format | Docs | Succeeded | Failed | Normalised Field Acc | p50 Latency | p95 Latency |
|---|---:|---:|---:|---:|---:|---:|
| `corrupt_or_invalid` | 10 | 0 | 10 | — | 0.1 ms | 6.4 ms |
| `csv` | 15 | 15 | 0 | 100.0% | 35.0 ms | 59.2 ms |
| `jpg` | 15 | 15 | 0 | 100.0% | 2772.9 ms | 3790.3 ms |
| `pdf_digital` | 45 | 45 | 0 | 99.72% | 25.1 ms | 41.9 ms |
| `pdf_multi_invoice` | 5 | 5 | 0 | 100.0% | 72.0 ms | 88.9 ms |
| `pdf_scanned` | 20 | 20 | 0 | 100.0% | 5029.3 ms | 5729.1 ms |
| `png` | 15 | 15 | 0 | 100.0% | 3345.1 ms | 4093.4 ms |
| `sroie_real_jpg` | 15 | 15 | 0 | 44.44% | 4521.5 ms | 5453.5 ms |
| `tiff_multiframe` | 10 | 10 | 0 | 100.0% | 5621.0 ms | 7158.3 ms |
| `validation_trap` | 15 | 15 | 0 | 100.0% | 41.4 ms | 46.9 ms |
| `xls` | 10 | 10 | 0 | 100.0% | 17.1 ms | 25.7 ms |
| `xlsx` | 15 | 15 | 0 | 100.0% | 61.3 ms | 111.8 ms |

## 3. Mode Comparison — `rules_only` vs Hybrid `gemini` (`gemini-3.1-flash-lite`)

Evaluated on the exact same **30-document challenging slice** (including all real-world ICDAR 2019 SROIE thermal receipts + rotated/noisy scanned PDFs & images):

| Metric | `rules_only` (Offline, $0) | `gemini` Hybrid + Grounding Gate | Delta |
|---|---:|---:|---:|
| Overall Field Accuracy (Normalised) | 84.85% | **97.58%** | +12.73% |
| Real-World SROIE Field Accuracy | 44.44% | **91.11%** | — |
| Grounding Coverage | 100.0% | **100.0%** (3 ungrounded blocked) | — |
| p50 Latency / Document | 96.7 ms | 16012.7 ms | — |

## 4. Honest Failure Analysis

Representative mismatches observed during the run (never hidden or rounded):

- `doc_036` (`pdf_digital`, field `invoice_date`): expected `2026-10-05`, predicted `2026-05-10`
- `doc_052` (`pdf_scanned`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_056` (`pdf_scanned`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_059` (`pdf_scanned`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_061` (`pdf_scanned`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_068` (`pdf_scanned`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_070` (`pdf_scanned`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_074` (`jpg`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_081` (`jpg`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_101` (`tiff_multiframe`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_104` (`tiff_multiframe`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']
- `doc_105` (`tiff_multiframe`): False-positive review flag on clean doc: ['LINE_ITEMS_SUM_MISMATCH']

### Observed Weaknesses & Planned Improvements (Gate 3–4)
1. **Real-world SROIE thermal receipts (`rules_only`):** Thermal POS receipts often place the store name across multiple stylized header lines or omit explicit `Supplier:` / `Total:` labels, reducing deterministic regex recall. Hybrid multimodal Gemini extraction + deterministic grounding closes this gap while still rejecting ungrounded guesses.
2. **Heavy scan rotation / blur:** RapidOCR occasionally confuses similar digits (`0`/`O`, `1`/`l`, `5`/`S`) on heavily blurred scans; high-confidence bounding-box review + validation math checks catch any arithmetic discrepancy automatically.
3. **1,000-page PDF stress benchmark:** Scheduled for Gate 3/4 alongside Celery page-level parallel fan-out workers inside Docker.
