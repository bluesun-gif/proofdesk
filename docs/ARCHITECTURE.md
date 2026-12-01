# ProofDesk Architecture & Document Lifecycle (`docs/ARCHITECTURE.md`)

*(See also the root summary in [`../ARCHITECTURE.md`](../ARCHITECTURE.md) and the database guide in [`DATABASE.md`](DATABASE.md).)*

## 1. System Architecture Diagram

![ProofDesk System Architecture](diagrams/architecture.png)

*(Vector version: [diagrams/architecture.svg](diagrams/architecture.svg))*

```mermaid
flowchart LR
    UI["Next.js 15 Web UI (:3000)\n7 Screens + /api/proxy"] -->|REST + SSE| API["FastAPI API (:8000)\n202 Intake + Search + Reconcile"]
    API -->|Enqueue Tasks| REDIS["Redis 7 (:6379)\nCelery Broker + Pub/Sub SSE"]
    API -->|Raw Uploads| STORE["Content-Addressed Storage\nPDF / IMG / XLSX + Lazy PNGs"]
    REDIS -->|ingest / ocr / extract| WORKER["Celery Workers\n(--concurrency=2)"]
    STORE --> WORKER
    WORKER -->|1. Parse / RapidOCR\n2. Rules + Optional LLM\n3. Grounding Gate\n4. Validate + FastEmbed| PG["PostgreSQL 16 + pgvector (:5432)\n12 Tables · tsvector GIN · HNSW 384d"]
    WORKER -->|SSE progress / done| REDIS
    API <--> PG
```

---

## 2. Sequence Diagram — Life of One Uploaded Document

```mermaid
sequenceDiagram
    actor User
    participant Web as Next.js UI (/upload)
    participant API as FastAPI (:8000)
    participant Redis as Redis Broker / PubSub
    participant Worker as Celery Worker
    participant PG as PostgreSQL 16 + pgvector

    User->>Web: Drop 1..N files (PDF / JPG / PNG / TIFF / XLSX / XLS / CSV)
    Web->>API: POST /api/v1/documents (via /api/proxy injecting X-API-Key)
    API->>API: Magic-byte MIME check + SHA-256 dedup + store raw bytes (threadpool)
    API->>PG: Single-transaction INSERT files + jobs(status="queued") + job_events
    API->>Redis: Dispatch process_stored_file_task (or chord page fan-out if >=12p PDF)
    API-->>Web: HTTP 202 Accepted { count, job_ids, results } (< 2s for 20 files)

    Web->>API: EventSource GET /api/v1/jobs/{job_id}/events (SSE)
    Worker->>Redis: Pull task from ingest / ocr queue
    Worker->>Worker: Parse text layer or RapidOCR (PP-OCRv6 CPU) + split multi-invoice boundaries
    Worker->>Redis: Publish SSE progress (stage="parse"/"ocr", processed_pages/total_pages)
    Redis-->>Web: Stream live progress bar & log frames
    Worker->>Worker: Layer 1 Rules -> optional Layer 2 LLM cascade -> Layer 3 Grounding Gate -> Validation
    Worker->>Worker: Compute local FastEmbed (BAAI/bge-small-en-v1.5) 384-dim vector
    Worker->>PG: Persist documents, pages, extractions(v1), line_items, validation_issues, embeddings
    Worker->>Redis: Publish SSE done { status, first_document_id, invoice_count }
    Redis-->>Web: Show clickable "Open Review Workspace ->" link

    User->>Web: Review Workspace (/documents/{id}) -> edit only total -> Save
    Web->>API: PATCH /api/v1/documents/{id}/extraction { total, reason }
    API->>PG: Create extraction v2 (only edited field = manual 100%; untouched keep proof/method) + audit log + re-validate + re-index
    API-->>Web: Updated v2 extraction & resolved validation state
```
