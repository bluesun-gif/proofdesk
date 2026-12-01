# ProofDesk — Stage 1–2 Study Report

**Project:** ProofDesk ("Document intelligence that shows its proof")  
**Date:** 2026-12-01  
**Mode:** Craft Anything Clean Room (`deep_mode = false`, `visitor_view = true`)  
**Evidence Ledger:** [`research/craft/craft_evidence.json`](craft/craft_evidence.json) (`23` observed records, `1` open unknown) · [`research/craft/CRAFT_REPORT.md`](craft/CRAFT_REPORT.md) (`7` observed findings)

---

## 0. Methodology & Licence Hygiene

Before writing a single line of ProofDesk code, we studied **6 open-source document intelligence systems** (cloned into an isolated scratch directory outside the ProofDesk repository so zero third-party or copyleft code can enter `proofdesk/`), **2025–26 document AI benchmarks** (`arXiv:2509.04469` and `OmniDocBench v1.5/v1.6`), and **6 commercial IDP leaders** via **Craft Anything v0.6.1** clean-room CDP captures at `1440px`, `768px`, and `390px` plus interactive state captures (`web_page_states_capture`).

- **Zero accounts or paid trials created.** All commercial observations come from public product pages, interactive public demo widgets, official documentation, and verified G2/Capterra/Reddit user reviews.
- **Anti-bot discipline.** `https://demo.paperless-ngx.com/` and `https://docs.paperless-ngx.com/` returned a Cloudflare challenge (`"Just a moment..."`, `ev_6fac5d0d...`, `ev_7a64d2af...`); both were closed immediately without attempting any bypass, and Paperless-ngx was studied directly from its public repository.
- **Strict licence hygiene.** Every open-source repo's root `LICENSE` file was inspected directly:

| Target | Verified Licence | Policy for ProofDesk |
|---|---|---|
| **Paperless-ngx** (`paperless-ngx/paperless-ngx`) | **GPL-3.0** | **Study only** — copy zero code |
| **Unstract** (`Zipstack/unstract`) | **AGPL-3.0** | **Study only** — copy zero code |
| **Sparrow** (`katanaml/sparrow`) | **GPL-3.0** | **Study only** — copy zero code (caught via root `LICENSE` inspection) |
| **PyMuPDF (`fitz`)** *(default PDF lib in brief)* | **AGPL-3.0** (dual) | **Avoided** — replaced by Apache-2.0/BSD-3 `pypdfium2` + MIT `pdfplumber` (see §1.7) |
| **Docling** (`docling-project/docling`) | **MIT** | Permissive — studied architecture; avoided heavy PyTorch runtime bloat |
| **invoice2data** (`invoice-x/invoice2data`) | **MIT** | Permissive — patterns adapted with attribution in `THIRD_PARTY_NOTICES.md` |
| **RapidOCR** (`RapidAI/RapidOCR`) | **Apache-2.0** | Permissive — **selected as primary CPU ONNX OCR engine** |
| **docTR** (`mindee/doctr`) | **Apache-2.0** | Permissive — evaluated and rejected as default due to PyTorch/TF footprint |

---

## 1. Open-Source Systems Deep Study

### 1.1 Paperless-ngx (GPL-3.0 — Study Only)
Inspected files: `src/documents/consumer.py`, `src/documents/tasks.py`, `src/documents/models.py`, `src-ui/src/app/components/`.

- **What works brilliantly (Observed):**
  - **Explicit preflight & staged consumer pipeline:** `ConsumerPreflightPlugin` validates existence, exact-hash duplicate detection (`pre_check_duplicate` → `ConsumeFileDuplicateError`), and directory permissions before invoking `ConsumerPlugin`.
  - **Fine-grained stage enum (`ConsumerStatusShortMessage`):** `NEW_FILE` → `UNSUPPORTED_TYPE` / `DOCUMENT_ALREADY_EXISTS` → `PARSING_DOCUMENT` → `GENERATING_THUMBNAIL` → `PARSE_DATE` → `SAVE_DOCUMENT` → `FINISHED` | `FAILED`.
  - **Durable task model (`PaperlessTask`):** Persists Celery `PENDING`, `STARTED`, `SUCCESS`, `FAILURE`, `date_started`, and error result so failed jobs remain visible and retryable after worker restarts.
  - **Live progress push (`_send_progress`):** Emits step-level progress updates to the frontend rather than forcing blind polling.
  - **Frontend layout:** Clean separation into `dashboard`, `document-list`, `document-detail`, `file-drop`, and `manage` views with bulk actions (`bulk_operations.py`) and `sanity_checker.py`.
- **Gaps for ProofDesk:**
  - Built for personal/archival document tagging, not structured financial extraction (no line-item tables, no math validation rules, no bounding-box grounding per field, no cross-document reconciliation).
  - Processes a document as one monolithic Celery task (`consume_file`), which stalls on 1,000-page PDFs instead of fanning out per page.

### 1.2 Unstract (AGPL-3.0 — Study Only)
Inspected files: `backend/prompt_studio/prompt_studio_core_v2/constants.py`, `backend/prompt_studio/prompt_studio_output_manager_v2/models.py`, `backend/api_v2/`.

- **What works brilliantly (Observed):**
  - **Clean separation of prompt specs, indexing, and output records:** `PromptStudioOutputManager` stores `output`, `context`, `challenge_data`, `highlight_data`, `confidence_data`, `word_confidence_data`, and `eval_metrics` per run (`run_id`).
  - **API deployment ergonomics (`api_v2`):** Dedicated `api_key_validator.py`, `rate_limiter.py`, `openapi_schema.py`, and explicit `ImageModePageLimitExceeded` / `ExtractionAPIError` error hierarchies.
- **Gaps for ProofDesk:**
  - **Proof features are OFF by default:** Observed directly in `constants.py` lines 214–216: `DEFAULT_ENABLE_CHALLENGE = False`, `DEFAULT_ENABLE_HIGHLIGHT = False`, `DEFAULT_ENABLE_WORD_CONFIDENCE = False`.
  - **LLMChallenge doubles API cost** because it verifies via a second LLM call instead of deterministic source-text/word-box grounding.
  - Heavy multi-container microservice architecture (platform + prompt-service + runner + adapter) that is overkill for a 5-minute `docker compose up` onboarding.

### 1.3 Docling (MIT — 71.2k Stars)
Inspected via GitHub API (`docling/pipeline/`, `docling/backend/`, `docling/document_converter.py`).

- **What works brilliantly (Observed):**
  - **Backend-per-format pluggability:** Separate cleanly-isolated backends (`pypdfium2_backend.py`, `msexcel_backend.py`, `csv_backend.py`, `image_backend.py`) behind `abstract_backend.py`, feeding `threaded_standard_pdf_pipeline.py` or `vlm_pipeline.py`.
  - Uses **`pypdfium2`** (Apache-2.0/BSD-3) for fast, binary-free PDF rasterization.
- **Gaps / Trade-offs for ProofDesk:**
  - Installing Docling pulls `torch` + layout/table weights (~2–3 GB image size, slow cold build and heavy RAM use on our 16 GB / 4-core CPU host).
  - As shown in `arXiv:2509.04469` (§2), pre-converting invoices to Markdown via Docling caps downstream LLM accuracy at ~84–85% on clean invoices and drops to ~47% on scanned receipts because fine visual/spatial column cues get flattened.
  - **Decision:** Adopt Docling's clean `AbstractBackend` per-format architecture and `pypdfium2` renderer, without pulling the multi-GB PyTorch dependency into ProofDesk's default container.

### 1.4 Sparrow (`katanaml/sparrow`) (GPL-3.0 — Study Only)
Inspected files: `LICENSE`, `sparrow-ml/llm/pipelines/sparrow_parse/sparrow_parse.py`, `sparrow-ml/agents/celery_config.py`, `sparrow-ml/agents/tasks.py`.

- **Licence check (Critical catch):** Root `LICENSE` is **GNU GPL v3.0**, so Sparrow is strictly study-only.
- **What works brilliantly (Observed):**
  - Clean separation inside `SparrowParsePipeline`: `prepare_query_and_schema` (JSON schema constraint) + `read_hints_from_json` → VLM inference → explicit validation step (`_prepare_validation_query`), plus Celery orchestration (`agents/celery_config.py`) and token/cost tracking (`llm/usage_tracker.py`).
- **Gaps for ProofDesk:**
  - Validation relies heavily on another LLM prompt (`_prepare_validation_query`) rather than deterministic `Decimal` arithmetic (`Σ line_items == subtotal`, `subtotal + tax == total`) and exact/fuzzy duplicate detection.

### 1.5 invoice2data (MIT — Reusable Patterns with Attribution)
Inspected files: `src/invoice2data/extract/schema.py`, `ai/schema_json.py`, `extract/validators.py`, `extract/_dates.py`, `extract/parsers/lines.py`, `input/`.

- **What works brilliantly (Observed):**
  - **Single canonical schema registry** (`INVOICE_FIELDS`, `LINE_FIELDS`) that compiles automatically into a typed JSON Schema (`invoice_json_schema()`) for LLM structured-output fallback (`ai/fallback.py`, `ai/providers/openai_compatible.py`).
  - **Deterministic normalisers & validators:** Strict date parsing (`_dates.py`), identifier validation (`validate_iban`, `validate_vat`, `validate_bic`), and pluggable input backends (`pdfium`, `pdfplumber`, `tesseract`, `paddleocr`, `doctr`).
- **Gaps for ProofDesk:**
  - Relies on per-vendor YAML regex templates that break on unseen layouts; lacks bounding-box grounding, semantic search, and multi-invoice PDF splitting.
  - **What ProofDesk adopts:** Generic layout-agnostic deterministic invoice rules + multi-locale date/currency/Decimal normalisers as **Layer 1** (enabling full offline rules-only operation with zero API keys), backed by strict Pydantic JSON Schema for **Layer 2** LLM extraction.

### 1.6 OCR Engine Bake-Off: RapidOCR vs PaddleOCR vs docTR vs Tesseract

| Engine | Licence | Install (Win + Linux CPU) | Footprint | Word Boxes + Confidence | Verdict |
|---|---|---|---|---|---|
| **RapidOCR (`rapidocr` + `onnxruntime`)** | **Apache-2.0** | Pure `pip` wheel (Py 3.8–3.13) | ~120 MB (ONNX CPU, PP-OCRv4 models) | Yes: `boxes`, `txts`, `scores`, `return_word_box=True`, `map_boxes_to_original` | **Winner (Primary OCR)** |
| **PaddleOCR (`paddlepaddle` + `paddleocr`)** | Apache-2.0 | Heavy `paddlepaddle` wheel; frequent Win/Py3.12+ ABI breakage | ~1.2+ GB | Yes | Rejected as default (same PP-OCR models as RapidOCR without Paddle bloat) |
| **docTR (`python-doctr`)** | Apache-2.0 | Requires `torch` or `tensorflow` | ~2.5+ GB | Yes | Rejected (too heavy for CPU Docker quickstart) |
| **Tesseract (`pytesseract`)** | Apache-2.0 | Requires OS binary (`tesseract-ocr`) | ~80 MB + OS pkg | Yes (`image_to_data`) | **Optional fallback** behind `OCREngine` interface |

### 1.7 PDF Engine Licence Hygiene Catch: PyMuPDF vs `pypdfium2` + `pdfplumber`
The brief suggests PyMuPDF (`fitz`) by default and explicitly permits architecture refinements with a written reason in `BLUEPRINT.md`. Direct licence inspection confirms **PyMuPDF is dual-licensed under AGPL-3.0 / commercial**, which conflicts with ProofDesk's proprietary Evaluation Licence (`LICENSE_DRAFT.md`) and Rule 2 (no AGPL dependencies). Swapping PyMuPDF for **`pypdfium2` (Apache-2.0 / BSD-3-Clause)** for 300 DPI page rendering + **`pdfplumber` (MIT)** for digital PDF text + exact word bounding boxes preserves fast native text extraction, fast C++ PDFium rendering, zero OS binaries, and **100% MIT/Apache-2.0/BSD-3-Clause compliance**.

---

## 2. 2025–26 Benchmarks & Chosen Extraction Strategy

- **`arXiv:2509.04469`** (*"Multi-Modal Vision vs. Text-Based Parsing: Benchmarking LLM Strategies for Invoice Processing"*, David Berghaus et al., Fraunhofer IAIS & Lamarr Institute): Benchmarked 8 SOTA models (Gemini 2.5 series, GPT-5 series, Gemma 3) on clean invoices, scanned invoices, and scanned receipts comparing **direct multi-modal vision** vs **Docling/SmolDocling text-to-Markdown parsing + LLM**. Key measured results:
  - **Gemini 2.5 Pro (native multi-modal vision):** **96.50%** exact field accuracy on clean invoices, **92.71%** on scanned invoices, **87.46%** on scanned receipts.
  - **Docling Markdown → LLM ceiling:** Pre-parsing into Markdown flattened visual column/table structure and capped nearly all models at **84–85%** on clean invoices (`~85.14%`) and **~47.00%** max on scanned receipts.
  - **Latency & cost trade-off:** Sending high-res images for every digital page burns vision tokens and latency; text+layout extraction is orders of magnitude faster and cheaper on clean digital PDFs.
- **`OmniDocBench` v1.5/v1.6 & `Real5-OmniDocBench`** (OpenDataLab / CVPR 2025–26): Specialized compact document VLMs (**PaddleOCR-VL-1.6** 0.9B scoring >96% overall, **MinerU2.5** 1.2B, **dots.ocr** 3B) dominate academic/complex-layout PDF parsing, while **Real5-OmniDocBench** proves that skew, blur, shadow, and scan noise remain the primary failure modes in production OCR—validating our OpenCV preprocessing pass (deskew, CLAHE contrast, denoise, upscale small text) before OCR.

**ProofDesk's Chosen Extraction Strategy (and Why):**  
Rather than choosing either brittle text-only parsing (which `arXiv:2509.04469` proves loses layout nuance on scans/receipts) or opaque pure-VLM extraction (which hallucinates values, lacks guaranteed pixel-accurate bounding boxes, and fails completely without an API key), ProofDesk implements a **3-layer Evidence-Grounded Hybrid Pipeline**:
1. **Layer 1 — Deterministic Extraction + Word-Box Coordinate Index (Offline, $0):** Digital PDFs extract text + exact word bounding boxes via `pdfplumber`/`pypdfium2`; scanned PDFs and images run OpenCV quality restoration + `RapidOCR` (ONNX CPU, `return_word_box=True`) to produce the same unified word-box index with per-word OCR confidence; spreadsheets parse all sheets with cached values (`openpyxl data_only=True`, `xlrd`, encoding-sniffed CSV) and synonym header mapping. Layout-aware deterministic rules + normalisers (`Decimal`, ISO 8601 dates, ISO 4217 currencies) extract all 9 fields + line items so ProofDesk runs end-to-end with **zero API keys** (`rules-only` mode).
2. **Layer 2 — Pluggable Multimodal / Structured LLM Enrichment (`temperature=0`, strict Pydantic JSON Schema):** When `GEMINI_API_KEY` (free tier), local Ollama, or an OpenAI-compatible endpoint is configured, ProofDesk sends structured text + coordinates for clean digital pages AND attaches the rendered page image for scanned/image/ambiguous pages (capturing the 92.7–96.5% multimodal ceiling from `arXiv:2509.04469` without paying vision latency on clean digital pages or spreadsheets).
3. **Layer 3 — Mandatory Deterministic Grounding Gate:** Every non-null value proposed by Layer 1 or Layer 2 is verified against the document's normalised word-box / spreadsheet cell index. Grounded values receive `{page, bbox, snippet, method, confidence}` (combining OCR confidence, rule/LLM agreement, and grounding match quality). **Any LLM-proposed value that cannot be grounded in the source document is rejected and returned as `null` with an explicit `ungrounded_reason`**, eliminating silent hallucinations by construction.

---

## 3. Commercial IDP Leaders — Clean-Room UX & Design Study

All 6 commercial leaders were captured clean-room at `1440px`, `768px`, and `390px` via Craft Anything (`research/craft/captures/`), visually inspected via cropped screenshots, and cross-referenced against official UX docs and G2/Capterra/Reddit 1–2 star reviews.

### 3.1 Measured Design Tokens & Capture Evidence

| Leader | Craft Anything Evidence IDs | Observed Typography | Observed Palette (BG / Ink / Accent / Semantic) | Observed UI Strengths |
|---|---|---|---|---|
| **Docsumo** (`docsumo.com/solutions/invoice-processing-software`) | `ev_842f45d1` (open), `ev_44d2e5b5` (1440/768/390), `ev_bde3d043` (4 states) | `Geist` + `Geist Mono` (`11–16px` UI, `44–60px` display) | Warm `#f7f6f2` canvas, `#ffffff` cards, `#0f1117` ink, `#4d61fc` indigo CTA, `#e2f5ec`/`#0b7a52` verified green, `#fef3c7`/`#b45309` warning amber | **Best editorial clarity:** 4-stage pipeline header (`COLLECT → CLASSIFY → EXTRACT → VERIFY`), monospace tabular numbers, inline confidence pills (`99%`), inline amber exception pill (`Over PO quantity`), clean Invoice Data Table queue with status chips (`Review`/`Processed`) and natural-language filter bar. |
| **Nanonets** (`nanonets.com/ocr-api/invoice-ocr`) | `ev_8e7b1534` (open), `ev_85d5d5f2` (1440/768/390), `ev_b16cdf9d` (4 states) | `Inter` (`12–18px` UI, `32–46px` headings) | `#ffffff` / `#f8f9ff` surfaces, `#101828` / `#667085` text, `#546fff` primary blue, `#1b2139` dark navy | Frictionless above-the-fold split-screen ("Try it out yourself": PDF viewer left, flat fields table + tabbed sections right: `Vendor details | Amounts | Payment method | Status | Flags`). |
| **Mindee** (`mindee.com/product/invoice-ocr-api`) | `ev_6384bcfb` (open), `ev_71702485` (1440/768/390), `ev_f1664cd3` (4 states) | `Manrope` + `ui-monospace` (`12–16px` UI) | Dark `#020817` / `#1e293b` + Light `#f5f9ff` / `#ffffff`, `#fd3246` coral highlight, `#2bc46d` green, `#ffb98a` amber | **Best dark-mode proof visualization:** Color-matched bounding box directly on invoice synced to typed JSON with green (`0.99`) vs amber (`0.81`) confidence scores and compact latency summary (`9 fields · 3 line items · 1.9 s`). |
| **Azure AI Document Intelligence** (`azure.microsoft.com` + `learn.microsoft.com/.../prebuilt/invoice`) | `ev_f79c40a6`, `ev_582f70e8`, `ev_4f317c51`, `ev_ec64c6c6`, `ev_54be1a06` (Studio UI screenshot) | `Segoe UI Variable` + `SFMono-Regular` (`13–16px`) | `#ffffff` / `#fafafa` / `#f4fafd`, `#0078d4` / `#0f6cbd` blue, `#161616` ink | **Best bounding-box color pairing:** Document canvas with color-coded bounding boxes + bottom pagination (`< 1 of 1 >`) and zoom/fit/rotate bar, paired with right-hand `Values | Result | Code` tabs, matching colored dots, page tags (`#1`), and right-aligned confidence %. |
| **Rossum (Coupa)** (`rossum.ai/solutions/`) | `ev_89b6dc10` (open), `ev_f3ed84bb` (1440/768/390), `ev_aeb3d289` (1 state) | `Inter` (`13–17px` UI) | `#ffffff` / `#f3f3f6` cards, `#161d27` dark header, `#251e2c` ink, `#006fe8` blue | **Best keyboard-first validation ergonomics (from official docs):** `Tab` next field, `Enter` jump to next unverified field, `Arrow` keys in line-item grid, `Alt` hold to reveal OCR bounding-box suggestions, checkmark pre-validation ticks when above threshold. |
| **Google Document AI** (`cloud.google.com/document-ai`) | `ev_50322236` (open), `ev_1805d478` (1440/768/390), `ev_83aea0fa` (4 states) | `Google Sans` / `Google Sans Text` (`14–16px`) | `#ffffff` / `#f8f9fc`, `#202124` / `#5f6368` ink, `#0b57d0` blue, `#008052` green | Strong mental model of modular document stages (OCR parser, splitter for multi-invoice composite PDFs, classifier, custom extractor). |

### 3.2 Review-Screen UX & User Complaints (G2, Capterra, Reddit 1–2 Star Reviews)

| Leader | Review Layout & Confidence | Correction & Line-Item Flow | Duplicates & Exceptions | Documented 1–2 Star User Complaints (Our Unfair Upgrade Targets) |
|---|---|---|---|---|
| **Rossum** | Split-screen (fields left, PDF right); ticks for pre-validated fields; color boxes on focus. | `Tab`/`Enter`/`Alt` shortcuts; Magic Grid for line items; drag-fill handle. | Queue routing + duplicate hooks via custom extensions. | **Steep learning curve & overwhelming screen** for non-technical AP staff; convoluted extension/schema setup; bulk export caps (e.g., 500 docs); enterprise-only pricing. |
| **Nanonets** | Split-screen (PDF left, tabbed fields right); color confidence flags. | Inline click-to-edit + retrain trigger; nested table editor. | Workflow pause + Slack/email routing on low confidence or master-data mismatch. | **Silent / messy-scan overrides slow ops**; dense line-item grids on multi-page invoices; processing speed fluctuations; expensive across multiple low-volume models; public demo omits proof snippets & math flags. |
| **Docsumo** | Finance-focused split view; green/amber confidence pills; tabular queue. | Spreadsheet-like field & table editing; click field → highlights bbox. | Math checks & duplicates on base; **vendor master & PO cross-checks locked to Enterprise plan** (verified in `docsumo_top.png` & `docsumo_mid.png`!). | **Field customisation requires IT/support**; "silent" wrong-bbox extractions slip through without strict rules; dense sidebars; cross-document reconciliation paywalled. |
| **Mindee** | API-first JSON + HITL side-by-side preview; green/amber field scores. | Inline JSON/form correction; bounding box highlight on hover. | Developer must wire duplicate detection & math rules externally. | **Not a turnkey AP review app** for non-developers; OCR drops on degraded/low-res mobile photos without preprocessing. |
| **Azure DI Studio** | Canvas left + `Values \| Result \| Code` right; color dots + page pills (`#1`) + `%` scores. | **Read-only developer playground** (labeling only, no production AP editing). | None built-in (must build externally in Power Automate / custom app). | **No production review inbox**; **no native webhooks** (heavy polling burden); **overconfident scores** on subtle OCR digit errors (`8` vs `3`); rotated-page bbox misalignment in custom UIs. |
| **Google Doc AI** | Cloud Console Workbench; entity overlays + confidence thresholds. | Developer console evaluation only; HITL requires external web app. | None built-in; external GCP workflow required. | **No native AP review workspace**; rigid page-based cloud lock-in; complex custom training & table-labeling curve; confidence scores uncalibrated to financial risk. |

### 3.3 Five Industry-Wide Gaps ProofDesk Turns Into Headline Features
1. **Values without visible proof → Always-on Source Proof:** Competitors show a confidence number (`98%`) without proving *why* or *where* it came from—and cloud models can be 95% confident on a hallucinated digit. ProofDesk pairs every value with `{page, bbox, snippet, method}` and **refuses to return ungrounded guesses (`null` + reason)**.
2. **Cross-document reconciliation paywalled → First-class Reconcile Workspace:** Docsumo explicitly locks cross-checking to Enterprise; Azure/Google/Mindee omit it altogether. ProofDesk makes **PDF↔PDF, PDF↔Excel, and PDF↔CSV Reconciliation** (exact + fuzzy matching, side-by-side field diffs, CSV/XLSX export) a core screen and API.
3. **Overwhelming or developer-only review UIs → Calm, Keyboard-First Review Workspace:** Combining Docsumo's warm-neutral editorial legibility, Mindee's dark-mode precision, Azure Studio's color-linked document badges + bottom zoom/page bar, and Rossum's `Tab`/`Enter`/`J`/`K` speed—with validation alerts pinned cleanly on top and zero setup wizard.
4. **Polling-heavy black-box batch processing → Page-Level Parallel Fan-Out + Live SSE:** Instead of Azure's polling loop or Paperless-ngx's monolithic per-file task, ProofDesk splits large PDFs (up to ~1,000 pages) into parallel page tasks with real-time per-page SSE progress and partial-success resilience (one corrupt page never kills the other 999).
5. **Cloud lock-in & paid API meters → $0 Local-First Architecture:** Full functionality offline with zero API keys (`rules-only` mode, local `RapidOCR` ONNX, local `fastembed` `bge-small-en-v1.5`, PostgreSQL + `pgvector`), seamlessly upgrading to multimodal Gemini (free tier) or Ollama when configured.
