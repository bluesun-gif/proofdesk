"""Cross-document reconciliation engine (PDF<->PDF, PDF<->Excel, PDF<->CSV) with diffs & export."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import openpyxl
from openpyxl.styles import Font, PatternFill
from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Document, Extraction, FileRecord, Reconciliation, ReconciliationItem
from app.pipeline.normalizers import normalize_text

COMPARED_FIELDS = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "subtotal",
    "tax",
    "total",
    "currency",
)
NUMERIC_FIELDS = {"subtotal", "tax", "total"}


@dataclass
class _DocSnapshot:
    document_id: str
    filename: str
    detected_mime: str
    status: str
    invoice_number: str | None
    invoice_date: date | None
    supplier_name: str | None
    customer_name: str | None
    subtotal: Decimal | None
    tax: Decimal | None
    total: Decimal | None
    currency: str | None

    def field_value(self, name: str) -> Any:
        return getattr(self, name)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "document_id": self.document_id,
            "filename": self.filename,
            "detected_mime": self.detected_mime,
            "status": self.status,
            "invoice_number": self.invoice_number,
            "invoice_date": self.invoice_date.isoformat() if self.invoice_date else None,
            "supplier_name": self.supplier_name,
            "customer_name": self.customer_name,
            "subtotal": _fmt_dec(self.subtotal),
            "tax": _fmt_dec(self.tax),
            "total": _fmt_dec(self.total),
            "currency": self.currency,
        }


def _fmt_dec(val: Decimal | None) -> str | None:
    if val is None:
        return None
    d = Decimal(str(val))
    q = d.quantize(Decimal("0.01"))
    return format(q, "f") if q == d else format(d.normalize(), "f")


def _load_snapshots(db: Session, doc_ids: list[str]) -> list[_DocSnapshot]:
    if not doc_ids:
        return []
    rows = db.execute(
        select(Document, FileRecord, Extraction)
        .join(FileRecord, Document.file_id == FileRecord.id)
        .outerjoin(
            Extraction,
            (Extraction.document_id == Document.id) & (Extraction.is_current.is_(True)),
        )
        .where(Document.id.in_(doc_ids))
    ).all()

    by_id: dict[str, _DocSnapshot] = {}
    for doc, file_rec, ext in rows:
        by_id[doc.id] = _DocSnapshot(
            document_id=doc.id,
            filename=file_rec.original_filename,
            detected_mime=file_rec.detected_mime,
            status=doc.status,
            invoice_number=ext.invoice_number if ext else None,
            invoice_date=ext.invoice_date if ext else None,
            supplier_name=ext.supplier_name if ext else None,
            customer_name=ext.customer_name if ext else None,
            subtotal=Decimal(str(ext.subtotal)) if (ext and ext.subtotal is not None) else None,
            tax=Decimal(str(ext.tax)) if (ext and ext.tax is not None) else None,
            total=Decimal(str(ext.total)) if (ext and ext.total is not None) else None,
            currency=ext.currency if ext else None,
        )
    # Preserve input order and drop unknown IDs cleanly
    return [by_id[did] for did in doc_ids if did in by_id]


def _compute_field_diffs(
    a: _DocSnapshot,
    b: _DocSnapshot,
    *,
    amount_tolerance: Decimal = Decimal("0.01"),
) -> dict[str, dict[str, Any]]:
    diffs: dict[str, dict[str, Any]] = {}
    for field in COMPARED_FIELDS:
        va = a.field_value(field)
        vb = b.field_value(field)
        if va is None and vb is None:
            continue

        if field in NUMERIC_FIELDS:
            if va is not None and vb is not None:
                delta = vb - va
                if abs(delta) > amount_tolerance:
                    diffs[field] = {
                        "a": _fmt_dec(va),
                        "b": _fmt_dec(vb),
                        "delta": _fmt_dec(delta),
                    }
            else:
                diffs[field] = {
                    "a": _fmt_dec(va),
                    "b": _fmt_dec(vb),
                    "delta": None,
                }
        elif field == "invoice_date":
            if va != vb:
                delta_days = (vb - va).days if (isinstance(va, date) and isinstance(vb, date)) else None
                diffs[field] = {
                    "a": va.isoformat() if isinstance(va, date) else None,
                    "b": vb.isoformat() if isinstance(vb, date) else None,
                    "delta_days": delta_days,
                }
        elif field in {"supplier_name", "customer_name"}:
            na = normalize_text(va)
            nb = normalize_text(vb)
            if na != nb:
                sim = fuzz.token_sort_ratio(na, nb) if (na and nb) else 0.0
                # Allow tiny punctuation/casing variance (e.g. "Ltd." vs "Ltd") without false alarm
                if sim < 94.0:
                    diffs[field] = {
                        "a": va,
                        "b": vb,
                        "similarity": round(sim, 1),
                    }
        elif field == "currency":
            ca = (va or "").upper() or None
            cb = (vb or "").upper() or None
            if ca != cb:
                diffs[field] = {"a": ca, "b": cb}
        else:
            na = normalize_text(va)
            nb = normalize_text(vb)
            if na != nb:
                diffs[field] = {"a": va, "b": vb}

    return diffs


def _fuzzy_pair_score(
    a: _DocSnapshot,
    b: _DocSnapshot,
    *,
    amount_tolerance: Decimal,
    date_tolerance_days: int,
) -> float:
    """Compute a 0..1 similarity score for pairing unmatched invoices across sources."""
    score = 0.0
    sup_a = normalize_text(a.supplier_name)
    sup_b = normalize_text(b.supplier_name)
    sup_sim = (fuzz.token_sort_ratio(sup_a, sup_b) / 100.0) if (sup_a and sup_b) else 0.0
    if sup_sim < 0.72:
        return 0.0
    score += 0.45 * sup_sim

    # Invoice number partial similarity (catches OCR 0/O or prefix typos)
    inv_a = normalize_text(a.invoice_number)
    inv_b = normalize_text(b.invoice_number)
    inv_sim = (fuzz.ratio(inv_a, inv_b) / 100.0) if (inv_a and inv_b) else 0.0
    if inv_sim >= 0.80:
        score += 0.20 * inv_sim

    # Amount proximity
    if a.total is not None and b.total is not None:
        diff = abs(a.total - b.total)
        rel = float(diff / max(Decimal("1.00"), abs(a.total)))
        if diff <= amount_tolerance:
            score += 0.25
        elif rel <= 0.05:
            score += 0.18
        elif rel <= 0.15:
            score += 0.10

    # Date proximity
    if isinstance(a.invoice_date, date) and isinstance(b.invoice_date, date):
        day_diff = abs((a.invoice_date - b.invoice_date).days)
        if day_diff == 0:
            score += 0.15
        elif day_diff <= date_tolerance_days:
            score += 0.10

    return min(1.0, round(score, 4))


def run_reconciliation(
    db: Session,
    *,
    name: str,
    source_a_label: str,
    source_b_label: str,
    source_a_doc_ids: list[str],
    source_b_doc_ids: list[str],
    amount_tolerance: Decimal = Decimal("0.01"),
    date_tolerance_days: int = 3,
) -> Reconciliation:
    """Execute 2-stage exact + fuzzy reconciliation between Source A and Source B document sets."""
    snaps_a = _load_snapshots(db, source_a_doc_ids)
    snaps_b = _load_snapshots(db, source_b_doc_ids)

    rec = Reconciliation(
        name=name.strip() or f"{source_a_label} vs {source_b_label}",
        source_a_label=source_a_label.strip() or "Source A",
        source_b_label=source_b_label.strip() or "Source B",
        source_a_doc_ids=[s.document_id for s in snaps_a],
        source_b_doc_ids=[s.document_id for s in snaps_b],
        status="running",
    )
    db.add(rec)
    db.flush()

    matched_a: set[str] = set()
    matched_b: set[str] = set()
    items_to_add: list[ReconciliationItem] = []

    # Index B by normalized invoice_number for Stage 1 exact match
    b_by_inv: dict[str, list[_DocSnapshot]] = {}
    for sb in snaps_b:
        key = normalize_text(sb.invoice_number)
        if key:
            b_by_inv.setdefault(key, []).append(sb)

    # Stage 1: Exact invoice_number match
    for sa in snaps_a:
        key = normalize_text(sa.invoice_number)
        if not key or key not in b_by_inv:
            continue
        avail = [sb for sb in b_by_inv[key] if sb.document_id not in matched_b]
        if not avail:
            continue
        # If multiple share the invoice number, choose closest supplier + total
        best_b = max(
            avail,
            key=lambda sb: (
                fuzz.token_sort_ratio(normalize_text(sa.supplier_name), normalize_text(sb.supplier_name)),
                -float(abs((sa.total or Decimal("0")) - (sb.total or Decimal("0")))),
            ),
        )
        matched_a.add(sa.document_id)
        matched_b.add(best_b.document_id)
        diffs = _compute_field_diffs(sa, best_b, amount_tolerance=amount_tolerance)
        items_to_add.append(
            ReconciliationItem(
                reconciliation_id=rec.id,
                match_status="matched" if not diffs else "mismatched",
                match_method="exact_invoice_no",
                match_score=1.0,
                doc_a_id=sa.document_id,
                doc_b_id=best_b.document_id,
                field_diffs=diffs,
            )
        )

    # Stage 2: Fuzzy match on remaining unmatched invoices (supplier + amount + date)
    rem_a = [s for s in snaps_a if s.document_id not in matched_a]
    rem_b = [s for s in snaps_b if s.document_id not in matched_b]

    scored_pairs: list[tuple[float, _DocSnapshot, _DocSnapshot]] = []
    for sa in rem_a:
        for sb in rem_b:
            sc = _fuzzy_pair_score(
                sa,
                sb,
                amount_tolerance=amount_tolerance,
                date_tolerance_days=date_tolerance_days,
            )
            if sc >= 0.70:
                scored_pairs.append((sc, sa, sb))

    scored_pairs.sort(key=lambda t: t[0], reverse=True)
    for sc, sa, sb in scored_pairs:
        if sa.document_id in matched_a or sb.document_id in matched_b:
            continue
        matched_a.add(sa.document_id)
        matched_b.add(sb.document_id)
        diffs = _compute_field_diffs(sa, sb, amount_tolerance=amount_tolerance)
        items_to_add.append(
            ReconciliationItem(
                reconciliation_id=rec.id,
                match_status="matched" if not diffs else "mismatched",
                match_method="fuzzy",
                match_score=sc,
                doc_a_id=sa.document_id,
                doc_b_id=sb.document_id,
                field_diffs=diffs,
            )
        )

    # Stage 3: Remaining unmatched -> missing_in_b (only in A) and missing_in_a (only in B)
    for sa in snaps_a:
        if sa.document_id not in matched_a:
            items_to_add.append(
                ReconciliationItem(
                    reconciliation_id=rec.id,
                    match_status="missing_in_b",
                    match_method="unmatched",
                    match_score=0.0,
                    doc_a_id=sa.document_id,
                    doc_b_id=None,
                    field_diffs={},
                )
            )
    for sb in snaps_b:
        if sb.document_id not in matched_b:
            items_to_add.append(
                ReconciliationItem(
                    reconciliation_id=rec.id,
                    match_status="missing_in_a",
                    match_method="unmatched",
                    match_score=0.0,
                    doc_a_id=None,
                    doc_b_id=sb.document_id,
                    field_diffs={},
                )
            )

    for item in items_to_add:
        db.add(item)

    counts = {
        "matched": sum(1 for i in items_to_add if i.match_status == "matched"),
        "mismatched": sum(1 for i in items_to_add if i.match_status == "mismatched"),
        "missing_in_a": sum(1 for i in items_to_add if i.match_status == "missing_in_a"),
        "missing_in_b": sum(1 for i in items_to_add if i.match_status == "missing_in_b"),
    }
    total_abs_delta = Decimal("0.00")
    for item in items_to_add:
        td = (item.field_diffs or {}).get("total", {}).get("delta")
        if td is not None:
            total_abs_delta += abs(Decimal(str(td)))

    rec.summary_json = {
        **counts,
        "total_items": len(items_to_add),
        "source_a_count": len(snaps_a),
        "source_b_count": len(snaps_b),
        "total_absolute_delta": _fmt_dec(total_abs_delta),
    }
    rec.status = "completed"
    rec.finished_at = datetime.now(UTC)
    db.commit()
    db.refresh(rec)
    return rec


def format_reconciliation_detail(db: Session, rec: Reconciliation) -> dict[str, Any]:
    """Serialize a Reconciliation run with side-by-side Source A and Source B snapshots & diffs."""
    items = (
        db.execute(
            select(ReconciliationItem)
            .where(ReconciliationItem.reconciliation_id == rec.id)
            .order_by(ReconciliationItem.match_status.asc())
        )
        .scalars()
        .all()
    )
    all_ids = list({i.doc_a_id for i in items if i.doc_a_id} | {i.doc_b_id for i in items if i.doc_b_id})
    snaps = {s.document_id: s.to_summary_dict() for s in _load_snapshots(db, all_ids)}

    return {
        "id": rec.id,
        "name": rec.name,
        "source_a_label": rec.source_a_label,
        "source_b_label": rec.source_b_label,
        "source_a_doc_ids": rec.source_a_doc_ids,
        "source_b_doc_ids": rec.source_b_doc_ids,
        "status": rec.status,
        "summary": rec.summary_json,
        "created_at": rec.created_at.isoformat(),
        "finished_at": rec.finished_at.isoformat() if rec.finished_at else None,
        "items": [
            {
                "id": it.id,
                "match_status": it.match_status,
                "match_method": it.match_method,
                "match_score": it.match_score,
                "doc_a": snaps.get(it.doc_a_id) if it.doc_a_id else None,
                "doc_b": snaps.get(it.doc_b_id) if it.doc_b_id else None,
                "field_diffs": it.field_diffs or {},
            }
            for it in items
        ],
    }


def _diff_summary_text(field_diffs: dict[str, Any]) -> str:
    if not field_diffs:
        return ""
    parts: list[str] = []
    for k, d in field_diffs.items():
        if "delta" in d and d["delta"] is not None:
            parts.append(f"{k}: {d.get('a')} vs {d.get('b')} (delta {d['delta']})")
        elif "delta_days" in d and d["delta_days"] is not None:
            parts.append(f"{k}: {d.get('a')} vs {d.get('b')} ({d['delta_days']:+d}d)")
        else:
            parts.append(f"{k}: {d.get('a')} vs {d.get('b')}")
    return " | ".join(parts)


def export_reconciliation_csv(detail: dict[str, Any]) -> bytes:
    """Export reconciliation comparison table as UTF-8 CSV (with BOM for Excel compatibility)."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Match Status",
            "Match Method",
            "Match Score",
            f"{detail['source_a_label']} File",
            f"{detail['source_a_label']} Invoice #",
            f"{detail['source_a_label']} Supplier",
            f"{detail['source_a_label']} Date",
            f"{detail['source_a_label']} Total",
            f"{detail['source_a_label']} Currency",
            f"{detail['source_b_label']} File",
            f"{detail['source_b_label']} Invoice #",
            f"{detail['source_b_label']} Supplier",
            f"{detail['source_b_label']} Date",
            f"{detail['source_b_label']} Total",
            f"{detail['source_b_label']} Currency",
            "Total Delta (B - A)",
            "Field Differences",
        ]
    )
    for item in detail["items"]:
        da = item["doc_a"] or {}
        db_doc = item["doc_b"] or {}
        diffs = item["field_diffs"] or {}
        total_delta = diffs.get("total", {}).get("delta", "")
        writer.writerow(
            [
                item["match_status"],
                item["match_method"],
                item["match_score"],
                da.get("filename", ""),
                da.get("invoice_number", ""),
                da.get("supplier_name", ""),
                da.get("invoice_date", ""),
                da.get("total", ""),
                da.get("currency", ""),
                db_doc.get("filename", ""),
                db_doc.get("invoice_number", ""),
                db_doc.get("supplier_name", ""),
                db_doc.get("invoice_date", ""),
                db_doc.get("total", ""),
                db_doc.get("currency", ""),
                total_delta,
                _diff_summary_text(diffs),
            ]
        )
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def export_reconciliation_xlsx(detail: dict[str, Any]) -> bytes:
    """Export reconciliation report as a formatted multi-sheet Excel workbook (.xlsx)."""
    wb = openpyxl.Workbook()
    header_fill = PatternFill(start_color="2B50EC", end_color="2B50EC", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF")

    # Sheet 1: Summary
    ws_sum = wb.active
    assert ws_sum is not None
    ws_sum.title = "Summary"
    summary = detail.get("summary") or {}
    ws_sum.append(["ProofDesk Reconciliation Report", detail["name"]])
    ws_sum.append(["Source A", detail["source_a_label"]])
    ws_sum.append(["Source B", detail["source_b_label"]])
    ws_sum.append(["Created At", detail["created_at"]])
    ws_sum.append([])
    ws_sum.append(["Category", "Count"])
    for cell in ws_sum[6]:
        cell.fill = header_fill
        cell.font = header_font
    ws_sum.append(["Matched", summary.get("matched", 0)])
    ws_sum.append(["Mismatched", summary.get("mismatched", 0)])
    ws_sum.append(["Missing in A", summary.get("missing_in_a", 0)])
    ws_sum.append(["Missing in B", summary.get("missing_in_b", 0)])
    ws_sum.append(["Total Absolute Amount Delta", summary.get("total_absolute_delta", "0.00")])

    cols = [
        "Match Status",
        "Match Method",
        "Score",
        f"{detail['source_a_label']} Invoice #",
        f"{detail['source_a_label']} Supplier",
        f"{detail['source_a_label']} Date",
        f"{detail['source_a_label']} Total",
        f"{detail['source_b_label']} Invoice #",
        f"{detail['source_b_label']} Supplier",
        f"{detail['source_b_label']} Date",
        f"{detail['source_b_label']} Total",
        "Total Delta",
        "Field Differences",
    ]

    def _populate(ws: Any, subset: list[dict[str, Any]]) -> None:
        ws.append(cols)
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font
        for item in subset:
            da = item["doc_a"] or {}
            db_doc = item["doc_b"] or {}
            diffs = item["field_diffs"] or {}
            ws.append(
                [
                    item["match_status"],
                    item["match_method"],
                    item["match_score"],
                    da.get("invoice_number", ""),
                    da.get("supplier_name", ""),
                    da.get("invoice_date", ""),
                    da.get("total", ""),
                    db_doc.get("invoice_number", ""),
                    db_doc.get("supplier_name", ""),
                    db_doc.get("invoice_date", ""),
                    db_doc.get("total", ""),
                    diffs.get("total", {}).get("delta", ""),
                    _diff_summary_text(diffs),
                ]
            )

    ws_disc = wb.create_sheet("Discrepancies")
    _populate(ws_disc, [i for i in detail["items"] if i["match_status"] != "matched"])

    ws_all = wb.create_sheet("All Items")
    _populate(ws_all, detail["items"])

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
