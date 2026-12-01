# ProofDesk — Product & Engineering Blueprint

**Product:** **ProofDesk** — *Document intelligence that shows its proof*  
**Reference Evidence:** [`research/STUDY_REPORT.md`](STUDY_REPORT.md) · [`research/craft/CRAFT_REPORT.md`](craft/CRAFT_REPORT.md)  
**Gate 1 Status:** Backend scaffold + minimal live health page built first; full UI screens await Claude's approval of this blueprint.

---

## 1. Feature → Best Example → Their Gap → What ProofDesk Does

| Feature Area | Best Example(s) Studied | Their Concrete Gap | What ProofDesk Does Better |
|---|---|---|---|
| **Multi-Format Ingestion (Task 1)** | **Docling** (modular backends) · **Paperless-ngx** (preflight checks) | Docling requires ~2–3 GB PyTorch; Paperless-ngx has no spreadsheet/multi-invoice splitting. | Magic-byte type detection (`PDF, JPG, PNG, multi-frame TIFF, XLSX, XLS, CSV`), clean `BaseParser` per format, cached-value-only spreadsheet reads (zero macro execution, `defusedxml`), multi-sheet + encoding-sniffed CSV, corrupt/encrypted/zero-byte/oversized files fail cleanly with human-readable reasons. |
| **1,000-Page PDF Scalability (Task 1)** | **Google Doc AI** (splitter) · **Paperless-ngx** (Celery tasks) | Paperless-ngx runs one monolithic task per file; Google Doc AI charges per page in cloud; Azure lacks native webhooks. | Celery page-level fan-out (`group` + `chord`) processes pages in parallel with per-page SSE progress; invoice boundary detector splits multi-invoice PDFs into separate invoice records; partial-page resilience (corrupt page 412 logs warning without killing pages 1–411, 413–1000). |
| **OCR & Poor-Scan Recovery (Task 1)** | **RapidOCR** (ONNX PP-OCRv4) · **Real5-OmniDocBench** insights | PaddleOCR/docTR pull GBs of Paddle/Torch; raw OCR drops sharply on skewed/noisy scans. | Fast digital text layer first (`pdfplumber` + `pypdfium2`); fallback to 300 DPI render + OpenCV preprocessing (deskew, denoise, CLAHE contrast, binarise, small-text upscale) → **`RapidOCR` ONNX CPU** (`return_word_box=True`, per-word confidence), cached per file hash; optional Tesseract behind `OCREngine` interface. |
| **AI Field & Line-Item Extraction (Task 2)** | **invoice2data** (schema + rules) · **Unstract** (output/highlight model) · **arXiv:2509.04469** (multimodal Gemini) | Unstract disables highlights & verification by default and doubles LLM cost; Docling-to-Markdown caps accuracy at ~85%/~47%; pure LLMs hallucinate digits. | **3-layer pipeline:** (1) Offline layout-aware rules + `Decimal`/ISO-8601/ISO-4217 normalisers (`rules-only` mode works with zero keys); (2) Pluggable LLM (`Gemini free tier` / `Ollama` / `OpenAI-compatible`, `temperature=0`, strict Pydantic JSON Schema, sending text+coords AND page image on scanned/ambiguous pages); (3) **Mandatory deterministic grounding check** returning `{value, confidence, source: {page, bbox, snippet}, method}` or `null` + `ungrounded_reason`. Versioned prompts in `prompts/`. |
| **Financial & Duplicate Validation (Task 3)** | **Docsumo** (math/dup checks) · **Sparrow** (validation pass) | Sparrow validates via an LLM call (non-deterministic); Azure/Mindee omit business validation; Docsumo hides rule config. | Deterministic `Decimal` rules engine with severity (`error` / `warning`) & rule codes: missing required fields, non-numeric/negative amounts, `Σ line_items ≠ subtotal`, `subtotal + tax ≠ total` (configurable tolerance `0.01`), implausible tax rate (`<0%` or `>35%`), unparseable/future dates, cross-line currency mismatch, ambiguous `$`, low confidence, and **3-tier duplicate detection** (identical SHA-256 file hash, exact `normalised_supplier + invoice_no`, fuzzy `supplier + ≈amount + ≈date`). Any error → `needs_review`. |
| **Cross-Verification / Reconciliation (Headline)** | **Docsumo** (Enterprise PO/vendor match) | **Paywalled to Enterprise** in Docsumo/Rossum; absent in Paperless-ngx, Mindee, Azure, Google. | First-class **Reconcile** engine + API + UI for `PDF↔PDF`, `PDF↔Excel`, and `PDF↔CSV`: exact invoice-number matching then fuzzy `(supplier + amount + date)` matching → categorised into `matched`, `mismatched` (side-by-side value diff + delta), `missing_in_a`, `missing_in_b`, exportable as CSV & XLSX. |
| **REST API & Async Queue (Task 4)** | **Unstract `api_v2`** (keys/rate-limit/OpenAPI) · **Paperless-ngx** (`_send_progress`) | Azure forces heavy client polling (no push/webhooks); Unstract needs 5+ services. | Single FastAPI OpenAPI service (`/docs`) + Celery/Redis workers (`ingest`, `ocr`, `extract`, `validate`, `embed`, `reconcile`), SSE `/api/v1/jobs/{id}/events`, idempotent SHA-256 uploads, versioned `PATCH /extraction` with audit log + auto re-validation, single & bulk retry endpoints, API-key/JWT auth + rate limits. |
| **Database & Hybrid Search (Task 5)** | **Paperless-ngx** (full-text search) · **pgvector** | Separate vector DBs (Qdrant/Milvus/Pinecone) add sync bugs, extra containers, and RAM overhead. | Single **PostgreSQL 16 + pgvector** store: relational tables + Postgres `tsvector` GIN full-text index + `pgvector` HNSW index (`BAAI/bge-small-en-v1.5`, 384-dim via CPU `fastembed`) combined with **Reciprocal Rank Fusion (RRF)** and structured filters (supplier, customer, date/amount range, currency, status, has-issues). |
| **Human-in-the-Loop Review UI (Task 6)** | **Docsumo** (calm editorial hierarchy) · **Azure DI Studio** (color-coded bbox + viewer bar) · **Rossum** (keyboard shortcuts) · **Mindee** (dark-mode precision) | Rossum overwhelms new operators; Azure/Google have no production review queue; Nanonets demo omits proof snippets & validation banners. | Split-screen **Review Workspace**: interactive PDF/image canvas left (zoom/fit/rotate/page controls + color-linked highlight boxes); structured right rail with validation alerts pinned on top, inline confidence pills + hover source proof snippet, click-to-edit header fields & line-item table, `Tab`/`Enter` accept-next, `J`/`K` next/prev doc, `Approve & Next`, dark + light themes, responsive down to `390px`. |
| **Evaluation & Proof (Task 7)** | **OmniDocBench** / **arXiv:2509.04469** rigorous per-field metrics | Most IDP tools market vague "99% accuracy" without dataset transparency or failure breakdowns. | `eval/` deterministic synthetic invoice generator (all 7 formats + rotated/noisy scans + deliberately broken math/duplicates/corrupt files) + licensed public real-world subset (≥150 docs total) + 1,000-page stress test. `make eval` writes committed raw JSON + `EVALUATION.md` (exact & normalised accuracy per field, line-item P/R/F1, validation P/R, success/failure rate, p50/p95 latency, pages/min, split by format and `rules-only` vs `Gemini` mode, plus honest failure analysis) surfaced live in the **Evaluation** UI tab. |

---

## 2. Final System Architecture

### 2.1 Technology Stack & Written Deviations from Brief Default

| Layer | Choice | Licence | Justification / Notes |
|---|---|---|---|
| **Backend API** | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 (async/sync), Alembic | MIT / BSD | Brief default; strict typed schemas + instant OpenAPI at `/docs`. |
| **Task Queue** | Redis 7 + Celery 5 (`ingest`, `ocr`, `extract`, `validate`, `embed`, `reconcile`) | BSD-3 | Brief default; supports page-level `group`/`chord` fan-out for 1,000-page PDFs + Redis Pub/Sub → SSE streaming. |
| **Database + Search** | PostgreSQL 16 + `pgvector` (`pgvector/pgvector:pg16`) | PostgreSQL | **Why one DB instead of a separate vector DB (Qdrant/Milvus):** Eliminates dual-write consistency bugs when manual corrections update extracted text/embeddings, enables atomic transactions combining relational filters (`supplier`, `date_range`, `amount`, `status`, `has_issues`) with `tsvector` GIN full-text and `pgvector` HNSW cosine search via Reciprocal Rank Fusion (RRF), and keeps `docker compose up` RAM footprint lean on a 16 GB laptop. |
| **PDF Parsing & Rendering** | **`pypdfium2` + `pdfplumber`** *(replaces default PyMuPDF)* | **Apache-2.0 / BSD-3 / MIT** | **Written deviation from Section 3/4 default:** PyMuPDF (`fitz`) is **AGPL-3.0**, which conflicts with ProofDesk's proprietary Evaluation Licence (`LICENSE_DRAFT.md`) and Rule 2. `pypdfium2` (Chromium's PDFium C++ engine, also used by IBM Docling) renders 300 DPI page images with zero OS binaries, while `pdfplumber` extracts digital PDF text + exact word bounding boxes under MIT. |
| **OCR Engine** | **RapidOCR (`rapidocr` + `onnxruntime`)** + OpenCV preprocessing *(Tesseract optional)* | **Apache-2.0** | Pure pip wheels on Windows & Linux CPU, ~120 MB footprint (vs 2.5 GB for docTR/Torch or Paddle ABI issues), returns exact word boxes + per-word confidence (`return_word_box=True`). |
| **Spreadsheets** | `openpyxl` (`read_only=True, data_only=True`), `xlrd`, `charset-normalizer`, `defusedxml` | MIT / BSD / PSF | Safe cached-value reads (never executes Excel formulas/macros), supports multi-sheet XLSX, legacy XLS, and encoding-sniffed CSV. |
| **Embeddings** | `fastembed` (`BAAI/bge-small-en-v1.5`, 384 dims) | Apache-2.0 / MIT | Free, local ONNX CPU execution, zero API key required, batched per document/invoice. |
| **LLM Extraction** | Pluggable `LLMProvider`: `RulesOnlyProvider` (default when no key) · `GeminiProvider` (`GEMINI_API_KEY` free tier) · `OllamaProvider` · `OpenAICompatibleProvider` | MIT (our code) | Zero-cost mandate: runs end-to-end with **no API key** in `rules-only` mode (banner shown in UI) and upgrades seamlessly with a free Gemini key. |
| **Storage** | Abstract `StorageBackend` → `LocalStorageBackend` (outside web root, UUID filenames) | MIT (our code) | S3/MinIO-ready interface without requiring an extra MinIO container for quickstart. |
| **Frontend** | Next.js 15 (App Router), TypeScript, Tailwind CSS, shadcn/ui patterns, TanStack Query + Table, `pdfjs-dist` viewer | MIT / Apache-2.0 | Brief default; responsive `1440 / 768 / 390`, dark + light themes. *(Gate 1 delivers the live Health & System Status page only; full screens begin after Gate 1 approval.)* |

### 2.2 High-Level Dataflow Diagram

```mermaid
flowchart LR
    U["User / API Client"] -->|Multipart Upload| API["FastAPI REST API\n(Auth · Rate Limit · Magic Bytes · SHA-256)"]
    API -->|Store UUID blob| ST["Local Storage\n(S3/MinIO Interface)"]
    API -->|Enqueue Job| R[("Redis 7\nBroker + Pub/Sub")]
    API <-->|SQL + FTS + pgvector| PG[("PostgreSQL 16\n+ pgvector")]
    R -->|SSE /jobs/:id/events| U

    subgraph Workers["Celery Workers (Page-Parallel)"]
      W1["ingest\n(Magic bytes · Split pages · Sheets)"]
      W2["ocr (fan-out)\n(pdfplumber text → 300dpi OpenCV + RapidOCR)"]
      W3["extract\n(Rules → Optional Multimodal LLM → Grounding Gate)"]
      W4["validate\n(Decimal Math · Exact/Fuzzy Dups · Confidence)"]
      W5["embed\n(fastembed bge-small-en-v1.5 → pgvector)"]
      W6["reconcile\n(PDF↔PDF · PDF↔Excel/CSV Diff & Export)"]
    end

    R --> W1 --> W2 --> W3 --> W4 --> W5
    R --> W6
    Workers <--> PG
    Workers <--> ST
```

---

## 3. Database Schema Plan (PostgreSQL 16 + pgvector)

All 12 core tables managed via SQLAlchemy 2 + Alembic migrations:

1. `files` — `id (UUID)`, `sha256 (unique)`, `original_filename (sanitised)`, `storage_key (UUID path)`, `detected_mime`, `file_size_bytes`, `page_count`, `created_at`
2. `documents` — `id (UUID)`, `file_id (FK)`, `parent_document_id (nullable, for split multi-invoice PDFs)`, `invoice_index`, `page_start`, `page_end`, `status (queued|processing|extracted|needs_review|approved|failed)`, `failure_reason`, `extraction_mode (rules_only|gemini|ollama|openai_compatible)`, `search_tsv (tsvector, GIN indexed)`, `created_at`, `updated_at`
3. `pages` — `id (UUID)`, `file_id (FK)`, `page_number`, `width`, `height`, `text_content`, `word_boxes_json (JSONB)`, `ocr_used (bool)`, `ocr_confidence (float)`, `image_storage_key`, `status (ok|failed)`, `error_message`
4. `jobs` — `id (UUID)`, `document_id (FK, nullable)`, `job_type (ingest|reprocess|reconcile)`, `status (pending|running|partial_success|succeeded|failed)`, `total_pages`, `processed_pages`, `failed_pages`, `celery_task_id`, `error_message`, `started_at`, `finished_at`, `created_at`
5. `job_events` — `id (BIGSERIAL)`, `job_id (FK)`, `stage`, `level (info|warning|error)`, `message`, `payload (JSONB)`, `created_at`
6. `extractions` — `id (UUID)`, `document_id (FK)`, `version (int)`, `is_current (bool)`, `invoice_number`, `invoice_date (DATE)`, `supplier_name`, `customer_name`, `subtotal (NUMERIC(18,4))`, `tax (NUMERIC(18,4))`, `total (NUMERIC(18,4))`, `currency (VARCHAR(8))`, `fields_meta (JSONB: per-field value, confidence, source{page,bbox,snippet}, method, ungrounded_reason)`, `overall_confidence (float)`, `created_by`, `created_at`
7. `line_items` — `id (UUID)`, `extraction_id (FK)`, `line_index`, `description`, `quantity (NUMERIC(18,4))`, `unit_price (NUMERIC(18,4))`, `amount (NUMERIC(18,4))`, `currency`, `confidence (float)`, `source_meta (JSONB: page, bbox, snippet)`
8. `validation_issues` — `id (UUID)`, `document_id (FK)`, `extraction_id (FK)`, `rule_code`, `severity (error|warning)`, `field_name`, `message`, `details (JSONB)`, `resolved (bool)`, `created_at`
9. `corrections` — `id (UUID)`, `document_id (FK)`, `from_extraction_id (FK)`, `to_extraction_id (FK)`, `actor`, `reason`, `changes_json (JSONB: field → {old, new})`, `created_at`
10. `embeddings` — `id (UUID)`, `document_id (FK)`, `chunk_index`, `content_text`, `embedding (vector(384), HNSW cosine index)`, `model_name`, `created_at`
11. `reconciliations` — `id (UUID)`, `name`, `source_a_label`, `source_b_label`, `source_a_doc_ids (JSONB)`, `source_b_doc_ids (JSONB)`, `status`, `summary_json (JSONB: matched, mismatched, missing_a, missing_b)`, `created_at`, `finished_at`
12. `reconciliation_items` — `id (UUID)`, `reconciliation_id (FK)`, `match_status (matched|mismatched|missing_in_a|missing_in_b)`, `match_method (exact_invoice_no|fuzzy|unmatched)`, `match_score (float)`, `doc_a_id (FK, nullable)`, `doc_b_id (FK, nullable)`, `field_diffs (JSONB: field → {a, b, delta})`

---

## 4. REST API Surface (OpenAPI at `/docs`)

| Method & Route | Auth | Purpose |
|---|---|---|
| `GET /healthz` | Public | Health check: API status, PostgreSQL + pgvector connectivity, Redis connectivity, Celery worker ping, active LLM mode (`rules-only` vs configured provider). |
| `POST /api/v1/documents` | Write key/JWT | Multipart upload of 1..N files (`PDF, JPG, PNG, TIFF, XLSX, XLS, CSV`), magic-byte verified, SHA-256 idempotent, returns created document & job IDs. |
| `GET /api/v1/documents` | Read | Paginated list with filters (`status`, `supplier`, `customer`, `currency`, `date_from/to`, `amount_min/max`, `has_issues`, `file_type`). |
| `GET /api/v1/documents/{id}` | Read | Full document detail: metadata, page summaries, latest job status, current extraction, validation issues, correction count. |
| `GET /api/v1/documents/{id}/pages/{page}/image` | Read | Serves rendered page PNG for the interactive Review Workspace viewer. |
| `GET /api/v1/jobs/{id}` | Read | Job progress (`total_pages`, `processed_pages`, `failed_pages`, status, event history). |
| `GET /api/v1/jobs/{id}/events` | Read | **Server-Sent Events (SSE)** stream of real-time stage & per-page progress. |
| `GET /api/v1/documents/{id}/extraction` | Read | Current versioned extraction JSON (all 9 fields + line items + per-field `confidence`, `source{page,bbox,snippet}`, `method`, `ungrounded_reason` + history versions). |
| `PATCH /api/v1/documents/{id}/extraction` | Write key/JWT | Manual field & line-item corrections; creates new versioned extraction + `corrections` audit record (`actor`, `timestamp`, `old`, `new`), re-runs validation & updates search/embeddings. |
| `POST /api/v1/documents/{id}/approve` | Write key/JWT | Marks document `approved` (with audit log) for rapid keyboard review flow. |
| `POST /api/v1/jobs/{id}/retry` | Write key/JWT | Requeues a single failed job. |
| `POST /api/v1/jobs/retry-failed` | Write key/JWT | Bulk retries all failed jobs. |
| `GET /api/v1/search` | Read | `?q=&mode=keyword\|semantic\|hybrid&supplier=&date_from=&amount_min=&currency=&status=&has_issues=` (Postgres `tsvector` + `pgvector` HNSW + Reciprocal Rank Fusion + highlighted snippets). |
| `POST /api/v1/reconciliations` | Write key/JWT | Launch PDF↔PDF or PDF↔Excel/CSV cross-verification between Source A & Source B document/batch sets. |
| `GET /api/v1/reconciliations/{id}` | Read | Full reconciliation results + `?export=csv\|xlsx` download endpoint. |
| `GET /api/v1/metrics` | Read | Live operational metrics (processed today, needs_review, failure_rate, avg processing time) + latest `make eval` report JSON. |

---

## 5. ProofDesk Design System & UI Screen Map (Pending Gate 1 Approval)

> **Gate 1 boundary:** Per the brief, we **do NOT build the 7 product UI screens yet**. For Gate 1, the Next.js 15 app renders only a clean **System Health & Readiness Page** wired live to `GET /healthz`. Full UI implementation starts immediately after Claude approves Gate 1.

### 5.1 Original ProofDesk Brand & Design Tokens (Synthesised Clean-Room)
- **Visual identity:** Editorial financial ledger clarity inspired by Docsumo's calm warm surfaces + Mindee's dark-mode precision + Azure Studio's color-linked document badges — 100% original ProofDesk branding (zero employer or competitor marks).
- **Typography:** `Geist` / `Plus Jakarta Sans` (UI) + `Geist Mono` / `JetBrains Mono` (amounts, invoice numbers, confidence %, JSON, bounding box coords — `tabular-nums` everywhere).
- **Light Theme:** Canvas `#F7F6F2`, Elevated Card `#FFFFFF`, Subtle Well `#EFECE6`, Ink `#111318`, Muted `#5A6070`, Primary Proof Cobalt `#2B50EC`, Verified Green `#0E7C55` / `#E3F6EE`, Attention Amber `#B45309` / `#FEF3C7`, Error Crimson `#C81E1E` / `#FEE2E2`.
- **Dark Theme:** Canvas `#0B0E14`, Elevated Card `#131824`, Subtle Well `#1B2233`, Ink `#F3F5F9`, Muted `#94A3B8`, Primary `#5B7CFF`, Verified `#34D399`, Amber `#FBBF24`, Crimson `#F87171`.
- **Accessibility & Responsiveness:** Zero horizontal overflow at `1440px`, `768px`, and `390px`; visible focus rings; WCAG AA contrast; semantic ARIA labels; clear top banner whenever running in `Rules-Only Mode (No LLM Key)`.

### 5.2 Screen-by-Screen Reference Mapping

| # | ProofDesk Screen | Primary Reference Leader(s) Studied | Key Improvements Over References |
|---|---|---|---|
| 1 | **Dashboard** (`/`) | **Docsumo** (clean KPI & pipeline clarity) · **Paperless-ngx** (queue awareness) | Real live metrics from `/api/v1/metrics` (processed today, needs review, failure rate, avg processing time, active mode badge); zero fake charts; instant jump into Review Queue or Upload. |
| 2 | **Upload** (`/upload`) | **Paperless-ngx** (`file-drop` + live progress) · **Nanonets** (instant dropzone) | Multi-file drag-and-drop for all 7 formats; per-file live stage bar (`Ingest → OCR → Extract → Validate → Index`) and **per-page progress bar** for 1,000-page PDFs over SSE; explicit corrupt-file failure reason inline. |
| 3 | **Documents Queue** (`/documents`) | **Docsumo** (Invoice Data Table queue in `docsumo_mid.png`) · **Paperless-ngx** (bulk ops) | TanStack Table with status chips (`extracted`, `needs_review`, `approved`, `failed`), issue counts, extraction mode badge, multi-facet filters, and one-click `Retry Failed` bulk action. |
| 4 | **Review Workspace** (`/documents/[id]`) — *The Money Screen* | **Azure DI Studio** (canvas color-coded boxes + bottom zoom/fit/rotate/page bar) + **Docsumo** (clean field list + inline confidence/exception pills) + **Rossum** (keyboard shortcuts) + **Mindee** (color-linked proof JSON) | Split-screen (`pdf.js` / rendered page canvas left with toggleable color-matched bounding boxes; structured panel right). Pinned validation issues at top; hover any field to see **source snippet + page + method (`rule`/`llm`/`both`)**; ungrounded `null` values show exact reason; inline editing for all 9 fields + editable line-item table (add/delete rows, live math preview); versioned audit history drawer; keyboard flow: `Tab` next field, `Enter` accept/next unverified, `J`/`K` next/prev doc, `Shift+Enter` Approve & Next. |
| 5 | **Search** (`/search`) | **Paperless-ngx** (fast FTS) · **Docsumo** (filter bar) | Single unified search box with `Keyword | Semantic | Hybrid (RRF)` toggle, structured filters (supplier, customer, date range, amount range, currency, status, has-issues), and highlighted matching snippets jumping directly to the document page. |
| 6 | **Reconcile** (`/reconcile`) | **Docsumo** (Enterprise PO/vendor concept, freed from paywall) | Wizard to pick Source A & Source B (PDF↔PDF, PDF↔Excel, PDF↔CSV), run reconciliation, inspect summary cards (`Matched`, `Mismatched`, `Missing in A`, `Missing in B`), side-by-side diff table highlighting exact numeric/date deltas, and 1-click CSV / XLSX export. |
| 7 | **Evaluation** (`/evaluation`) | **Mindee** (field-by-field accuracy framing) · **arXiv:2509.04469** | Displays actual committed `make eval` results: per-field exact & normalised accuracy, line-item P/R/F1, validation P/R, latency p50/p95, throughput (pages/min), 1,000-page stress metrics, split by format and `rules-only` vs `Gemini` mode. |

---

## 6. Security, Speed & Reliability Controls

- **Security:** API key (`X-API-Key`) and JWT bearer auth on all write endpoints (`POST`/`PATCH`/`DELETE`); configurable upload size & MIME limits; **magic-byte validation** (not file extension); strict filename sanitisation; random UUID storage keys outside web root; `openpyxl(..., data_only=True)` so macros/formulas never execute; `defusedxml` for XML safety; SQLAlchemy parameterised queries only; locked CORS origins; per-IP/key rate limiting; secrets strictly via `.env` (`.env.example` committed, `.env` gitignored); PII-safe structured logging; `pip-audit` + `npm audit` run and documented.
- **Reliability:** Celery exponential-backoff retries, dead-letter `failed` status with human-readable cause, SHA-256 upload idempotency, page-level failure isolation, container health checks on Postgres/Redis/API/Web.
- **Speed:** Digital text layer before OCR, page-parallel Celery fan-out, OCR cache keyed by file/page hash, batched local CPU embeddings (`fastembed`).
