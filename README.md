# ProofDesk

> **Document intelligence that shows its proof.**  
> Multi-format financial document ingestion, OCR, evidence-grounded extraction, deterministic math & duplicate validation, PDF↔PDF / PDF↔Excel reconciliation, and hybrid keyword + semantic search.

*(Gate 1 scaffold — full product docs, evaluation metrics, screenshots, and `LICENSE` will be finalised by Gate 4.)*

## Quick Start (Docker — Recommended)

Runs PostgreSQL 16 + `pgvector`, Redis 7, FastAPI (`:8000`), Celery worker, and the Next.js 15 web app (`:3000`) with zero API keys required (starts automatically in **Rules-Only Mode**):

```bash
cp .env.example .env
docker compose up --build
```

- **Health Page:** `http://localhost:3000`
- **Backend Health JSON:** `http://localhost:8000/healthz`
- **OpenAPI Swagger Docs:** `http://localhost:8000/docs`

Optionally set `GEMINI_API_KEY` (Google AI Studio free tier), `OLLAMA_BASE_URL`, or `OPENAI_COMPAT_BASE_URL` in `.env` to upgrade extraction from `rules_only` to hybrid multimodal LLM + deterministic grounding.

## No-Docker Local Development (Windows / Python 3.12 + Node 22)

1. **Backend API & tests:**
   ```powershell
   cd backend
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   pytest -v
   uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
   ```
   *(Uses local SQLite `./data/proofdesk_dev.db` automatically when `DATABASE_URL` is unset; reports Redis/Celery honestly as unavailable in `/healthz` until Docker/Redis is started.)*

2. **Frontend Health Page:**
   ```powershell
   cd frontend
   npm install
   $env:BACKEND_INTERNAL_URL="http://127.0.0.1:8000"
   npm run dev
   ```
   Open `http://localhost:3000`.

## Research & Architecture

- [`research/STUDY_REPORT.md`](research/STUDY_REPORT.md) — Open-source code study, 2025–26 benchmark analysis (`arXiv:2509.04469`, `OmniDocBench`), and clean-room Craft Anything UX study of 6 commercial IDP leaders.
- [`research/BLUEPRINT.md`](research/BLUEPRINT.md) — Feature gap matrix, final architecture (including Apache-2.0/MIT PDF & OCR stack), 12-table PostgreSQL + `pgvector` schema, API contract, and UI screen reference map.
