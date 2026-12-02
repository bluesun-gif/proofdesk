# ProofDesk × n8n Webhook Automation

This directory provides ready-to-import **n8n** workflows and an optional Docker Compose overlay that connect ProofDesk's outgoing **HMAC-SHA256 signed webhooks** to downstream ERP, accounting, and review workflows.

## Architecture

```text
  Email / Upload Intake (n8n)
        │  POST /api/v1/documents (X-API-Key)
        ▼
  ProofDesk API + Celery Workers (OCR → Extract → Ground → Validate)
        │  POST /webhook/proofdesk-events
        │  Headers: X-ProofDesk-Event, X-ProofDesk-Delivery,
        │           X-ProofDesk-Timestamp, X-ProofDesk-Signature: t=...,v1=...
        ▼
  n8n: Verify HMAC-SHA256 Signature (timingSafeEqual + 300 s replay check)
        ├── Invalid signature ──────────────────────▶ HTTP 401 Unauthorized
        └── Valid signature ─▶ Route by Event Type
              ├── document.extracted / approved ────▶ Format Clean Ledger Row ─▶ ERP / Sheets / CSV
              ├── document.needs_review ────────────▶ Build Review Alert ──────▶ Email / Slack + review_url
              └── document.failed ──────────────────▶ Build Failure Alert ─────▶ Ops Triage Queue
```

## Files Included

- [`proofdesk_invoice_automation.json`](proofdesk_invoice_automation.json) — 9-node webhook receiver that verifies `X-ProofDesk-Signature` with Node `crypto.timingSafeEqual`, enforces a 300-second replay tolerance, rejects invalid signatures with `401`, and branches clean invoices, flagged invoices (`needs_review`), and failed documents.
- [`email_to_proofdesk_ingest.json`](email_to_proofdesk_ingest.json) — Companion intake workflow that uploads incoming attachments directly to `POST /api/v1/documents` (swap the trigger node with n8n's `Email Trigger (IMAP)` or `Gmail Trigger` for inbox automation).
- [`docker-compose.n8n.yml`](docker-compose.n8n.yml) — Optional Docker Compose overlay that starts `n8n` on port `5678` on the same network as ProofDesk without modifying the default 5-container stack.

## Quick Start

### 1. Start ProofDesk + n8n Together

```bash
# Set a shared webhook signing secret in .env (optional; or copy the generated whsec_... secret in step 3)
export PROOFDESK_WEBHOOK_SECRET="whsec_replace_with_your_shared_secret"

docker compose -f docker-compose.yml -f integrations/n8n/docker-compose.n8n.yml up -d
```

Open n8n at `http://localhost:5678`, go to **Workflows → Import from File**, import `integrations/n8n/proofdesk_invoice_automation.json`, and toggle the workflow **Active**.

### 2. Register the n8n Webhook in ProofDesk

```bash
curl -X POST http://localhost:8000/api/v1/webhooks \
  -H "X-API-Key: ${PROOFDESK_API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "n8n Invoice Router",
    "url": "http://n8n:5678/webhook/proofdesk-events",
    "secret": "replace-with-your-shared-secret",
    "events": [
      "document.extracted",
      "document.needs_review",
      "document.failed",
      "document.approved"
    ]
  }'
```

*(Alternatively, set `PROOFDESK_WEBHOOK_URL=http://n8n:5678/webhook/proofdesk-events` and `PROOFDESK_WEBHOOK_SECRET=...` in `.env` for zero-registration single-target dispatch.)*

### 3. Send a Signed Connectivity Ping

```bash
curl -X POST http://localhost:8000/api/v1/webhooks/<WEBHOOK_ID>/test \
  -H "X-API-Key: ${PROOFDESK_API_KEY}"
```

Inspect delivery logs (`GET /api/v1/webhooks/<WEBHOOK_ID>/deliveries`) or replay any past delivery with a fresh timestamp signature (`POST /api/v1/webhooks/deliveries/<DELIVERY_ID>/replay`).

## HMAC-SHA256 Signature Specification

Every outgoing delivery carries:

| Header | Example | Description |
|---|---|---|
| `X-ProofDesk-Event` | `document.needs_review` | Event name (`document.extracted`, `document.needs_review`, `document.failed`, `document.approved`, `webhook.test`) |
| `X-ProofDesk-Delivery` | `8c12...` | Unique UUID for idempotency on the receiver side |
| `X-ProofDesk-Timestamp` | `1765000000` | Unix epoch seconds when the request was signed |
| `X-ProofDesk-Signature` | `t=1765000000,v1=<hex>` | `HMAC_SHA256(secret, "{timestamp}.{raw_utf8_body}")` |

### Python Verification Snippet

```python
import hashlib, hmac, time

def verify(raw_body: bytes, header: str, secret: str, tolerance: int = 300) -> bool:
    parts = dict(seg.split("=", 1) for seg in header.split(",") if "=" in seg)
    ts = int(parts["t"])
    if abs(int(time.time()) - ts) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts["v1"])
```

## Security Controls

- **Constant-time HMAC verification & 300 s replay protection** in both ProofDesk (`app.pipeline.webhooks.verify_webhook_signature`) and the n8n workflow.
- **SSRF protection:** Cloud metadata hosts (`169.254.169.254`, `169.254.170.2`, `metadata.google.internal`) and non-HTTP(S) schemes are always rejected. Set `PROOFDESK_WEBHOOK_ALLOW_PRIVATE_URLS=false` in production to block loopback and RFC1918 targets.
- **Secret masking:** Raw signing secrets are returned once on `POST /api/v1/webhooks` and masked (`whsec_****xxxx`) in `GET /api/v1/webhooks`.
- **Non-blocking delivery with retries:** Transient `429` / `5xx` / connection failures retry up to `PROOFDESK_WEBHOOK_MAX_ATTEMPTS` (default `3`) with backoff and never break document ingestion.
