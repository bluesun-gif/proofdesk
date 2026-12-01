# ProofDesk Architecture

> **Core design principle:** *Document intelligence that shows its proof.* Every extracted figure is backed by exact source coordinates (`page` + normalized `[x0, y0, x1, y1]` bounding box + verbatim text snippet, or `Sheet!Cell` for spreadsheets) — or returned `null` with an explicit `ungrounded_reason`.

---

## 1. System Architecture

![ProofDesk System Architecture](docs/diagrams/architecture.png)

*(Vector SVG: [`docs/diagrams/architecture.svg`](docs/diagrams/architecture.svg) · Full sequence diagram: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md))*

### Service Topology (Docker Compose — 5 Lean Containers)

| Service | Image / Runtime | Role | Default Port |
|---|---|---|---|
| `web` | Next.js 15 (Node 22 Alpine, standalone) | 7-screen responsive UI + server-side `/api/proxy/[...path]` injecting `X-API-Key` and streaming SSE/binary | `:3000` |
| `api` | FastAPI + Uvicorn (Python 3.12 slim) | Non-blocking REST API (`POST /api/v1/documents` returns `202 Accepted`), SSE event streaming, hybrid search, reconciliation, metrics | `:8000` |
| `worker` | Celery 5 (`--concurrency=2 --max-tasks-per-child=50`) | Distributed background ingestion, page-chunk OCR fan-out (`group` + `chord`), 3-layer extraction, grounding, validation, batch embedding | internal |
| `postgres` | `pgvector/pgvector:pg16` | Unified relational + `tsvector` GIN full-text + 384-dim `pgvector` HNSW vector store (12 tables via Alembic) | `:5432` |
| `redis` | `redis:7-alpine` | Celery message broker, chord result backend, and Pub/Sub transport (`proofdesk:job:{job_id}`) for real-time SSE progress | `:6379` |

---

## 2. Asynchronous Ingestion & Large-PDF Fan-Out

1. **Immediate `202 Accepted` Intake (`backend/app/api/routes/documents.py`):**
   - Uploaded bytes are validated via magic-byte inspection (`app/security.py`), checked against `PROOFDESK_MAX_UPLOAD_MB` and SHA-256 idempotency, persisted to content-addressed storage, and dispatched to Celery inside a threadpool — never blocking the FastAPI async event loop.
   - Standard files (single/small PDFs, JPG, PNG, TIFF, XLSX, XLS, CSV) dispatch `process_stored_file_task` on the `ingest` queue.
   - Large multi-page PDFs (`>= 12` pages, or explicit `?async_mode=true`) automatically dispatch a **Celery `chord(group(process_page_chunk_task...))(finalize_fanout_task)`** across `ocr` → `extract` queues (`chunk_size=25` default).
2. **Memory & Failure Isolation:**
   - Each page chunk calls `pdfplumber`'s `p_page.flush_cache()` after extracting text/word coordinates, skips eager preview PNG rendering on >20-page PDFs (pages render lazily on demand via `GET /api/v1/documents/{id}/pages/{n}/image`), and isolates per-page exceptions so a single corrupted page yields `partial_success` instead of crashing the batch or worker.
3. **Real-Time Progress (`GET /api/v1/jobs/{job_id}/events`):**
   - Workers publish stage and page-count milestones to Redis Pub/Sub and commit `JobEvent` rows so late-joining SSE subscribers replay history and never miss completion.

---

## 3. Three-Layer Zero-Hallucination Extraction Pipeline

1. **Layer 1 — Deterministic Rules (`rules_extractor.py`, 0 API keys):**
   - Extracts all 8 scalar invoice fields + line items offline, with locale-aware date parsing (`DMY` vs `MDY` inferred from document cues), multi-currency normalization (`USD`, `EUR`, `GBP`, `BDT`, `CAD`, `MYR`/`RM`/`(RM)`, etc.), European decimal support (`1.465,00`), and exclusion guards for `Sub Total`, `Excl. GST`, and footer `GST/VAT/Tax Summary` breakdown tables.
2. **Layer 2 — Smart LLM Cascade (`extractor.py` + `llm_providers.py`, optional):**
   - Only invoked when an LLM provider (`GEMINI_API_KEY`, `OLLAMA_BASE_URL`, or `OPENAI_COMPAT_BASE_URL`) is configured **and** `should_escalate_to_llm()` detects missing required fields, ungrounded fields, validation errors, low confidence (`< 0.85`), or low OCR confidence (`< 0.86`).
   - Clean digital PDFs skip the LLM entirely, saving API quota and latency; HTTP `429` / `5xx` errors retry with exponential backoff honouring `Retry-After`.
3. **Layer 3 — Deterministic Grounding Gate (`grounding.py`, mandatory):**
   - Verifies every proposed scalar value and line item against exact whole-token / phrase / date / currency evidence in source pages.
   - Rejects substring digit matches inside company registration numbers (e.g. `(65351-M)`), percentages (`6%`), or phone numbers.
   - Computes multi-word union bounding boxes (so shared-prefix supplier/customer names highlight their exact respective lines) and forces any unproven value to `null` with an explicit `ungrounded_reason`.

---

## 4. Database Schema & Entity-Relationship Diagram

![ProofDesk Database ERD](docs/diagrams/erd.png)

*(Vector SVG: [`docs/diagrams/erd.svg`](docs/diagrams/erd.svg) · Schema & search indexing guide: [`docs/DATABASE.md`](docs/DATABASE.md) · REST API guide: [`docs/API.md`](docs/API.md))*

All 12 tables are managed by Alembic (`backend/alembic/versions/0001_initial_schema.py`):
- **Files & Pages:** `files` (SHA-256 deduplication, magic MIME, storage key) → `pages` (per-page text, normalized `word_boxes_json`, OCR confidence, lazy image key).
- **Documents & Jobs:** `documents` (1 logical invoice per split boundary, `search_tsv` GIN full-text vector) · `jobs` + `job_events` (worker tracking + SSE replay log).
- **Versioned Extractions & Audit:** `extractions` (`(document_id, version)` unique, `is_current`, `fields_meta` JSONB storing per-field provenance/method/confidence) → `line_items`, `validation_issues`, `corrections` (immutable diff log preserving original method/confidence/source on untouched fields).
- **Hybrid Search & Reconciliation:** `embeddings` (`pgvector` `vector(384)` HNSW index from local CPU `BAAI/bge-small-en-v1.5`) · `reconciliations` → `reconciliation_items` (exact + fuzzy cross-format matching with field-level numeric/date deltas).

---

## 5. Key Trade-Offs & Production Scaling Path

| Area | Current Design | Production Scaling Path |
|---|---|---|
| **PDF & OCR Engine** | `pdfplumber` + `pypdfium2` + `RapidOCR` (MIT / Apache-2.0, zero GPL/AGPL) | Horizontally scale `worker` replicas (`--concurrency=2` per 2-vCPU pod) or GPU ONNX ExecutionProvider for >500 scanned pages/min |
| **Storage Backend** | `LocalStorage` abstraction (`backend/app/storage/`) | Drop-in S3 / GCS / MinIO backend implementing the same 3-method `StorageBackend` protocol |
| **Search & Vectors** | Unified PostgreSQL 16 (`tsvector` + `pgvector` HNSW + RRF) | Handles 100k–1M invoices in one transactional store; add read replicas or partition `pages`/`embeddings` by tenant at multi-million scale |
| **Auth** | `X-API-Key` + HS256 Bearer JWT with server-side Next.js proxy | Swap `require_write_auth` dependency for OIDC / SSO RBAC with per-tenant `org_id` row-level security |
