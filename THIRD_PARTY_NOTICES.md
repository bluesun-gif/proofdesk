# Third-Party Notices

ProofDesk uses only permissive open-source dependencies (MIT, Apache-2.0, BSD-3-Clause, PSF, ISC, PostgreSQL).  
**Copyleft hygiene:** Zero code from GPL or AGPL repositories studied during Stage 1 research (including Paperless-ngx [GPL-3.0], Unstract [AGPL-3.0], Sparrow [GPL-3.0], and PyMuPDF [AGPL-3.0]) is included or linked in ProofDesk.

## Core Runtime Dependencies

| Component | Licence | Usage in ProofDesk |
|---|---|---|
| FastAPI / Starlette / Pydantic | MIT | REST API, OpenAPI schema, strict JSON validation |
| Uvicorn | BSD-3-Clause | ASGI server |
| SQLAlchemy / Alembic | MIT | ORM and database migrations |
| psycopg | LGPL-3.0 (dynamic PyPI package) | PostgreSQL 16 driver |
| pgvector (`pgvector/pgvector`) | PostgreSQL | Vector similarity search inside PostgreSQL |
| Celery | BSD-3-Clause | Distributed task queue & page fan-out |
| Redis (`redis-py`) | MIT | Broker, pub/sub SSE transport, caching |
| pypdfium2 | Apache-2.0 / BSD-3-Clause | PDF page rendering (300 DPI) |
| pdfplumber / pdfminer.six | MIT | Digital PDF text layer & word bounding boxes |
| RapidOCR (`rapidocr` + `onnxruntime`) | Apache-2.0 / MIT | Local CPU OCR with word bounding boxes & confidence |
| OpenCV (`opencv-python-headless`) | Apache-2.0 | Scan image deskew, denoise, contrast & upscale |
| openpyxl / xlrd / defusedxml / charset-normalizer | MIT / BSD / PSF | Safe cached-value spreadsheet & CSV parsing |
| fastembed (`BAAI/bge-small-en-v1.5`) | Apache-2.0 / MIT | Free local CPU embeddings |
| Next.js / React / Tailwind CSS / TanStack | MIT | Web interface & data tables |
| invoice2data *(design patterns studied)* | MIT | Inspiration for canonical schema & deterministic date/currency normalisers |
| ICDAR 2019 SROIE *(eval subset — not committed as raw images)* | CC-BY-4.0 (verified via `https://huggingface.co/datasets/jsdnrs/ICDAR2019-SROIE`) | 105 real-world scanned receipts downloaded on demand strictly for offline OCR/extraction benchmarking (Huang et al., ICDAR 2019) |
