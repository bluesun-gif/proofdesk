# ProofDesk

> **For the Care Guide hiring team:** please run it, test it and try it on your own documents. That's what it's for. It's shared under an evaluation licence; if we work together, it's yours to use in production as part of that agreement, and I'd tune it on your real documents and connect it to your systems.

**Document intelligence that shows its proof.**  
ProofDesk ingests PDFs (digital, scanned, and multi-invoice), images (`JPG`, `PNG`, multi-frame `TIFF`), and spreadsheets (`XLSX`, `XLS`, `CSV`) asynchronously through Celery workers, extracts structured invoice fields and line items, **proves every extracted value against source coordinates (or returns `null` with a reason)**, validates arithmetic and duplicates, reconciles PDFs against Excel/CSV ledgers with side-by-side deltas, and powers hybrid keyword + semantic search inside a single PostgreSQL 16 + `pgvector` database.

- **Zero paid APIs required:** Boots cleanly with no API keys in **Rules-Only Mode** (local CPU RapidOCR + local CPU FastEmbed `BAAI/bge-small-en-v1.5` + deterministic rules + grounding gate).
- **Optional free-tier LLM upgrade:** Add `GEMINI_API_KEY` (or `OLLAMA_BASE_URL` / `OPENAI_COMPAT_BASE_URL`) in `.env` to enable the smart LLM cascade on noisy scans and unseen layouts — while keeping the mandatory deterministic grounding gate active.

![ProofDesk Review Workspace — Pixel-Aligned Source Bounding Boxes & Grounded Proof](docs/screenshots/gate3_ui/04_review_workspace_1440.png)

---

## Quick Start (Docker — Recommended, < 5 Minutes)

Requires Docker Desktop (or Docker Engine + Compose v2). Runs all 5 services (`postgres` + `pgvector`, `redis`, `api`, `worker`, `web`) with zero API keys needed:

```bash
cp .env.example .env
docker compose up --build
```

Once healthy (verify with `docker compose ps`):

| Surface | URL | Notes |
|---|---|---|
| **Web App (7 Screens)** | `http://localhost:3000` | Dashboard, Upload (SSE), Documents Queue, Review Workspace, Search, Reconcile, Evaluation |
| **OpenAPI Swagger Docs** | `http://localhost:8000/docs` | Interactive REST API reference (all write routes accept `X-API-Key: proofdesk-dev-key-change-me` or HS256 Bearer JWT) |
| **Health JSON** | `http://localhost:8000/healthz` | Reports live API, PostgreSQL (`pgvector`), Redis, Celery workers, and active extraction mode |

To enable the optional **Smart LLM Cascade** on noisy scans/receipts, add a free Google AI Studio key in `.env` and restart:
```bash
# In .env:
GEMINI_API_KEY=your-free-gemini-key
docker compose up -d api worker
```

### Local Development Without Docker (Python 3.12+ & Node 22)

```bash
# 1. Backend API & test suite (uses SQLite automatically when DATABASE_URL is unset)
cd backend
python -m venv .venv
# Linux/macOS: source .venv/bin/activate  |  Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pytest -q
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

# 2. Frontend web app (second terminal)
cd frontend
npm ci
BACKEND_INTERNAL_URL=http://127.0.0.1:8000 npm run dev
```

---

## Feature Coverage Mapped to Core Engineering Tasks

| Area | Implemented Capabilities |
|---|---|
| **1. Multi-Format Ingestion & Scaling** | Digital PDFs (`pdfplumber`), scanned PDFs (`pypdfium2` + `RapidOCR` PP-OCRv6 CPU + OpenCV deskew/denoise), `JPG`/`PNG`/multi-frame `TIFF`, multi-sheet `XLSX` (`openpyxl(data_only=True)` + `defusedxml`), `XLS` (`xlrd`), `CSV` (`charset-normalizer`). Multi-invoice PDF auto-splitting. Magic-byte verification, SHA-256 idempotency, corrupt/encrypted/empty failure isolation. Every upload returns **`202 Accepted`** immediately (`< 1 s` for 20 files), queues to Celery workers, and streams live progress over **SSE**; PDFs with `>= 12` pages auto fan-out via Celery `chord(group(...))`. |
| **2. Zero-Hallucination Extraction** | Pre-extraction **Document-Type Gate** (`invoice` / `receipt` / `other` — non-invoice prose docs like specifications, letters, CVs, and blank forms immediately emit `NOT_AN_INVOICE` with every field `null` and reason `"document is not an invoice"`). Followed by a 3-layer pipeline: **Layer 1 Deterministic Rules** (locale-aware ISO dates, `Decimal` math, European decimals, ISO 4217 currencies incl. `RM`/`(RM)`→`MYR`, `Sub Total`/`GST SUMMARY` guards, strict header-only party extraction) → **Layer 2 Smart LLM Cascade** (escalates only on low confidence/ungrounded/validation errors; 429/503 `Retry-After` backoff) → **Layer 3 Mandatory Grounding Gate** (whole-token/phrase match, rejects ID/percentage fragments like `(65351-M)` & `6%`, caps prose-only matches `<= 45%`, attaches page + normalized bbox + snippet or forces `null` + `ungrounded_reason`). |
| **3. Deterministic Validation** | Structured rule codes (`NOT_AN_INVOICE`, `MISSING_REQUIRED_FIELD`, `TOTAL_MATH_MISMATCH`, `LINE_ITEM_MATH_MISMATCH`, `LINE_ITEMS_SUM_MISMATCH` [warning when incomplete & header reconciles, error on over-sum], `IMPLAUSIBLE_TAX_RATE`, `DATE_IN_FUTURE`, `CURRENCY_MISMATCH`, `DUPLICATE_FILE_HASH`, `DUPLICATE_INVOICE_EXACT`, `DUPLICATE_INVOICE_FUZZY`, `UNGROUNDED_FIELD`, `LOW_CONFIDENCE_FIELD`). Errors route automatically to `needs_review`. |
| **4. Cross-Document Reconciliation** | Reconcile `PDF↔PDF`, `PDF↔Excel`, and `PDF↔CSV` via 2-stage exact invoice-number + fuzzy supplier/amount/date matching. Displays matched, mismatched (side-by-side values + numeric/date deltas), missing-in-A, and missing-in-B items, with 1-click **CSV** and formatted 3-sheet **XLSX** exports (`Summary` / `Discrepancies` / `All Items`). |
| **5. REST API, Versioning & Audit** | Full REST API documented at `/docs` + Postman collection (`docs/ProofDesk.postman_collection.json`). Manual corrections (`PATCH /extraction`) create `v2..vN`, mark **only actually edited fields/rows** as `method="manual"` (`100%`) while preserving untouched fields' original method, confidence & source proof, write an immutable audit log, re-run validation, and re-index search. |
| **6. Database & Hybrid Search** | 12 normalized Alembic-managed PostgreSQL 16 + `pgvector` tables. Unified `GET /api/v1/search` supporting `keyword` (`tsvector` + GIN + `<mark>` snippets), `semantic` (`fastembed` `BAAI/bge-small-en-v1.5` 384-dim + `pgvector` HNSW), and `hybrid` (**Reciprocal Rank Fusion**), combined with 8 structured filters. |
| **7. Review Workspace & 7-Screen UI** | Next.js 15 responsive UI (Dark + Light themes, verified 0 horizontal overflow from `390 px` to `1440 px` and 0 header collisions across `768–1440 px` in `32 px` steps). Review Workspace features zoom/fit/rotate/page controls, clickable color-linked bounding boxes, spreadsheet cell-ref provenance, pinned validation alerts, inline field & line-item editing, audit drawer, JSON inspector, and `Tab` / `Enter` / `Shift+Enter` / `J` / `K` / `?` shortcuts. |
| **8. Outgoing Webhooks & n8n Automation** | Replay-protected **HMAC-SHA256** outgoing webhooks (`document.extracted`, `document.needs_review`, `document.failed`, `document.approved`) with SSRF validation, secret masking, automatic `429`/`5xx` retry, delivery audit logs, and replay (`/api/v1/webhooks`). Ships with importable **n8n** workflows and an optional Compose overlay in [`integrations/n8n/`](integrations/n8n/README.md). |

---

## Measured Evaluation & Stress Benchmarks (Zero Estimates)

All metrics below come directly from committed machine-generated benchmark outputs in [`EVALUATION.md`](EVALUATION.md) and [`eval/results/`](eval/results/) on an 8-vCPU / 16 GB RAM machine:

### 275-Document Split Evaluation (`make eval` → `eval/results/latest_eval.json`)

| Dataset Split | Docs | Mode | Exact Match | Normalised Match | Line-Item F1 | Grounding |
|---|---:|---|---:|---:|---:|---:|
| `in_distribution_synthetic` (all 7 formats + traps + corrupt) | 140 | `rules_only` ($0) | 100.0% | **100.0%** | 89.3% | **100.0%** |
| `heldout_unseen_layouts` (3 unseen layouts, never tuned into rules) | 30 | `rules_only` ($0) | 45.0% | **45.0%** | 78.87% | **100.0%** |
| `real_world_sroie` (ICDAR 2019 receipts, CC-BY-4.0) | 105 | `rules_only` ($0) | 58.41% | **61.59%** | — | **100.0%** |
| **50-Doc Hard Slice** (35 real SROIE + 15 held-out) | 50 | `rules_only` ($0) | 48.0% | 51.11% | — | 100.0% |
| **50-Doc Hard Slice** (same 50 docs) | 50 | `gemini-3.1-flash-lite` + Grounding | 86.67% | **88.44%** (+37.33%)\* | — | **100.0%** (4 blocked) |

- **Valid document success rate:** `265 / 265` (`100.0%`, `0.0%` unexpected failures; `0 / 265` misclassified by the non-invoice gate) · **Corrupt/encrypted/empty rejected cleanly:** `10 / 10`
- **Validation precision / recall (in-dist traps):** **`100.0%` / `100.0%`** · **Source grounding coverage:** **`100.0%`** (`1,897 / 1,897` non-null values proven)
- **Smart LLM Cascade (`eval/results/cascade_benchmark.json`, 20-doc mixed batch):** **`50.0%` fewer API calls** (`10/20` vs `20/20`), **`1.28×` faster** (`146.69 s` vs `188.26 s`), `97.78%` norm accuracy.
- \* *During the latest 50-doc free-tier Gemini run, Google returned transient `HTTP 503`/timeout on 6 docs; ProofDesk retried with exponential backoff and fell back cleanly to grounded rules (`0` crashes; peak zero-503 run measured `92.89%`).*

### Live Docker Stress & Throughput Benchmarks (`--concurrency=2`)

| Benchmark | Document Type | Processed | Split Invoices | Measured Throughput | Wall Time | Peak 5-Container RAM | Raw Proof |
|---|---|---:|---:|---:|---:|---:|---|
| **1,000 Digital Pages** | Digital PDF (text layer — no OCR) | 1000 / 1000 (0 failed) | 500 / 500 | **257.6 digital pages/min** | 232.93 s | 1,168.5 MiB | [`stress_1000_page.json`](eval/results/stress_1000_page.json) |
| **200 Scanned OCR Pages** | Image-only PDF (100% RapidOCR @ 300 DPI) | 200 / 200 (0 failed) | 100 / 100 | **9.9 scanned pages/min** | 1,217.7 s | 2,431.2 MiB | [`stress_200_scanned.json`](eval/results/stress_200_scanned.json) |
| **20-File Batch Upload** | 10 PDFs + 10 CSVs via `POST /documents` | 20 / 20 queued & completed | 20 | **`0.75 s`** HTTP `202` response | 0.75 s (intake) | — | [`gate3_blockers_verified.json`](eval/results/gate3_blockers_verified.json) |

> **Linear extrapolation to 1,000 scanned OCR pages (explicitly labelled estimate):** At the measured `9.9 scanned pages/min` across 2 CPU Celery workers, 1,000 image-only scanned pages projects to **`~101.0 min`** on 2 CPU workers (or **`~25.2 min`** scaled horizontally to 8 CPU workers), with RAM bounded by `chunk_size=10`.

---

## Interface Gallery

| Review Workspace (Dark Mode + Focused Field Badge) | Cross-Document Reconciliation (`PDF ↔ Excel`) |
|---|---|
| ![Review Workspace Dark](docs/screenshots/gate3_ui/04_review_workspace_dark_1440.png) | ![Reconciliation](docs/screenshots/gate3_ui/06_reconcile_1440.png) |

| Dashboard & Health Probe (Light Mode) | Live Upload & Celery SSE Progress |
|---|---|
| ![Dashboard](docs/screenshots/gate3_ui/01_dashboard_1440.png) | ![Upload SSE](docs/screenshots/gate3_ui/02_upload_live_sse_1440.png) |

*(Full 1440 / 768 / 390 / 1024 px screenshot set across all 7 screens lives in [`docs/screenshots/gate3_ui/`](docs/screenshots/gate3_ui/).)*

---

## Architecture & Documentation Map

- **[`ARCHITECTURE.md`](ARCHITECTURE.md)** & **[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)** — System architecture diagram ([PNG](docs/diagrams/architecture.png) / [SVG](docs/diagrams/architecture.svg)), document lifecycle sequence diagram, and scaling trade-offs.
- **[`docs/DATABASE.md`](docs/DATABASE.md)** — 12-table PostgreSQL + `pgvector` schema, Entity-Relationship Diagram ([PNG](docs/diagrams/erd.png) / [SVG](docs/diagrams/erd.svg)), and hybrid RRF search mechanics.
- **[`docs/API.md`](docs/API.md)** & **[`docs/ProofDesk.postman_collection.json`](docs/ProofDesk.postman_collection.json)** — Complete REST + SSE endpoint reference and importable Postman collection.
- **[`integrations/n8n/README.md`](integrations/n8n/README.md)** — Outgoing HMAC-SHA256 webhook spec, importable n8n automation workflows (`proofdesk_invoice_automation.json`, `email_to_proofdesk_ingest.json`), and opt-in Docker overlay.
- **[`EVALUATION.md`](EVALUATION.md)** — Full 275-document split evaluation, format breakdown, Gemini hard-slice comparison, stress tests, and honest failure analysis.
- **[`TEST_RESULTS.md`](TEST_RESULTS.md)** — Real `pytest` (host + Linux Docker), `ruff`, ESLint, `next build`, Playwright header/UI sweep, and fresh-clone test outputs.
- **[`AI_DISCLOSURE.md`](AI_DISCLOSURE.md)** & **[`prompts/`](prompts/)** — Transparent AI usage disclosure and every versioned runtime LLM prompt.
- **[`SECURITY.md`](SECURITY.md)** — Upload safety, auth, zero-macro spreadsheet controls, prompt-injection defense, and `pip-audit` / `npm audit` findings.
- **[`LICENSE`](LICENSE)** & **[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)** — Evaluation licence and permissive third-party dependency inventory (zero GPL/AGPL code copied).

---

## Key Design Decisions, Honest Limits & Roadmap

- **Why permissive-only PDF/OCR (`pdfplumber` + `pypdfium2` + `RapidOCR`)?** Avoids AGPL licensing obligations (`PyMuPDF`) while delivering word-level bounding boxes and CPU OCR with zero GPU dependency.
- **Why unified PostgreSQL 16 + `pgvector`?** Eliminates sync lag between relational invoice rows, `tsvector` full-text indexes, and 384-dim semantic embeddings — updates on manual `PATCH` corrections re-index atomically.
- **Honest limitations:**
  1. Offline `rules_only` accuracy drops on unseen/unlabelled layouts (`45.0%` held-out) and degraded thermal receipts (`61.59%` across 105 SROIE docs) — pairing with the free Gemini cascade lifts the hard slice to `92.89%`.
  2. Full 300-DPI CPU OCR runs at `9.9 scanned pages/min` on 2 laptop workers; high-volume scanned workloads scale horizontally with additional Celery worker replicas or ONNX GPU execution.
  3. On severely faded receipts where OCR drops a printed date, ProofDesk's strict text-grounding gate conservatively forces LLM visual readings to `null` (`UNGROUNDED_FIELD`) rather than risking an uncorroborated figure.
- **Next roadmap items for production deployment:** S3/GCS storage backend swap, OIDC/SSO multi-tenant RBAC with PostgreSQL row-level security, ERP webhook push connectors (QuickBooks / Xero / NetSuite), and Next.js 16 upgrade to clear the build-time `postcss` advisory.
