"""Hybrid Search indexing & querying: PostgreSQL tsvector FTS + fastembed pgvector HNSW + RRF."""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
from datetime import date
from decimal import Decimal
from functools import lru_cache
from typing import Any, Literal

import numpy as np
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from app.db.models import Document, Embedding, Extraction, FileRecord, LineItem, ValidationIssue
from app.pipeline.types import InvoiceExtractionResult

logger = logging.getLogger(__name__)

EMBEDDING_MODEL_NAME = "BAAI/bge-small-en-v1.5"
EMBEDDING_DIM = 384
SearchMode = Literal["keyword", "semantic", "hybrid"]

_WORD_RE = re.compile(r"[a-z0-9]{2,}", re.IGNORECASE)


def _deterministic_fallback_embedding(content: str, dim: int = EMBEDDING_DIM) -> list[float]:
    """Deterministic unit-norm 384-dim hashed bag-of-ngrams vector (used only if offline or test fast-mode)."""
    vec = np.zeros(dim, dtype=np.float32)
    tokens = _WORD_RE.findall((content or "").lower())
    if not tokens:
        return [0.0] * dim
    features: list[str] = list(tokens)
    for tok in tokens:
        if len(tok) >= 4:
            for i in range(len(tok) - 2):
                features.append(f"g:{tok[i : i + 3]}")
    for feat in features:
        h = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(h[:4], "little") % dim
        sign = 1.0 if (h[4] & 1) == 0 else -1.0
        vec[idx] += sign
    norm = float(np.linalg.norm(vec))
    if norm > 0:
        vec /= norm
    return [round(float(x), 6) for x in vec]


@lru_cache(maxsize=1)
def _get_fastembed_model() -> Any | None:
    if os.environ.get("PROOFDESK_FAST_EMBED_FALLBACK") == "1":
        return None
    try:
        from fastembed import TextEmbedding

        cache_dir = os.environ.get("FASTEMBED_CACHE_PATH") or None
        return TextEmbedding(model_name=EMBEDDING_MODEL_NAME, cache_dir=cache_dir)
    except Exception as exc:
        logger.warning("fastembed unavailable (%s); falling back to deterministic local vector", type(exc).__name__)
        return None


def embed_texts(texts: list[str]) -> tuple[list[list[float]], str]:
    """Generate unit-normalized 384-dim embeddings via fastembed BAAI/bge-small-en-v1.5."""
    cleaned = [(t or "").strip()[:4000] for t in texts]
    if not cleaned:
        return [], EMBEDDING_MODEL_NAME
    model = _get_fastembed_model()
    if model is not None:
        try:
            vectors = [v.tolist() for v in model.embed(cleaned)]
            return vectors, EMBEDDING_MODEL_NAME
        except Exception as exc:
            logger.warning("fastembed embed() failed (%s); using fallback", type(exc).__name__)
    return [_deterministic_fallback_embedding(t) for t in cleaned], "local-hashed-384"


def build_searchable_text(
    doc: Document,
    ext: Extraction | None,
    result: InvoiceExtractionResult | None = None,
    line_items: list[LineItem] | None = None,
) -> str:
    """Assemble a rich canonical searchable representation of the invoice + source text."""
    parts: list[str] = []
    if ext is not None:
        if ext.invoice_number:
            parts.append(f"Invoice Number: {ext.invoice_number}")
        if ext.invoice_date:
            parts.append(f"Invoice Date: {ext.invoice_date.isoformat()}")
        if ext.supplier_name:
            parts.append(f"Supplier: {ext.supplier_name}")
        if ext.customer_name:
            parts.append(f"Customer: {ext.customer_name}")
        if ext.currency or ext.total is not None:
            parts.append(f"Total: {ext.currency or ''} {ext.total if ext.total is not None else ''}".strip())
        if ext.subtotal is not None:
            parts.append(f"Subtotal: {ext.subtotal}")
        if ext.tax is not None:
            parts.append(f"Tax: {ext.tax}")
    if result is not None and result.line_items:
        for li in result.line_items:
            if li.description:
                parts.append(f"Item: {li.description} {li.amount or ''}".strip())
    elif line_items:
        for li in line_items:
            if li.description:
                parts.append(f"Item: {li.description} {li.amount or ''}".strip())
    if doc.raw_text:
        parts.append(doc.raw_text[:8000])
    return "\n".join(p for p in parts if p).strip()


def index_document_for_search(
    db: Session,
    doc: Document,
    ext: Extraction | None,
    result: InvoiceExtractionResult | None = None,
    *,
    compute_embedding: bool = True,
) -> None:
    """Update PostgreSQL tsvector full-text column + pgvector 384-dim embedding for one document."""
    searchable = build_searchable_text(doc, ext, result=result)
    if not searchable:
        return

    dialect = db.bind.dialect.name if db.bind is not None else "sqlite"
    if dialect == "postgresql":
        db.execute(
            text("UPDATE documents SET search_tsv = to_tsvector('english', :content) WHERE id = :doc_id"),
            {"content": searchable, "doc_id": doc.id},
        )
    else:
        doc.search_tsv = searchable.lower()

    if compute_embedding:
        vectors, model_name = embed_texts([searchable])
        if vectors:
            db.execute(delete(Embedding).where(Embedding.document_id == doc.id))
            db.add(
                Embedding(
                    document_id=doc.id,
                    chunk_index=0,
                    content_text=searchable[:4000],
                    embedding=vectors[0],
                    model_name=model_name,
                )
            )


def _highlight_snippet(content: str, query: str, max_len: int = 240) -> str:
    """Return a clean matching excerpt wrapping matched query terms in <mark> tags."""
    if not content:
        return ""
    terms = [t for t in _WORD_RE.findall(query.lower()) if len(t) >= 2]
    lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    best_line = lines[0] if lines else content[:max_len]
    best_hits = -1
    for ln in lines:
        low = ln.lower()
        hits = sum(1 for t in terms if t in low)
        if hits > best_hits:
            best_hits = hits
            best_line = ln
    excerpt = best_line[:max_len]
    for term in sorted(set(terms), key=len, reverse=True)[:8]:
        excerpt = re.sub(
            rf"(?i)\b({re.escape(term)}\w*)\b",
            r"<mark>\1</mark>",
            excerpt,
        )
    return excerpt


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    if denom <= 1e-12:
        return 0.0
    return float(np.dot(va, vb) / denom)


def _fmt_money(val: Decimal | None) -> str | None:
    if val is None:
        return None
    d = Decimal(str(val))
    q = d.quantize(Decimal("0.01"))
    return format(q, "f") if q == d else format(d.normalize(), "f")


def search_documents(
    db: Session,
    *,
    q: str = "",
    mode: SearchMode = "hybrid",
    status_filter: str | None = None,
    supplier: str | None = None,
    customer: str | None = None,
    currency: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    amount_min: Decimal | None = None,
    amount_max: Decimal | None = None,
    has_issues: bool | None = None,
    limit: int = 20,
    offset: int = 0,
    rrf_k: int = 60,
) -> dict[str, Any]:
    """Run keyword (tsvector), semantic (pgvector cosine), or hybrid (RRF) search with structured filters."""
    query = (q or "").strip()

    # 1. Apply structured relational filters first to get eligible candidate documents
    stmt = (
        select(Document, FileRecord, Extraction)
        .join(FileRecord, Document.file_id == FileRecord.id)
        .outerjoin(
            Extraction,
            (Extraction.document_id == Document.id) & (Extraction.is_current.is_(True)),
        )
    )
    if status_filter:
        stmt = stmt.where(Document.status == status_filter)
    if supplier:
        stmt = stmt.where(Extraction.supplier_name.ilike(f"%{supplier}%"))
    if customer:
        stmt = stmt.where(Extraction.customer_name.ilike(f"%{customer}%"))
    if currency:
        stmt = stmt.where(Extraction.currency == currency.upper())
    if date_from:
        stmt = stmt.where(Extraction.invoice_date >= date_from)
    if date_to:
        stmt = stmt.where(Extraction.invoice_date <= date_to)
    if amount_min is not None:
        stmt = stmt.where(Extraction.total >= amount_min)
    if amount_max is not None:
        stmt = stmt.where(Extraction.total <= amount_max)

    rows = db.execute(stmt.order_by(Document.created_at.desc())).all()

    candidates: dict[str, dict[str, Any]] = {}
    for doc, file_rec, ext in rows:
        open_issues = db.execute(
            select(func.count(ValidationIssue.id)).where(
                ValidationIssue.document_id == doc.id,
                ValidationIssue.resolved.is_(False),
            )
        ).scalar_one()
        if has_issues is True and open_issues == 0:
            continue
        if has_issues is False and open_issues > 0:
            continue
        candidates[doc.id] = {
            "doc": doc,
            "file": file_rec,
            "ext": ext,
            "open_issues": int(open_issues),
        }

    if not candidates:
        return {
            "query": query,
            "mode": mode,
            "total": 0,
            "limit": limit,
            "offset": offset,
            "items": [],
        }

    candidate_ids = list(candidates.keys())

    # If query is empty, return filtered results ordered by recency
    if not query:
        items = [_serialize_search_hit(candidates[cid], score=1.0, snippet="") for cid in candidate_ids]
        return {
            "query": query,
            "mode": mode,
            "total": len(items),
            "limit": limit,
            "offset": offset,
            "items": items[offset : offset + limit],
        }

    dialect = db.bind.dialect.name if db.bind is not None else "sqlite"

    # 2. Keyword ranking
    kw_scores: dict[str, float] = {}
    kw_snippets: dict[str, str] = {}
    if mode in ("keyword", "hybrid"):
        if dialect == "postgresql":
            sql_kw = text(
                """
                SELECT d.id::text AS doc_id,
                       ts_rank_cd(d.search_tsv, websearch_to_tsquery('english', :q)) AS kw_rank,
                       ts_headline(
                           'english',
                           COALESCE(d.raw_text, ''),
                           websearch_to_tsquery('english', :q),
                           'StartSel=<mark>, StopSel=</mark>, MaxFragments=2, MaxWords=25, MinWords=6'
                       ) AS headline
                FROM documents d
                WHERE d.id::text = ANY(:ids)
                  AND d.search_tsv @@ websearch_to_tsquery('english', :q)
                ORDER BY kw_rank DESC
                """
            )
            kw_rows = db.execute(sql_kw, {"q": query, "ids": candidate_ids}).all()
            for r in kw_rows:
                kw_scores[str(r.doc_id)] = float(r.kw_rank or 0.0)
                if r.headline:
                    kw_snippets[str(r.doc_id)] = str(r.headline)

        # Supplement / SQLite fallback: exact phrase + all-terms match across structured fields & raw_text
        q_terms = _WORD_RE.findall(query.lower())
        q_low = query.lower()
        for cid in candidate_ids:
            entry = candidates[cid]
            hay = build_searchable_text(entry["doc"], entry["ext"]).lower()
            if not hay:
                continue
            exact_phrase = 10.0 if q_low in hay else 0.0
            if dialect == "postgresql" and cid in kw_scores:
                if exact_phrase > 0:
                    kw_scores[cid] += exact_phrase
                continue
            all_present = bool(q_terms) and all(re.search(rf"\b{re.escape(t)}\b", hay) for t in q_terms)
            if exact_phrase > 0 or all_present:
                term_hits = sum(1.0 + math.log1p(len(re.findall(rf"\b{re.escape(t)}\b", hay))) for t in q_terms)
                score = exact_phrase + term_hits / max(1, len(q_terms))
                kw_scores[cid] = max(kw_scores.get(cid, 0.0), score)
                kw_snippets.setdefault(
                    cid, _highlight_snippet(build_searchable_text(entry["doc"], entry["ext"]), query)
                )

    # 3. Semantic ranking (pgvector cosine on PostgreSQL; NumPy cosine on SQLite)
    sem_scores: dict[str, float] = {}
    if mode in ("semantic", "hybrid"):
        q_vecs, _ = embed_texts([query])
        if q_vecs:
            q_vec = q_vecs[0]
            if dialect == "postgresql":
                # Native pgvector HNSW cosine distance (<=>) with parameterized vector literal
                qvec_lit = "[" + ",".join(f"{float(v):.6f}" for v in q_vec) + "]"
                sql_sem = text(
                    """
                    SELECT e.document_id::text AS doc_id,
                           1.0 - (e.embedding <=> CAST(:qvec AS vector)) AS sim
                    FROM embeddings e
                    WHERE e.document_id::text = ANY(:ids)
                    ORDER BY e.embedding <=> CAST(:qvec AS vector) ASC
                    LIMIT 200
                    """
                )
                emb_rows = db.execute(sql_sem, {"qvec": qvec_lit, "ids": candidate_ids}).all()
                for row in emb_rows:
                    sim_f = float(row.sim or 0.0)
                    sem_scores[str(row.doc_id)] = max(sem_scores.get(str(row.doc_id), -1.0), sim_f)
            else:
                emb_rows = db.execute(select(Embedding).where(Embedding.document_id.in_(candidate_ids))).scalars().all()
                for emb in emb_rows:
                    if isinstance(emb.embedding, list) and emb.embedding:
                        sim_f = _cosine_similarity(q_vec, emb.embedding)
                        sem_scores[emb.document_id] = max(sem_scores.get(emb.document_id, -1.0), sim_f)

    # 4. Combine & rank according to requested mode
    kw_ranked = [cid for cid, _ in sorted(kw_scores.items(), key=lambda kv: kv[1], reverse=True)]
    sem_ranked = [cid for cid, sc in sorted(sem_scores.items(), key=lambda kv: kv[1], reverse=True) if sc > 0.05]

    kw_rank_pos = {cid: idx + 1 for idx, cid in enumerate(kw_ranked)}
    sem_rank_pos = {cid: idx + 1 for idx, cid in enumerate(sem_ranked)}

    final_ranked: list[tuple[str, float, int | None, int | None]] = []
    if mode == "keyword":
        for cid in kw_ranked:
            final_ranked.append((cid, kw_scores[cid], kw_rank_pos[cid], None))
    elif mode == "semantic":
        for cid in sem_ranked:
            final_ranked.append((cid, sem_scores[cid], None, sem_rank_pos[cid]))
    else:
        # Hybrid Reciprocal Rank Fusion (RRF): 1 / (k + rank_kw) + 1 / (k + rank_sem)
        union_ids = set(kw_ranked) | set(sem_ranked)
        for cid in union_ids:
            r_kw = kw_rank_pos.get(cid)
            r_sem = sem_rank_pos.get(cid)
            rrf = (1.0 / (rrf_k + r_kw) if r_kw is not None else 0.0) + (
                1.0 / (rrf_k + r_sem) if r_sem is not None else 0.0
            )
            final_ranked.append((cid, rrf, r_kw, r_sem))
        final_ranked.sort(key=lambda item: item[1], reverse=True)

    results: list[dict[str, Any]] = []
    for cid, score, r_kw, r_sem in final_ranked:
        entry = candidates[cid]
        snippet = kw_snippets.get(cid) or _highlight_snippet(build_searchable_text(entry["doc"], entry["ext"]), query)
        results.append(
            _serialize_search_hit(
                entry,
                score=score,
                snippet=snippet,
                keyword_rank=r_kw,
                semantic_rank=r_sem,
                semantic_score=round(sem_scores[cid], 4) if cid in sem_scores else None,
            )
        )

    return {
        "query": query,
        "mode": mode,
        "total": len(results),
        "limit": limit,
        "offset": offset,
        "items": results[offset : offset + limit],
    }


def _serialize_search_hit(
    entry: dict[str, Any],
    *,
    score: float,
    snippet: str,
    keyword_rank: int | None = None,
    semantic_rank: int | None = None,
    semantic_score: float | None = None,
) -> dict[str, Any]:
    doc: Document = entry["doc"]
    file_rec: FileRecord = entry["file"]
    ext: Extraction | None = entry["ext"]
    return {
        "document_id": doc.id,
        "filename": file_rec.original_filename,
        "detected_mime": file_rec.detected_mime,
        "page_start": doc.page_start,
        "page_end": doc.page_end,
        "status": doc.status,
        "extraction_mode": doc.extraction_mode,
        "open_issues_count": entry["open_issues"],
        "invoice_number": ext.invoice_number if ext else None,
        "invoice_date": ext.invoice_date.isoformat() if (ext and ext.invoice_date) else None,
        "supplier_name": ext.supplier_name if ext else None,
        "customer_name": ext.customer_name if ext else None,
        "total": _fmt_money(ext.total) if ext else None,
        "currency": ext.currency if ext else None,
        "overall_confidence": ext.overall_confidence if ext else None,
        "score": round(score, 6),
        "keyword_rank": keyword_rank,
        "semantic_rank": semantic_rank,
        "semantic_score": semantic_score,
        "snippet": snippet,
    }
