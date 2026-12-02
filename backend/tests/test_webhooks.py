"""Tests for outgoing HMAC-SHA256 webhooks: signing, SSRF guard, CRUD API, live HTTP delivery, retries, and replay."""

from __future__ import annotations

import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import create_app
from app.pipeline.webhooks import (
    mask_webhook_secret,
    sign_webhook_payload,
    validate_webhook_events,
    validate_webhook_url,
    verify_webhook_signature,
)


def _make_invoice_pdf(invoice_no: str = "INV-2026-9001", total: str = "440.00") -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setFont("Helvetica", 11)
    lines = [
        "INVOICE",
        "From: Northwind Cloud Services Ltd.",
        "Bill To: Acme Retail Corp.",
        f"Invoice Number: {invoice_no}",
        "Invoice Date: 2026-11-15",
        "Description   Qty   Unit Price   Amount",
        "Cloud Hosting   1      400.00     400.00",
        "Subtotal: USD 400.00",
        "Tax: USD 40.00",
        f"Total: USD {total}",
    ]
    y = 740
    for ln in lines:
        c.drawString(50, y, ln)
        y -= 20
    c.showPage()
    c.save()
    return buf.getvalue()


class _RecordingReceiver:
    """In-process ephemeral localhost HTTP receiver for live end-to-end webhook delivery tests."""

    def __init__(self, fail_first_n: int = 0) -> None:
        self.received: list[dict[str, Any]] = []
        self._fail_remaining = fail_first_n
        self._lock = threading.Lock()
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                with parent._lock:
                    parent.received.append({"path": self.path, "headers": hdrs, "raw": raw})
                    should_fail = parent._fail_remaining > 0
                    if should_fail:
                        parent._fail_remaining -= 1

                if should_fail:
                    self.send_response(503)
                    self.end_headers()
                    self.wfile.write(b'{"error":"temporary upstream outage"}')
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"ok":true}')

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self._server.server_port
        self.url = f"http://127.0.0.1:{self.port}/webhook/proofdesk-events"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> _RecordingReceiver:
        self._thread.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture()
def webhook_client(tmp_path: Path):
    db_file = tmp_path / "test_webhooks.db"
    test_engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=test_engine)
    TestingSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)

    test_settings = Settings(
        _env_file=None,
        PROOFDESK_API_KEY="test-write-key",
        PROOFDESK_JWT_SECRET="test-jwt-secret-32-bytes-minimum",
        PROOFDESK_STORAGE_DIR=str(tmp_path / "storage"),
        DATABASE_URL=f"sqlite:///{db_file}",
        PROOFDESK_WEBHOOK_ALLOW_PRIVATE_URLS=True,
        PROOFDESK_WEBHOOK_MAX_ATTEMPTS=3,
        PROOFDESK_WEBHOOK_TIMEOUT_SECONDS=4.0,
        GEMINI_API_KEY="",
    )

    def _override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app = create_app()
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: test_settings

    with TestClient(app) as client:
        yield client, {"X-API-Key": "test-write-key"}

    test_engine.dispose()


def test_hmac_sign_and_verify_roundtrip_and_replay_guard() -> None:
    body = b'{"event":"document.extracted","total":"440.00"}'
    secret = "whsec_unit_test_secret_123456"
    now = 1_765_000_000

    ts, header = sign_webhook_payload(body, secret, timestamp=now)
    assert ts == now
    assert header.startswith(f"t={now},v1=")
    assert verify_webhook_signature(body, header, secret, tolerance_seconds=300, now=now + 60) is True
    # Tampered body fails
    assert verify_webhook_signature(body + b" ", header, secret, tolerance_seconds=300, now=now + 60) is False
    # Wrong secret fails
    assert verify_webhook_signature(body, header, "wrong-secret", tolerance_seconds=300, now=now + 60) is False
    # Expired replay window fails
    assert verify_webhook_signature(body, header, secret, tolerance_seconds=300, now=now + 601) is False
    # Malformed header fails
    assert verify_webhook_signature(body, "v1=abc", secret, tolerance_seconds=300, now=now) is False


def test_ssrf_url_validation_and_secret_masking() -> None:
    assert validate_webhook_url("https://hooks.example.com/in", allow_private_urls=False) == "https://hooks.example.com/in"
    assert validate_webhook_url("http://127.0.0.1:5678/webhook/test", allow_private_urls=True).startswith("http://127.0.0.1")

    # Always reject cloud metadata and non-http schemes
    for bad in [
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "file:///etc/passwd",
        "ftp://example.com/hook",
        "not-a-url",
    ]:
        with pytest.raises(ValueError):
            validate_webhook_url(bad, allow_private_urls=True)

    # Reject loopback/RFC1918 when private URLs are disallowed
    for priv in ["http://127.0.0.1:5678/hook", "http://localhost:5678/hook", "http://10.0.0.5/hook"]:
        with pytest.raises(ValueError):
            validate_webhook_url(priv, allow_private_urls=False)

    assert mask_webhook_secret("whsec_abcdef1234567890") == "whsec_****7890"
    assert validate_webhook_events(None) == [
        "document.extracted",
        "document.needs_review",
        "document.failed",
        "document.approved",
    ]
    with pytest.raises(ValueError):
        validate_webhook_events(["document.unknown_event"])


def test_webhook_crud_test_ping_and_live_document_lifecycle(webhook_client) -> None:
    client, headers = webhook_client

    with _RecordingReceiver() as receiver:
        # Unauthenticated create fails
        assert client.post("/api/v1/webhooks", json={"name": "n8n", "url": receiver.url}).status_code == 401

        # Create endpoint
        created = client.post(
            "/api/v1/webhooks",
            headers=headers,
            json={
                "name": "n8n Invoice Router",
                "url": receiver.url,
                "events": ["document.extracted", "document.needs_review", "document.approved", "document.failed"],
            },
        )
        assert created.status_code == 201, created.text
        ep = created.json()
        secret = ep["secret"]
        assert secret.startswith("whsec_")
        assert ep["secret_preview"].endswith(secret[-4:])

        # List masks full secret
        listed = client.get("/api/v1/webhooks")
        assert listed.status_code == 200
        assert "secret" not in listed.json()["items"][0]

        # 1. Live signed test ping
        ping = client.post(f"/api/v1/webhooks/{ep['id']}/test", headers=headers)
        assert ping.status_code == 200
        assert ping.json()["status"] == "succeeded"
        assert ping.json()["http_status"] == 200
        assert len(receiver.received) == 1
        req0 = receiver.received[0]
        assert req0["headers"]["x-proofdesk-event"] == "webhook.test"
        assert verify_webhook_signature(req0["raw"], req0["headers"]["x-proofdesk-signature"], secret)

        # 2. Upload a clean digital PDF -> triggers document.extracted webhook automatically
        pdf_bytes = _make_invoice_pdf("INV-2026-9001", "440.00")
        up = client.post(
            "/api/v1/documents?wait=true&force_rules_only=true",
            headers=headers,
            files=[("files", ("clean_inv.pdf", pdf_bytes, "application/pdf"))],
        )
        assert up.status_code == 202, up.text
        doc_id = up.json()["results"][0]["document_ids"][0]

        assert len(receiver.received) == 2
        req1 = receiver.received[1]
        assert verify_webhook_signature(req1["raw"], req1["headers"]["x-proofdesk-signature"], secret)
        payload1 = json.loads(req1["raw"].decode("utf-8"))
        assert payload1["event"] in {"document.extracted", "document.needs_review"}
        assert payload1["document"]["id"] == doc_id
        assert payload1["extraction"]["invoice_number"] == "INV-2026-9001"
        assert payload1["extraction"]["total"] == "440.00"

        # 3. Approve document -> triggers document.approved webhook automatically
        app_resp = client.post(f"/api/v1/documents/{doc_id}/approve", headers=headers)
        assert app_resp.status_code == 200
        assert len(receiver.received) == 3
        req2 = receiver.received[2]
        assert req2["headers"]["x-proofdesk-event"] == "document.approved"
        assert verify_webhook_signature(req2["raw"], req2["headers"]["x-proofdesk-signature"], secret)

        # 4. Upload a math-mismatch trap PDF -> triggers document.needs_review with validation_issues
        trap_pdf = _make_invoice_pdf("INV-2026-9002", "999.00")
        up_trap = client.post(
            "/api/v1/documents?wait=true&force_rules_only=true",
            headers=headers,
            files=[("files", ("trap_inv.pdf", trap_pdf, "application/pdf"))],
        )
        assert up_trap.status_code == 202
        assert len(receiver.received) == 4
        req3 = receiver.received[3]
        assert req3["headers"]["x-proofdesk-event"] == "document.needs_review"
        payload3 = json.loads(req3["raw"].decode("utf-8"))
        assert payload3["document"]["needs_review"] is True
        assert any(iss["rule_code"] == "TOTAL_MATH_MISMATCH" for iss in payload3["validation_issues"])

        # 4b. Upload a corrupt PDF -> triggers document.failed webhook
        up_bad = client.post(
            "/api/v1/documents?wait=true&force_rules_only=true",
            headers=headers,
            files=[("files", ("corrupt.pdf", b"%PDF-1.4\nthis-is-broken-garbage", "application/pdf"))],
        )
        assert up_bad.status_code == 202
        assert len(receiver.received) == 5
        req4 = receiver.received[4]
        assert req4["headers"]["x-proofdesk-event"] == "document.failed"
        assert verify_webhook_signature(req4["raw"], req4["headers"]["x-proofdesk-signature"], secret)

        # 5. Inspect deliveries + replay one delivery
        deliveries = client.get(f"/api/v1/webhooks/{ep['id']}/deliveries")
        assert deliveries.status_code == 200
        assert deliveries.json()["total"] == 5
        first_deliv_id = deliveries.json()["items"][0]["id"]

        replay = client.post(f"/api/v1/webhooks/deliveries/{first_deliv_id}/replay", headers=headers)
        assert replay.status_code == 200
        assert replay.json()["status"] == "succeeded"
        assert len(receiver.received) == 6

        # 6. Disable endpoint -> no further deliveries
        upd = client.patch(f"/api/v1/webhooks/{ep['id']}", headers=headers, json={"enabled": False})
        assert upd.status_code == 200
        assert upd.json()["enabled"] is False

        # 7. Delete endpoint
        dele = client.delete(f"/api/v1/webhooks/{ep['id']}", headers=headers)
        assert dele.status_code == 200
        assert dele.json()["deleted"] is True


def test_webhook_retries_transient_503_and_recovers(webhook_client) -> None:
    client, headers = webhook_client

    with _RecordingReceiver(fail_first_n=2) as receiver:
        created = client.post(
            "/api/v1/webhooks",
            headers=headers,
            json={"name": "Flaky Receiver", "url": receiver.url},
        )
        assert created.status_code == 201
        ep_id = created.json()["id"]

        t0 = time.monotonic()
        ping = client.post(f"/api/v1/webhooks/{ep_id}/test", headers=headers)
        assert ping.status_code == 200
        body = ping.json()
        assert body["status"] == "succeeded"
        assert body["attempt_count"] == 3
        assert body["http_status"] == 200
        assert len(receiver.received) == 3
        assert time.monotonic() - t0 < 10.0


def test_n8n_workflow_json_is_valid_and_well_formed() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / "integrations" / "n8n" / "proofdesk_invoice_automation.json"
    intake_path = repo_root / "integrations" / "n8n" / "email_to_proofdesk_ingest.json"
    assert wf_path.exists(), "Missing integrations/n8n/proofdesk_invoice_automation.json"
    assert intake_path.exists(), "Missing integrations/n8n/email_to_proofdesk_ingest.json"

    wf = json.loads(wf_path.read_text(encoding="utf-8"))
    node_names = {n["name"] for n in wf["nodes"]}
    assert "ProofDesk Webhook Trigger" in node_names
    assert "Verify HMAC-SHA256 Signature" in node_names
    assert "Signature Valid?" in node_names
    assert "Route by Event Type" in node_names
    assert "Format Clean Ledger Row" in node_names
    assert "Build Review Alert Payload" in node_names
    assert "Respond 401 Unauthorized" in node_names
    assert "Respond 200 Accepted" in node_names
    assert wf["settings"]["executionOrder"] == "v1"


def test_n8n_code_node_verifies_python_hmac_signature() -> None:
    """Execute the exact n8n Verify HMAC-SHA256 Signature jsCode in Node against Python-signed payloads."""
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available in environment")

    repo_root = Path(__file__).resolve().parents[2]
    wf_file = repo_root / "integrations" / "n8n" / "proofdesk_invoice_automation.json"
    wf = json.loads(wf_file.read_text(encoding="utf-8"))
    code_node = next(n for n in wf["nodes"] if n["name"] == "Verify HMAC-SHA256 Signature")
    js_code = code_node["parameters"]["jsCode"]

    secret = "whsec_cross_lang_test_999"
    payload_obj = {"event": "document.extracted", "delivery_id": "deliv-1", "document": {"id": "doc-1"}}
    raw_body = json.dumps(payload_obj, separators=(",", ":"), sort_keys=True).encode()
    now_ts = int(time.time())
    _ts, valid_sig = sign_webhook_payload(raw_body, secret, timestamp=now_ts)
    _old_ts, expired_sig = sign_webhook_payload(raw_body, secret, timestamp=now_ts - 900)

    harness = """
const fs = require('fs');
const cfg = JSON.parse(fs.readFileSync(0, 'utf8'));
const fn = new Function('$env', '$input', cfg.jsCode);
const results = cfg.cases.map((c) => {
  const out = fn(
    { PROOFDESK_WEBHOOK_SECRET: cfg.secret, PROOFDESK_WEBHOOK_TOLERANCE_SECONDS: '300' },
    { first: () => ({ json: { headers: { 'x-proofdesk-signature': c.sig }, rawBody: c.raw, body: c.body } }) }
  );
  return { name: c.name, valid: out[0].json.signature_valid, reason: out[0].json.verify_reason };
});
console.log(JSON.stringify(results));
"""
    inp = {
        "jsCode": js_code,
        "secret": secret,
        "cases": [
            {"name": "valid", "sig": valid_sig, "raw": raw_body.decode(), "body": payload_obj},
            {"name": "tampered", "sig": valid_sig, "raw": raw_body.decode() + " ", "body": payload_obj},
            {"name": "expired", "sig": expired_sig, "raw": raw_body.decode(), "body": payload_obj},
            {"name": "missing", "sig": "", "raw": raw_body.decode(), "body": payload_obj},
        ],
    }
    proc = subprocess.run([node_bin, "-e", harness], input=json.dumps(inp), capture_output=True, text=True, check=True)
    res = {r["name"]: r for r in json.loads(proc.stdout)}
    assert res["valid"] == {"name": "valid", "valid": True, "reason": "ok"}
    assert res["tampered"] == {"name": "tampered", "valid": False, "reason": "signature_mismatch"}
    assert res["expired"] == {"name": "expired", "valid": False, "reason": "timestamp_out_of_window"}
    assert res["missing"] == {"name": "missing", "valid": False, "reason": "missing_signature_header"}


def test_env_static_webhook_url_delivers_without_db_registration(tmp_path: Path) -> None:
    db_file = tmp_path / "test_env_hook.db"
    test_engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=test_engine)
    TestingSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)

    with _RecordingReceiver() as receiver:
        secret = "whsec_env_only_secret_1234"
        test_settings = Settings(
            _env_file=None,
            PROOFDESK_API_KEY="test-write-key",
            PROOFDESK_JWT_SECRET="test-jwt-secret-32-bytes-minimum",
            PROOFDESK_STORAGE_DIR=str(tmp_path / "storage"),
            DATABASE_URL=f"sqlite:///{db_file}",
            PROOFDESK_WEBHOOK_URL=receiver.url,
            PROOFDESK_WEBHOOK_SECRET=secret,
            PROOFDESK_WEBHOOK_ALLOW_PRIVATE_URLS=True,
            GEMINI_API_KEY="",
        )

        def _override_db():
            db = TestingSession()
            try:
                yield db
            finally:
                db.close()

        app = create_app()
        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_settings] = lambda: test_settings

        with TestClient(app) as client:
            pdf_bytes = _make_invoice_pdf("INV-2026-ENV1", "440.00")
            up = client.post(
                "/api/v1/documents?wait=true&force_rules_only=true",
                headers={"X-API-Key": "test-write-key"},
                files=[("files", ("env_inv.pdf", pdf_bytes, "application/pdf"))],
            )
            assert up.status_code == 202
            assert len(receiver.received) == 1
            req = receiver.received[0]
            assert verify_webhook_signature(req["raw"], req["headers"]["x-proofdesk-signature"], secret)

    test_engine.dispose()

