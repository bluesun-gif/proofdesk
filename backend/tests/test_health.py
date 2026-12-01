"""Gate 1 scaffold verification tests: health, security, config modes, storage, and schema."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.db.base import Base
from app.main import create_app
from app.security import detect_mime_from_bytes, sanitize_filename
from app.storage.local import LocalStorageBackend


def test_healthz_endpoint_and_security_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_COMPAT_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_COMPAT_API_KEY", raising=False)
    get_settings.cache_clear()
    try:
        app = create_app()
        with TestClient(app) as client:
            response = client.get("/healthz")
    finally:
        get_settings.cache_clear()
    assert response.status_code == 200
    body = response.json()
    assert body["service"] == "ProofDesk"
    assert body["status"] in {"ok", "degraded"}
    assert body["services"]["api"]["status"] == "ok"
    assert body["services"]["database"]["status"] == "ok"
    assert body["extraction_mode"] == "rules_only"
    assert "No API Key Required" in body["extraction_mode_label"]
    assert set(body["queues"]) == {"ingest", "ocr", "extract", "validate", "embed", "reconcile"}
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"


def test_openapi_docs_reachable() -> None:
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/openapi.json")
    assert resp.status_code == 200
    spec = resp.json()
    assert spec["info"]["title"] == "ProofDesk API"
    assert "/healthz" in spec["paths"]


def test_extraction_mode_auto_selection() -> None:
    s_rules = Settings(
        _env_file=None,
        GEMINI_API_KEY="",
        OLLAMA_BASE_URL="",
        OPENAI_COMPAT_BASE_URL="",
    )
    assert s_rules.active_extraction_mode == "rules_only"
    assert s_rules.active_llm_model is None

    s_gemini = Settings(_env_file=None, GEMINI_API_KEY="test-key-placeholder")
    assert s_gemini.active_extraction_mode == "gemini"
    assert s_gemini.active_llm_model == "gemini-2.5-flash"

    s_ollama = Settings(
        _env_file=None,
        GEMINI_API_KEY="",
        OLLAMA_BASE_URL="http://localhost:11434",
    )
    assert s_ollama.active_extraction_mode == "ollama"


def test_magic_bytes_and_filename_sanitization() -> None:
    assert detect_mime_from_bytes(b"%PDF-1.7\n...") == "application/pdf"
    assert detect_mime_from_bytes(b"\x89PNG\r\n\x1a\nrest") == "image/png"
    assert detect_mime_from_bytes(b"\xff\xd8\xff\xe0jpeg") == "image/jpeg"
    assert detect_mime_from_bytes(b"II*\x00tiff") == "image/tiff"
    assert detect_mime_from_bytes(b"PK\x03\x04xlsx") == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert detect_mime_from_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1xls") == (
        "application/vnd.ms-excel"
    )
    assert detect_mime_from_bytes(b"inv_no,total\nINV-1,100.00\n") == "text/csv"
    assert detect_mime_from_bytes(b"") is None
    assert sanitize_filename("../../etc/passwd;rm -rf.pdf") == "passwd_rm_-rf.pdf"


def test_local_storage_isolation(tmp_path: Path) -> None:
    store = LocalStorageBackend(tmp_path)
    key = store.save_bytes(b"invoice-bytes", suffix=".pdf")
    assert store.exists(key)
    assert store.read_bytes(key) == b"invoice-bytes"
    assert tmp_path.resolve() in store.resolve_path(key).parents
    try:
        store.resolve_path("../../outside.txt")
        raise AssertionError("Expected path traversal to be rejected")
    except ValueError:
        pass


def test_all_twelve_schema_tables_registered() -> None:
    expected = {
        "files",
        "documents",
        "pages",
        "jobs",
        "job_events",
        "extractions",
        "line_items",
        "validation_issues",
        "corrections",
        "embeddings",
        "reconciliations",
        "reconciliation_items",
    }
    assert expected.issubset(set(Base.metadata.tables.keys()))
