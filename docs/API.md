# ProofDesk REST API Reference (`docs/API.md`)

Interactive OpenAPI 3.1 Swagger documentation is served live at **`http://localhost:8000/docs`** (and OpenAPI JSON at `/openapi.json`).  
A ready-to-import Postman collection is included at [`docs/ProofDesk.postman_collection.json`](ProofDesk.postman_collection.json).

---

## Authentication

- **Read endpoints** (`GET`): open on localhost for evaluation convenience.
- **Write endpoints** (`POST`, `PATCH`): require either:
  - Header `X-API-Key: <PROOFDESK_API_KEY>` (default local dev key: `proofdesk-dev-key-change-me`), **or**
  - Header `Authorization: Bearer <HS256 JWT>` signed with `PROOFDESK_JWT_SECRET`.
- The Next.js frontend routes all browser calls through server-side `/api/proxy/[...path]` so API keys never appear in client JavaScript bundles.

---

## Endpoint Catalogue

| Method | Path | Auth | Status | Description |
|---|---|---|---|---|
| `GET` | `/healthz` | Public | `200` | Live dependency probe (API, PostgreSQL + `pgvector`, Redis, Celery worker count, active extraction mode). |
| `POST` | `/api/v1/documents` | Write | `202` | Multi-file upload (`files` multipart). Validates magic bytes, checks SHA-256 idempotency, stores raw bytes, queues Celery background processing (auto page fan-out for `>=12` page PDFs), and returns `job_ids` immediately. Query params: `force_rules_only`, `allow_duplicate`, `async_mode`, `chunk_size`, `wait`. |
| `GET` | `/api/v1/documents` | Public | `200` | Paginated document queue with filters: `status`, `supplier`, `customer`, `currency`, `file_type`, `date_from`, `date_to`, `amount_min`, `amount_max`, `has_issues`, `limit`, `offset`. |
| `GET` | `/api/v1/documents/{document_id}` | Public | `200` | Full document detail, page metadata, job summary, and current grounded extraction (`values`, `fields` with bboxes/snippets, `line_items`, `validation_issues`). |
| `GET` | `/api/v1/documents/{document_id}/pages/{page_number}/image` | Public | `200` | Page PNG image for the Review Workspace (renders lazily on demand for large PDFs). |
| `GET` | `/api/v1/documents/{document_id}/extraction` | Public | `200` | Current extraction, complete version list (`v1..vN`), and immutable correction audit log (`corrections`). |
| `PATCH` | `/api/v1/documents/{document_id}/extraction` | Write | `200` | Save human corrections: creates `version + 1`, marks **only** actually modified fields/rows as `method="manual"` (`100%`) while preserving untouched fields' original method, confidence & source proof, logs audit diff, re-runs validation, and re-indexes search. |
| `POST` | `/api/v1/documents/{document_id}/approve` | Write | `200` | Marks a reviewed document `status="approved"`. |
| `GET` | `/api/v1/jobs/{job_id}` | Public | `200` | Job status, page counters (`processed_pages`/`total_pages`/`failed_pages`), and persisted `events`. |
| `GET` | `/api/v1/jobs/{job_id}/events` | Public | `200` | **Server-Sent Events (`text/event-stream`)** streaming real-time `snapshot`, `progress`, and `done` frames via Redis Pub/Sub + DB fallback. |
| `POST` | `/api/v1/jobs/{job_id}/retry` | Write | `200` | Re-runs a failed ingestion job from stored raw file bytes. |
| `POST` | `/api/v1/jobs/retry-failed` | Write | `200` | Bulk-retries failed ingestion jobs. |
| `GET` | `/api/v1/search` | Public | `200` | Unified search supporting `mode=keyword|semantic|hybrid` (RRF), structured filters (`supplier`, `customer`, `currency`, `status`, `date_from`, `date_to`, `amount_min`, `amount_max`, `has_issues`), and `<mark>` highlighted snippets. |
| `POST` | `/api/v1/reconciliations` | Write | `201` | Reconciles two lists of already-ingested document IDs (`source_a_doc_ids` vs `source_b_doc_ids`) with configurable `amount_tolerance` and `date_tolerance_days`. |
| `POST` | `/api/v1/reconciliations/upload` | Write | `201` | Uploads Source A (`files_a`) and Source B (`files_b`) — PDF, Excel, or CSV — ingests and reconciles them in one call. |
| `GET` | `/api/v1/reconciliations` | Public | `200` | Lists saved reconciliation runs with summary counts and total absolute delta. |
| `GET` | `/api/v1/reconciliations/{reconciliation_id}` | Public | `200` | Detailed reconciliation items (`matched`, `mismatched`, `missing_in_a`, `missing_in_b`) with side-by-side snapshots and `field_diffs`. |
| `GET` | `/api/v1/reconciliations/{reconciliation_id}/export` | Public | `200` | Downloads discrepancy report as UTF-8 CSV (`?format=csv`) or formatted 3-sheet Excel workbook (`?format=xlsx`). |
| `GET` | `/api/v1/metrics` | Public | `200` | Live operational KPIs plus committed evaluation (`latest_eval.json`) and stress benchmark reports (`stress_1000_page.json`, `stress_200_scanned.json`). |

---

## Quick `curl` Walkthrough

```bash
# 1. Check health & active mode
curl -s http://localhost:8000/healthz | jq

# 2. Upload document(s) -> immediate 202 Accepted + job_ids
curl -s -X POST "http://localhost:8000/api/v1/documents" \
  -H "X-API-Key: proofdesk-dev-key-change-me" \
  -F "files=@invoice.pdf" | jq

# 3. Follow live SSE progress until done
curl -N http://localhost:8000/api/v1/jobs/<JOB_ID>/events

# 4. Hybrid search with filters
curl -s "http://localhost:8000/api/v1/search?q=cloud+compute&mode=hybrid&currency=EUR" | jq

# 5. Export reconciliation report as Excel
curl -s -o report.xlsx "http://localhost:8000/api/v1/reconciliations/<REC_ID>/export?format=xlsx"
```
