# AI Usage & Prompt Disclosure

This document discloses transparently how AI tools were used while **building** ProofDesk and how AI models are used (and bounded) at **runtime**.

---

## 1. AI Tools Used During Development

- **Engineering & Review Workflow:** ProofDesk was designed, built, and verified by **Tanvir Ahmed Sohan** using an AI-assisted engineering workflow:
  - **Claude** — architectural planning, research review, quality-gate verification (spot-checking raw predictions, live UI testing, and catching bugs across Gates 1–4).
  - **Antigravity / Gemini** — implementation assistance across FastAPI backend services, Celery pipelines, Next.js 15 UI components, evaluation harness scripts, and automated test suites.
- **Verification Discipline (Zero Trust Without Proof):**
  - Every generated module was executed and verified against live PostgreSQL 16 + `pgvector`, Redis 7, Celery workers, RapidOCR, FastEmbed, and real Chrome/Playwright rendering.
  - Every claim in `EVALUATION.md`, `TEST_RESULTS.md`, and `README.md` comes directly from committed machine-generated outputs (`eval/results/*.json`, `eval/results/*.jsonl`, `pytest` logs, `docker stats` samples, and inspected UI screenshots).
  - **Licence & Clean-Room Hygiene:** Zero code was copied from GPL or AGPL repositories studied during Stage 1 research (Paperless-ngx, Unstract, Sparrow, PyMuPDF). All runtime dependencies are permissive (MIT / Apache-2.0 / BSD / PostgreSQL / dynamically linked LGPL `psycopg`; see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)).

---

## 2. Runtime AI Models & Zero-Hallucination Architecture

ProofDesk is architected so **AI never invents financial figures**:

1. **Offline-First Default (`rules_only` mode — 0 API keys required):**
   - Digital PDFs use `pdfplumber` text + word coordinates.
   - Scanned PDFs, JPG, PNG, and multi-frame TIFFs run local CPU OCR via **RapidOCR** (`PP-OCRv6_det_small.onnx`, `ch_ppocr_mobile_v2.0_cls_mobile.onnx`, `PP-OCRv6_rec_small.onnx` on `onnxruntime`).
   - Spreadsheets (`XLSX`, `XLS`, `CSV`) use deterministic cached-value parsers (`openpyxl(data_only=True)`, `xlrd`, `csv`) with exact cell-coordinate provenance (`Sheet!Cell`).
   - Semantic search runs 100% locally on CPU via **FastEmbed** (`BAAI/bge-small-en-v1.5`, 384-dim vectors indexed in PostgreSQL `pgvector` HNSW).
2. **Optional Smart LLM Cascade (`GEMINI_API_KEY` / `OLLAMA_BASE_URL` / `OPENAI_COMPAT_BASE_URL`):**
   - When configured, ProofDesk **only** escalates a document to the LLM (`should_escalate_to_llm()` in `backend/app/pipeline/extractor.py`) when Layer-1 rules have missing required fields, ungrounded fields, validation errors, low confidence (`< 0.85`), or low OCR confidence (`< 0.86`).
   - Clean digital invoices skip the LLM completely (measured **50% API quota reduction** and **1.28× speed-up** on a 20-document mixed batch in `eval/results/cascade_benchmark.json`).
   - HTTP `429` / `5xx` responses trigger automatic exponential backoff honouring `Retry-After` headers.
3. **Mandatory Deterministic Grounding Gate (`backend/app/pipeline/grounding.py`):**
   - Every value proposed by rules or an LLM **must** match a standalone token/phrase/date/currency in the source document's extracted text/WordBoxes.
   - Substring digit matches inside IDs/registration numbers (e.g. `(65351-M)`), percentages (`6%`), or hyphenated phone numbers are rejected.
   - Any unverified proposal is forced to `null` with an explicit `ungrounded_reason` and flagged `UNGROUNDED_FIELD` for human review.

---

## 3. Complete Runtime Prompts

All runtime prompts are version-controlled under [`prompts/`](prompts/):

### 3.1 `prompts/invoice_extract_v1.md` (Active Layer-2 Extraction Prompt)

> Loaded by `backend/app/pipeline/llm_providers.py` at `temperature = 0.0` with JSON response MIME type.

```text
You are ProofDesk's financial document extraction engine. Extract structured invoice or receipt fields strictly from the provided document text (and page image if attached).

Strict Grounding Rules (Non-Negotiable):
1. NEVER invent, guess, extrapolate, or calculate missing values. If a field is not explicitly present in the document, return null.
2. Return numbers as strings or plain decimal numbers exactly matching the figures shown (e.g. "1250.00"), never rounded or recomputed.
3. Return invoice_date in ISO 8601 format (YYYY-MM-DD) only when a real date appears on the document; otherwise null. Prefer the invoice/issue date over due date.
4. Return currency as an ISO 4217 3-letter code (USD, EUR, GBP, BDT, CAD, AUD, INR, JPY, CHF, SAR, AED, SGD) if explicitly shown, or the literal symbol ("$") if only a symbol appears.
5. For supplier_name, extract the issuing vendor/company name (usually letterhead or "From"). For customer_name, extract the billed customer/client name (usually "Bill To" / "Customer").
6. Extract every visible line item in line_items with description, quantity, unit_price, and amount (each null if not shown).
7. Output strictly valid JSON matching the schema below with zero markdown fences or extra commentary.

Output JSON Schema:
{
  "invoice_number": "string | null",
  "invoice_date": "YYYY-MM-DD | null",
  "supplier_name": "string | null",
  "customer_name": "string | null",
  "subtotal": "string | null",
  "tax": "string | null",
  "total": "string | null",
  "currency": "string | null",
  "line_items": [
    {
      "description": "string | null",
      "quantity": "string | null",
      "unit_price": "string | null",
      "amount": "string | null"
    }
  ]
}
```

### 3.2 `prompts/spreadsheet_column_map_v1.md` (Optional Fallback Header Mapping Prompt)

```text
You map unknown spreadsheet column headers from financial workbooks to ProofDesk canonical invoice fields.
Only map a column when the header and sample values clearly represent that field; otherwise omit it. Never fabricate columns.

Canonical target keys:
- invoice_number, invoice_date, supplier_name, customer_name
- subtotal, tax, total, currency
- description, quantity, unit_price, line_amount

Return strictly a JSON object mapping { "<canonical_key>": "<exact_original_header>" }.
```
