# ProofDesk Security Posture & Vulnerability Audit

ProofDesk handles financial documents (invoices, receipts, ERP ledgers) from untrusted uploads. Security controls are built into every layer of the stack.

---

## 1. Upload & File-Handling Controls

- **Magic-Byte Verification (`backend/app/security.py`):** Every upload is inspected by binary header signatures (`%PDF-`, JPEG `FF D8 FF`, PNG `89 50 4E 47`, TIFF `II*\0`/`MM\0*`, ZIP/XLSX `PK\x03\x04`, OLE2/XLS `D0 CF 11 E0`) — never trusting client-supplied `Content-Type` headers or file extensions alone. Mismatched or unknown binaries fail cleanly with an explicit `failure_reason`.
- **Upload Size Limit & DoS Guard:** Enforced before parsing via `PROOFDESK_MAX_UPLOAD_MB` (default `50 MB`).
- **Path-Traversal Sanitization & Content-Addressed Storage:** `sanitize_filename()` strips directory components and control characters; raw files are stored under UUID/SHA-256 sharded keys (`aa/bb/<uuid>.ext`) so user filenames are never joined into filesystem paths.
- **Zero-Macro / Cached-Value Spreadsheet Reads:**
  - `.xlsx` workbooks open strictly with `openpyxl.load_workbook(..., data_only=True, read_only=True)` and `defusedxml` hardening against XML External Entity (XXE) and billion-laughs expansion attacks.
  - Formulas and VBA macros are never executed; ProofDesk reads cached cell values only.
- **Corrupt / Encrypted / Empty File Isolation:** Corrupt PDFs/images/archives, password-protected PDFs, and 0-byte files fail deterministically during preflight/parsing (`status="failed"`) without crashing the API or Celery workers.

---

## 2. Authentication, Secrets & Network Boundaries

- **Write Endpoint Authentication (`require_write_auth`):** All mutating routes (`POST /documents`, `PATCH /extraction`, `POST /approve`, `POST /jobs/*/retry`, `POST /reconciliations*`) require either a valid `X-API-Key` header or an `HS256` signed `Authorization: Bearer <jwt>` token (rejecting missing, invalid, and expired tokens with `401 Unauthorized`).
- **Server-Side API Proxy (`frontend/src/app/api/proxy/[...path]/route.ts`):** The browser never receives `PROOFDESK_API_KEY`; Next.js injects `X-API-Key` strictly on the server side when forwarding requests and streaming SSE/images to FastAPI.
- **CORS Allow-List:** Restricted via `PROOFDESK_CORS_ORIGINS` (default `http://localhost:3000,http://127.0.0.1:3000`).
- **Secrets Hygiene:** `.env` is gitignored; `.env.example` holds placeholder defaults only. In production deployments, replace `PROOFDESK_API_KEY`, `PROOFDESK_JWT_SECRET`, and Postgres credentials with high-entropy secrets from a vault/secret manager.
- **Production Fail-Fast Guard (`backend/app/config.py`):** With `PROOFDESK_ENV=production`, the API refuses to start if `PROOFDESK_API_KEY` (<24 chars) or `PROOFDESK_JWT_SECRET` (<32 chars) are still the documented dev values, if webhooks are enabled without a 32+ char `PROOFDESK_WEBHOOK_SECRET`, or if private-network webhook targets are allowed. Covered by `tests/test_production_config_guard.py`.
- **Least-Privilege Containers:** Both `proofdesk-api`/`proofdesk-worker` (`proofdesk` UID) and `proofdesk-web` (`nextjs` UID `1001`) execute as non-root Linux users.

---

## 3. AI / Prompt-Injection & Data-Residency Controls

- **Zero-Hallucination Grounding Gate (`backend/app/pipeline/grounding.py`):** Even if an adversarial invoice embeds prompt-injection text instructing an LLM to output a fabricated vendor or amount, ProofDesk validates every proposed value against real source tokens/WordBoxes and forces unproven outputs to `null` (`UNGROUNDED_FIELD`).
- **Strict JSON Output Schema:** LLM calls run at `temperature = 0.0` with JSON response schema constraints and strict Pydantic/Decimal/ISO-date normalization (`backend/app/pipeline/normalizers.py`).
- **100% Offline Data Residency Option:** Leaving `GEMINI_API_KEY` empty runs ProofDesk completely offline in **Rules-Only Mode** (local RapidOCR + local FastEmbed CPU embeddings — zero outbound API calls). Teams requiring LLM assistance inside private VPCs can point `OLLAMA_BASE_URL` to a self-hosted model.

---

## 4. Dependency Vulnerability Audit Results (re-run 2026-12-03)

### Python Backend (`pip-audit`)
- **Command:** `pip-audit --desc off` (after upgrading `Pillow>=13.0.0` and `pytest>=9.0.3` in `backend/requirements.txt` & `backend/pyproject.toml`)
- **Result:** **`No known vulnerabilities found` (0 CVEs across all runtime and test dependencies).**
- *(Prior to the Gate 4 audit bump, `pip-audit` flagged `Pillow 11.3.0` and `pytest 8.4.2`; both were remediated immediately and re-verified clean.)*

### Frontend (`npm audit --omit=dev`)
- **Command:** `cd frontend && npm audit --omit=dev`
- **Result (2026-12-03):** **`found 0 vulnerabilities`.**
- *(The 2026-12-02 audit flagged Next.js 15's bundled `postcss <=8.5.22` (`GHSA-qx2v-qp2m-jg93`, `GHSA-6g55-p6wh-862q`, `GHSA-fxqj-rqcc-2cmp`, `GHSA-r28c-9q8g-f849`). Fixed without a breaking Next.js major upgrade by pinning `postcss@^8.5.34` through npm `overrides`; `npm run build` re-verified.)*

---

## 5. Reporting Security Issues

If you discover a security concern during evaluation, please report it directly via the hiring thread rather than opening a public issue.
