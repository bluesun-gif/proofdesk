# ProofDesk Database Schema & Search Indexing (`docs/DATABASE.md`)

ProofDesk uses a **single unified PostgreSQL 16 + `pgvector` database** for relational records, versioned extractions, audit trails, `tsvector` GIN full-text search, and 384-dimensional HNSW vector similarity search (with automatic SQLite compatibility for zero-dependency unit tests).

![ProofDesk Database ERD](diagrams/erd.png)

*(Vector version: [diagrams/erd.svg](diagrams/erd.svg))*

---

## Tables (12 Normalized Tables — Alembic `0001_initial_schema`)

| Table | Purpose | Key Constraints & Indexes |
|---|---|---|
| `files` | Immutable uploaded file registry | `UNIQUE(sha256)`, `UNIQUE(storage_key)`, `IX(sha256)` — powers SHA-256 idempotency |
| `pages` | Per-page parsed text, OCR confidence & normalized word boxes | `UNIQUE(file_id, page_number)`, `IX(file_id)`, `JSONB word_boxes_json` |
| `documents` | Logical invoice documents (1 multi-invoice PDF → N documents) | `FK(file_id)`, self-FK `parent_document_id`, `IX(status)`, **`GIN(search_tsv)`** |
| `jobs` | Async Celery processing & fan-out job tracker | `FK(document_id)`, `IX(status)`, `IX(celery_task_id)`, `total_pages`/`processed_pages`/`failed_pages` |
| `job_events` | Ordered per-stage/per-chunk log powering SSE replay | `FK(job_id)`, `JSONB payload` |
| `extractions` | Versioned extraction snapshots (`v1 → v2 → vN`) | `UNIQUE(document_id, version)`, `IX(is_current)`, `IX(invoice_number, invoice_date, supplier_name, customer_name, total, currency)`, `JSONB fields_meta` |
| `line_items` | Structured line items belonging to one extraction version | `FK(extraction_id)`, `NUMERIC(18,4)` (`quantity`, `unit_price`, `amount`), `JSONB source_meta` |
| `validation_issues` | Deterministic validation errors & warnings tied to an extraction | `FK(document_id)`, `FK(extraction_id)`, `IX(rule_code)`, `severity`, `resolved` |
| `corrections` | Immutable human-review audit log (`who`, `when`, `reason`, `changes_json`) | `FK(document_id)`, `FK(from_extraction_id)`, `FK(to_extraction_id)` |
| `embeddings` | Local CPU `BAAI/bge-small-en-v1.5` 384-dim document embeddings | `FK(document_id)`, **`HNSW (embedding vector_cosine_ops)`** |
| `reconciliations` | Cross-document reconciliation run metadata & summary deltas | `JSONB source_a_doc_ids`, `JSONB source_b_doc_ids`, `JSONB summary_json` |
| `reconciliation_items` | Side-by-side paired/missing records & per-field diff payloads | `FK(reconciliation_id)`, `FK(doc_a_id)`, `FK(doc_b_id)`, `JSONB field_diffs_json` |

---

## Hybrid Search Query Mechanics (`backend/app/pipeline/search_index.py`)

1. **Keyword (`mode=keyword`):** PostgreSQL `to_tsvector('english', ...)` indexed via GIN on `documents.search_tsv`, scored with `ts_rank_cd` and highlighted via `ts_headline` (`<mark>...</mark>`), plus exact invoice-number & structured column boosting.
2. **Semantic (`mode=semantic`):** Local CPU `fastembed` (`BAAI/bge-small-en-v1.5`) embeds the query to a 384-dim normalized vector and ranks documents using parameterized `pgvector` cosine similarity (`1.0 - (e.embedding <=> CAST(:qvec AS vector))`).
3. **Hybrid (`mode=hybrid`, default):** Runs both keyword and semantic legs against the same structured filter set (`supplier`, `customer`, `currency`, `status`, `date_from`, `date_to`, `amount_min`, `amount_max`, `has_issues`) and fuses rankings with **Reciprocal Rank Fusion** (`RRF(d) = 1/(60 + r_kw) + 1/(60 + r_sem)`).
