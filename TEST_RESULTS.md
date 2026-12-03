# ProofDesk — Automated Test, Verification & Audit Results

All results below come from **real, locally executed runs** against the committed codebase (`main` branch, `2026-12-02`). No numbers are estimated or mocked except where a unit test explicitly stubs an external LLM or Celery `.delay()` broker for speed and determinism.

> **Latest run (2026-12-03, `main` @ `8be6740`):** host suite **122 passed, 0 failed** (99.89 s, Windows, Python 3.13.5). This adds the webhook/n8n tests from PR #2 and the production-config guard tests from PR #3; GitHub Actions CI (backend pytest, frontend build, compose validation) is green. `npm audit --omit=dev` reports 0 vulnerabilities and `pip-audit` reports none. The detailed tables below are the 2026-12-02 baseline (108 tests).

---

## 1. Summary Matrix

| Suite / Check | Environment | Command | Result | Duration |
| :--- | :--- | :--- | :--- | ---: |
| **Backend Linter** | Windows Host (Python 3.13.5) | `ruff check app tests ../eval` | **0 errors** (`All checks passed!`) | < 1 s |
| **Backend Unit & Integration Suite** | Windows Host (Python 3.13.5, SQLite isolated) | `pytest -q --tb=short` | **108 passed, 0 failed** | 50.77 s |
| **Backend Container Suite** | Linux Docker `proofdesk-api` (Python 3.12) | `docker exec proofdesk-api pytest -q --tb=short` | **107 passed, 1 skipped\*, 0 failed** | 49.39 s |
| **Frontend ESLint** | Node.js / Next.js 15.5.29 | `cd frontend && npm run lint` | **0 errors, 0 warnings** | ~2 s |
| **Frontend Production Build** | Node.js / Next.js 15.5.29 | `cd frontend && npm run build` | **10/10 routes built cleanly** | 15.0 s |
| **Compose Spec Validation** | Docker Compose v2 | `docker compose config --quiet` | **Exit 0** | < 1 s |
| **Live 5-Container Blocker Suite** | Docker Stack (Postgres + pgvector + Redis + Celery + Web) | `POST /documents` (20 files), `sroie_003`, `PATCH`, SSE | **All 5 blockers PASS** ([proof JSON](eval/results/gate3_blockers_verified.json)) | Live |
| **Responsive Header & UI Sweep** | Playwright Chromium vs live `http://localhost:3000` | 22 widths `768–1440 px` (32 px steps) + `390 px` mobile | **0 header overlaps, 0 overflows, 0 console errors** | Live |
| **275-Doc Evaluation Harness** | Offline `rules_only` + 50-doc Gemini Hard Slice | `python eval/run_eval.py` | **265/265 valid OK, 10/10 corrupt rejected, 100% grounding** | [EVALUATION.md](EVALUATION.md) |
| **1,000 Digital Pages Stress Run** | Live Docker (2 Celery CPU workers, `chunk_size=25`) | `python eval/stress_1000_page.py` | **1,000/1,000 pages, 500 split invoices, 257.6 p/min, 1,168.5 MiB peak** | 232.93 s |
| **200 Scanned OCR Pages Stress Run** | Live Docker (2 Celery CPU workers, RapidOCR @ 300 DPI) | `python eval/stress_200_scanned.py` | **200/200 scanned pages, 100 split invoices, 9.9 p/min, 2,431.2 MiB peak** | 1,217.7 s |
| **Python Dependency Audit** | `pip-audit --desc off` | Backend runtime + test deps | **0 CVEs (`No known vulnerabilities found`)** | [SECURITY.md](SECURITY.md) |
| **Frontend Dependency Audit** | `npm audit --omit=dev` | Production Node dependencies | **2 build-time PostCSS advisories documented** (zero runtime exposure) | [SECURITY.md](SECURITY.md) |
| **PII / Secret / Path Hygiene Scan** | All 164 git-visible files | Automated regex audit | **0 secrets, 0 personal emails/phones, 0 local machine paths** | < 1 s |

\* *The single skipped test inside the Linux Docker image (`test_sroie_003_real_image_file_extracts_436_20`) checks the real `X51005200931.jpg` receipt file in `eval/dataset/sroie_real/` (gitignored / excluded from the container build context). The companion test `test_sroie_003_exact_ocr_text_extracts_436_20_ignoring_gst_summary` runs and passes everywhere, and the real JPEG test passes on the host (101/101) and live against Docker (`gate3_blockers_verified.json`).*

---

## 2. Backend Test Suite Breakdown (108 Tests)

| Test Module | Tests | What It Verifies |
| :--- | ---: | :--- |
| `tests/test_api_vertical_slice.py` | 6 | End-to-end upload → extract → validate → PATCH correction → approve → audit log; `X-API-Key` & `Bearer JWT` auth; batch filters & pagination; upload size cap; zero-macro `.xlsx` cached-only reads; partial page failure isolation |
| `tests/test_fanout_and_cascade.py` | 10 | Sub Total / Excl. GST / Before Tax never taken as total; `(RM)` currency & no false `KWD` on shoe SKUs; letterhead ignores priced items; smart LLM cascade skips clean docs & escalates incomplete/low-OCR docs; Gemini `429` exponential backoff; inline page-level fan-out splitting & duplicate-hash guards; partial page failure (`partial_success`); corrupt PDF preflight + SSE events + lazy page rendering |
| `tests/test_gate3_fixes.py` | 4 | **20-file mixed PDF+CSV upload returns `HTTP 202` with `20 job_ids` in `< 2.0 s`**; exact OCR transcript & real `X51005200931.jpg` (`sroie_003`) extract `total = 436.20` (ignoring `GST SUMMARY`); selective `PATCH` marks **only** edited fields `method="manual"` while preserving untouched provenance; empty/unrecognised `PATCH` returns `HTTP 422` without creating empty versions |
| `tests/test_grounding_regressions.py` | 8 | Digit-fragment grounding block (`sroie_005`); non-monetary ID lines blocked from grounding amounts; locale-aware DMY vs MDY dates; decimal parser rejects percentages/registration codes/multi-numbers; supplier letterhead filters; MYR/Ringgit normalization; multi-number OCR line isolation; LLM hallucination fallback to grounded rules value |
| `tests/test_health.py` | 6 | `/healthz` payload & security headers; `/docs` OpenAPI availability; extraction mode auto-selection; magic-byte validation & path-traversal filename sanitization; sharded local storage isolation; all 12 ORM tables registered |
| `tests/test_non_invoice_gate.py` | 7 | Pre-extraction document-type classifier (`invoice` / `receipt` / `other`) on `fixtures/non_invoice_task.pdf`, business letter, CV/resume, and blank form (`NOT_AN_INVOICE` + `needs_review` + all 8 scalar fields `null` with reason `"document is not an invoice"`); strict party-name rejection of prose verbs/field-name lists (`"Extract"`, `"name, subtotal, tax, total"`); prose-only confidence cap (`<= 0.45` + `LOW_CONFIDENCE_FIELD`); zero misclassification on real receipts & missing-total invoices |
| `tests/test_pipeline.py` | 9 | Decimal/date/currency normalizers; digital PDF + multi-invoice splitting; RapidOCR on PNG/JPG/multi-frame TIFF; XLSX multi-sheet + XLS + CSV ingestion; grounding gate rejects hallucinated values; LLM timeout & invalid JSON fallback; LLM+rule agreement confidence boost; validation rules; corrupt/encrypted/empty/wrong-type rejection |
| `tests/test_providers_and_edge_cases.py` | 28 | Parametrized decimal parsing matrix; parametrized currency symbol/code matrix (`USD`, `EUR`, `GBP`, `MYR`, `BDT`, etc.); Ollama & OpenAI-compatible provider parsing/fallback; reconciliation tolerance & missing-side CSV export; fallback vector search & snippet highlighting; OpenAPI schema coverage of all blueprint endpoints; shared-prefix party bbox disambiguation |
| `tests/test_reconciliation.py` | 4 | Write-auth enforcement on reconciliation routes; PDF↔PDF exact/fuzzy/mismatch/missing matching; PDF↔Excel upload & CSV/XLSX export; PDF↔CSV currency-mismatch detection |
| `tests/test_search_and_metrics.py` | 7 | Keyword search + `<mark>` snippet highlighting; semantic cosine ranking; hybrid RRF fusion combining keyword & semantic ranks; structured filters (currency, status, issues, date, amount); manual correction triggers search re-indexing; live operational `/metrics` KPIs; `file_type` document filtering |
| `tests/test_validation_rules.py` | 19 | Clean invoice passes with 0 issues; each required field missing (`invoice_number`, `invoice_date`, `supplier_name`, `total`); ungrounded required (error) vs optional (warning); invalid numeric; non-positive total; negative amounts; line-item math tolerance; line-item sum mismatch; total math tolerance; implausible tax rate boundary; future invoice date timezone grace; currency mismatch/ambiguity; duplicate file hash self-exclusion; fuzzy duplicate date window; low-confidence field threshold |
| **Total** | **108** | **108/108 passing on host; 107 passed / 1 skipped on Linux Docker** |

### Raw Output — Host Run (`pytest -q --tb=short`)
```text
........................................................................ [ 66%]
....................................                                     [100%]
108 passed, 3 warnings in 50.77s
```

### Raw Output — Linux Docker Container (`docker exec proofdesk-api pytest -q --tb=short`)
```text
..................s..................................................... [ 66%]
....................................                                     [100%]
107 passed, 1 skipped, 3 warnings in 49.39s
```

### Raw Output — Backend Linter (`ruff check app tests ..\eval`)
```text
All checks passed!
```

---

## 3. Frontend Lint & Production Build Proof

### ESLint (`cd frontend && npm run lint`)
```text
> proofdesk-web@0.1.0 lint
> next lint

✔ No ESLint warnings or errors
```

### Production Build (`cd frontend && npm run build`)
```text
   ▲ Next.js 15.5.29

   Creating an optimized production build ...
 ✓ Compiled successfully in 15.0s
   Linting and checking validity of types ...
   Collecting page data ...
 ✓ Generating static pages (10/10)

Route (app)                                 Size  First Load JS
┌ ○ /                                    3.28 kB         109 kB
├ ○ /_not-found                            993 B         104 kB
├ ƒ /api/health                            127 B         103 kB
├ ƒ /api/proxy/[...path]                   127 B         103 kB
├ ○ /documents                           3.39 kB         110 kB
├ ○ /documents/[id]                      7.63 kB         114 kB
├ ○ /evaluation                          3.91 kB         107 kB
├ ○ /icon.svg                                0 B            0 B
├ ○ /reconcile                           4.13 kB         110 kB
├ ○ /search                              3.26 kB         109 kB
└ ○ /upload                              4.17 kB         110 kB
+ First Load JS shared by all             103 kB
```

---

## 4. Live 5-Container Verification & Regression Proof

Executed against the live Docker Compose stack (`proofdesk-api`, `proofdesk-worker`, `proofdesk-postgres`, `proofdesk-redis`, `proofdesk-web` in zero-key `rules_only` mode). Raw JSON committed at [`eval/results/gate3_blockers_verified.json`](eval/results/gate3_blockers_verified.json).

1. **Non-Blocking 20-File Async Upload (`HTTP 202` + Celery + SSE):**
   - 20 mixed files (`10` PDFs + `10` CSVs) uploaded in one `POST /api/v1/documents` request.
   - HTTP status: **`202 Accepted`**, wall time: **`0.75 s`** (requirement: `< 2.0 s`), `20/20` queued to Celery (`ingest` queue), `20/20` completed cleanly in background.
   - Upload UI live SSE progress & `"Open Review Workspace →"` links visually verified in [`docs/screenshots/gate3_ui/02_upload_live_sse_1440.png`](docs/screenshots/gate3_ui/02_upload_live_sse_1440.png).
2. **Real `sroie_003` Receipt (`X51005200931.jpg`) Offline Extraction:**
   - Uploaded live to Docker (`rules_only` mode, RapidOCR + rules + grounding, 6 SSE events):
     - `total = "436.20"` (grounded to `"Total (RM) : 436.20"` — NOT `411.50` from `(Excluded GST) Sub Total` or `GST SUMMARY`)
     - `subtotal = "411.50"`, `tax = "24.69"`, `currency = "MYR"`, `invoice_date = "2018-02-09"`, `supplier_name = "PERNIAGAAN ZHENG HUI"`
3. **Selective Manual Correction Provenance:**
   - `PATCH /api/v1/documents/{id}/extraction` changing only `total` produced `version = 2` where:
     - `total.method == "manual"` (`confidence = 1.0`)
     - All 5 untouched extracted fields (`invoice_date`, `supplier_name`, `subtotal`, `tax`, `currency`) preserved `method == "rule"`, their original confidences (`0.8859–0.9198`), and their original source proofs.
     - `overall_confidence == 0.9236` (honest mean, never hardcoded `1.0`).
4. **Header Collision & Console Error Sweep (`768 px` → `1440 px` in `32 px` steps + `390 px` mobile):**
   - Tested all **22 desktop/tablet widths** (`768, 800, 832, …, 1024, …, 1440 px`) via Playwright bounding-box overlap check: **`0` header collisions**, **`0` horizontal overflows**, **`0` console errors** (and `0` `/favicon.ico` 404s via `src/app/icon.svg`).
   - All 7 screens captured and inspected by eye across `1440 px`, `768 px`, and `390 px` in [`docs/screenshots/gate3_ui/`](docs/screenshots/gate3_ui/).
5. **Large-Scale Stress Benchmarks (Explicitly Distinguished):**
   - **1,000 Digital Pages (Text Layer — No OCR):** `232.93 s`, **`257.6 digital pages/min`**, `1,000/1,000` pages OK (`0` failed), `500` split invoices detected, `67` SSE events, **`1,168.5 MiB`** peak 5-container Docker RAM ([`eval/results/stress_1000_page.json`](eval/results/stress_1000_page.json)).
   - **200 Scanned OCR Pages (Image-Only JPEG PDF, 0 Text-Layer Chars, 100% RapidOCR @ 300 DPI):** Upload `HTTP 202` in `755.3 ms`, `1,217.7 s` wall time, **`9.9 scanned pages/min`** on 2 CPU workers (`chunk_size=10`), `200/200` pages OK (`0` failed), `100` split invoices detected, `54` SSE events, **`2,431.2 MiB`** peak 5-container Docker RAM. Clearly labelled linear extrapolation to 1,000 scanned pages: **`101.0 min` at 2 CPU workers** (`~25.2 min` at 8 CPU workers) ([`eval/results/stress_200_scanned.json`](eval/results/stress_200_scanned.json)).
6. **Smart LLM Cascade & Search / Reconciliation Proof:**
   - **Cascade (`gemini-3.1-flash-lite` vs always-LLM on 20 mixed docs):** **`50.0%` API calls saved** (`10` vs `20`), **`1.28×` speed-up**, `97.78%` vs `98.52%` normalized accuracy ([`eval/results/cascade_benchmark.json`](eval/results/cascade_benchmark.json)).
   - **Search (Keyword + Semantic + Hybrid RRF) & Reconciliation (PDF↔Excel + CSV/XLSX Export):** Verified live on PostgreSQL + `pgvector` across 507 docs ([`eval/results/gate3_search_reconcile_demo.json`](eval/results/gate3_search_reconcile_demo.json)).

---

## 5. Fresh-Clone Quickstart Test (Clean Empty Folder)

Executed word-for-word per [`README.md`](README.md) from committed `HEAD` (`d70fdc4`) into a clean empty temporary directory, with `GEMINI_API_KEY` unset (zero-key default) and fresh Docker volumes:

```bash
git clone <repo> <empty-dir>
cd <empty-dir>
cp .env.example .env
docker compose up -d --build
```

- **Cold-cache fresh-clone boot (first build in clean folder, full `pip install` + `npm install` + `next build` + Alembic migrations):** all 5 containers (`postgres`, `redis`, `api`, `worker`, `web`) reached `Up (healthy)` in **~7 min 35 s** (under the 10-minute bar, zero manual fixes).
- **Warm-cache fresh-clone boot + full end-to-end smoke test:**
  - `git clone`: `2.02 s`
  - `cp .env.example .env` + `docker compose up -d --build` → all 5 containers `Up (healthy)`: **`54.99 s`** (`57.47 s` total from clone).
  - **`GET http://localhost:8000/healthz`:** `HTTP 200` — `status: "ok"`, `extraction_mode: "rules_only"`, `database: "postgresql (pgvector enabled)"`, `redis: "connected"`, `worker: "1 worker(s) online"`.
  - **`GET http://localhost:8000/docs`:** `HTTP 200`.
  - **`GET http://localhost:3000`:** `HTTP 200`.
  - **Live end-to-end smoke upload on empty DB (`POST /api/v1/documents` with `fresh_smoke.csv`):**
    - Returned **`HTTP 202 Accepted`** in **`630.3 ms`** with `job_id`.
    - Celery worker processed asynchronously (`job_final_status: "succeeded"`).
    - `GET /api/v1/documents` returned `total: 1` (`INV-FRESH-001`, `Fresh Clone Supplies Ltd.`, `USD 440.00`).
    - `GET /api/v1/search?q=Fresh+Clone&mode=hybrid` returned `1` hit.
  - Temporary fresh-clone stack, volumes, and folder were torn down cleanly (`docker compose down -v`) after verification.

```text
NAME                 IMAGE                     COMMAND                  SERVICE    CREATED          STATUS                    PORTS
proofdesk-api        proofdesk-backend:local   "/app/entrypoint.sh …"   api        47 seconds ago   Up 38 seconds (healthy)   0.0.0.0:8000->8000/tcp, [::]:8000->8000/tcp
proofdesk-postgres   pgvector/pgvector:pg16    "docker-entrypoint.s…"   postgres   47 seconds ago   Up 46 seconds (healthy)   0.0.0.0:5432->5432/tcp, [::]:5432->5432/tcp
proofdesk-redis      redis:7-alpine            "docker-entrypoint.s…"   redis      47 seconds ago   Up 45 seconds (healthy)   0.0.0.0:6379->6379/tcp, [::]:6379->6379/tcp
proofdesk-web        proofdesk-web:local       "docker-entrypoint.s…"   web        46 seconds ago   Up 14 seconds (healthy)   0.0.0.0:3000->3000/tcp, [::]:3000->3000/tcp
proofdesk-worker     proofdesk-backend:local   "/app/entrypoint.sh …"   worker     47 seconds ago   Up 39 seconds (healthy)   8000/tcp
```
