"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  apiFetch,
  confidenceBadgeClass,
  pageImageUrl,
  shortMime,
  statusBadgeClass,
  type DocumentDetail,
  type DocumentSummary,
  type ExtractionHistoryResponse,
} from "@/lib/api";

const SCALAR_META: Array<{ key: string; label: string; color: string; mono?: boolean }> = [
  { key: "invoice_number", label: "Invoice Number", color: "#2b50ec", mono: true },
  { key: "invoice_date", label: "Invoice Date (ISO)", color: "#0d9488", mono: true },
  { key: "supplier_name", label: "Supplier Name", color: "#6366f1" },
  { key: "customer_name", label: "Customer Name", color: "#8b5cf6" },
  { key: "subtotal", label: "Subtotal", color: "#d97706", mono: true },
  { key: "tax", label: "Tax / VAT / GST", color: "#ea580c", mono: true },
  { key: "total", label: "Total Amount", color: "#059669", mono: true },
  { key: "currency", label: "Currency (ISO 4217)", color: "#0891b2", mono: true },
];

interface EditableLineItem {
  description: string;
  quantity: string;
  unit_price: string;
  amount: string;
  currency: string;
}

export default function ReviewWorkspacePage() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const docId = params.id;

  const [doc, setDoc] = useState<DocumentDetail | null>(null);
  const [history, setHistory] = useState<ExtractionHistoryResponse | null>(null);
  const [queueIds, setQueueIds] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  // Viewer state
  const [activePage, setActivePage] = useState<number>(1);
  const [zoom, setZoom] = useState<number>(100);
  const [rotation, setRotation] = useState<number>(0);
  const [showBoxes, setShowBoxes] = useState<boolean>(true);
  const [activeField, setActiveField] = useState<string | null>(null);

  // Form edit state
  const [draftValues, setDraftValues] = useState<Record<string, string>>({});
  const [draftLines, setDraftLines] = useState<EditableLineItem[]>([]);
  const [reason, setReason] = useState<string>("");
  const [dirty, setDirty] = useState<boolean>(false);
  const [saving, setSaving] = useState<boolean>(false);
  const [approving, setApproving] = useState<boolean>(false);

  // Panels
  const [showHistory, setShowHistory] = useState<boolean>(false);
  const [showJson, setShowJson] = useState<boolean>(false);
  const jsonPanelRef = useRef<HTMLDivElement | null>(null);
  // The JSON inspector renders at the bottom of a long page: bring it into view when opened.
  useEffect(() => {
    if (showJson) jsonPanelRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [showJson]);
  const [showShortcuts, setShowShortcuts] = useState<boolean>(false);

  const inputRefs = useRef<Record<string, HTMLInputElement | null>>({});

  const loadWorkspace = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [detail, listResp] = await Promise.all([
        apiFetch<DocumentDetail>(`/api/v1/documents/${encodeURIComponent(docId)}`),
        apiFetch<{ items: DocumentSummary[] }>("/api/v1/documents?limit=100"),
      ]);
      setDoc(detail);
      setQueueIds(listResp.items.map((d) => d.id));
      if (detail.pages.length > 0) {
        setActivePage(detail.pages[0].page_number);
      }

      if (detail.extraction) {
        const vals = detail.extraction.values;
        setDraftValues({
          invoice_number: vals.invoice_number ?? "",
          invoice_date: vals.invoice_date ?? "",
          supplier_name: vals.supplier_name ?? "",
          customer_name: vals.customer_name ?? "",
          subtotal: vals.subtotal ?? "",
          tax: vals.tax ?? "",
          total: vals.total ?? "",
          currency: vals.currency ?? "",
        });
        setDraftLines(
          detail.extraction.line_items.map((li) => ({
            description: li.description ?? "",
            quantity: li.quantity ?? "",
            unit_price: li.unit_price ?? "",
            amount: li.amount ?? "",
            currency: li.currency ?? vals.currency ?? "",
          }))
        );
        setDirty(false);
        setReason("");

        try {
          const extHist = await apiFetch<ExtractionHistoryResponse>(
            `/api/v1/documents/${encodeURIComponent(docId)}/extraction`
          );
          setHistory(extHist);
        } catch {
          setHistory(null);
        }
      } else {
        setHistory(null);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load document");
    } finally {
      setLoading(false);
    }
  }, [docId]);

  useEffect(() => {
    void loadWorkspace();
  }, [loadWorkspace]);

  const currentIdx = queueIds.indexOf(docId);
  const prevDocId = currentIdx > 0 ? queueIds[currentIdx - 1] : null;
  const nextDocId = currentIdx >= 0 && currentIdx < queueIds.length - 1 ? queueIds[currentIdx + 1] : null;

  const handleApprove = useCallback(
    async (goNext: boolean) => {
      if (!doc || doc.status === "failed") return;
      setApproving(true);
      setToast(null);
      try {
        await apiFetch(`/api/v1/documents/${encodeURIComponent(doc.id)}/approve`, {
          method: "POST",
        });
        setToast("Document approved.");
        if (goNext && nextDocId) {
          router.push(`/documents/${nextDocId}`);
        } else {
          await loadWorkspace();
        }
      } catch (err) {
        setToast(err instanceof Error ? err.message : "Approval failed");
      } finally {
        setApproving(false);
      }
    },
    [doc, nextDocId, router, loadWorkspace]
  );

  // Global keyboard shortcuts: J/K queue navigation, Shift+Enter Approve & Next, ? Shortcuts
  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      const target = e.target as HTMLElement | null;
      const inEditable =
        target &&
        (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT");

      if (e.shiftKey && e.key === "Enter") {
        e.preventDefault();
        void handleApprove(true);
        return;
      }
      if (inEditable) return;

      if (e.key.toLowerCase() === "j" && nextDocId) {
        e.preventDefault();
        router.push(`/documents/${nextDocId}`);
      } else if (e.key.toLowerCase() === "k" && prevDocId) {
        e.preventDefault();
        router.push(`/documents/${prevDocId}`);
      } else if (e.key === "?") {
        e.preventDefault();
        setShowShortcuts((v) => !v);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [handleApprove, nextDocId, prevDocId, router]);

  function focusField(fieldKey: string) {
    setActiveField(fieldKey);
    const meta = doc?.extraction?.fields?.[fieldKey];
    if (meta?.source?.page && meta.source.page !== activePage) {
      setActivePage(meta.source.page);
    }
    const el = inputRefs.current[fieldKey];
    if (el) {
      el.focus();
      el.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  function jumpToNextUnverified(currentKey: string) {
    const keys = SCALAR_META.map((m) => m.key);
    const startIdx = keys.indexOf(currentKey);
    const fields = doc?.extraction?.fields || {};
    const ordered = [...keys.slice(startIdx + 1), ...keys.slice(0, startIdx + 1)];
    const flagged = ordered.find((k) => {
      const f = fields[k];
      return !f || f.value === null || f.confidence < 0.85 || Boolean(f.ungrounded_reason);
    });
    const nextKey = flagged || keys[(startIdx + 1) % keys.length];
    focusField(nextKey);
  }

  async function handleSaveCorrection() {
    if (!doc) return;
    const origVals = doc.extraction?.values;
    const origLines = doc.extraction?.line_items || [];
    const payload: Record<string, unknown> = {};

    const scalarKeys = [
      "invoice_number",
      "invoice_date",
      "supplier_name",
      "customer_name",
      "subtotal",
      "tax",
      "total",
      "currency",
    ] as const;

    let changedCount = 0;
    for (const k of scalarKeys) {
      const origStr = (origVals?.[k] ?? "").trim();
      const nextStr = (draftValues[k] ?? "").trim();
      if (origStr !== nextStr) {
        payload[k] = nextStr === "" ? null : nextStr;
        changedCount += 1;
      }
    }

    const linesChanged =
      draftLines.length !== origLines.length ||
      draftLines.some((li, idx) => {
        const ex = origLines[idx];
        if (!ex) return true;
        return (
          (li.description || "").trim() !== (ex.description || "").trim() ||
          (li.quantity || "").trim() !== (ex.quantity || "").trim() ||
          (li.unit_price || "").trim() !== (ex.unit_price || "").trim() ||
          (li.amount || "").trim() !== (ex.amount || "").trim() ||
          (li.currency || "").trim() !== (ex.currency || "").trim()
        );
      });

    if (linesChanged) {
      payload.line_items = draftLines.map((li) => ({
        description: li.description || null,
        quantity: li.quantity || null,
        unit_price: li.unit_price || null,
        amount: li.amount || null,
        currency: li.currency || draftValues.currency || null,
      }));
      changedCount += 1;
    }

    if (changedCount === 0) {
      setToast("No fields were modified — nothing to save.");
      return;
    }

    payload.reason = reason.trim() || "Manual review correction";

    setSaving(true);
    setToast(null);
    try {
      const res = await apiFetch<{ extraction: { version: number }; status: string }>(
        `/api/v1/documents/${encodeURIComponent(doc.id)}/extraction`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }
      );
      setToast(`Saved extraction v${res.extraction.version} — status: ${res.status}`);
      await loadWorkspace();
    } catch (err) {
      setToast(err instanceof Error ? err.message : "Failed to save correction");
    } finally {
      setSaving(false);
    }
  }

  const linesSum = useMemo(() => {
    return draftLines.reduce((acc, li) => {
      const n = Number.parseFloat(li.amount);
      return Number.isFinite(n) ? acc + n : acc;
    }, 0);
  }, [draftLines]);

  const activeBoxes = useMemo(() => {
    if (!doc?.extraction || !showBoxes) return [];
    const boxes: Array<{ key: string; label: string; color: string; bbox: [number, number, number, number] }> = [];
    for (const meta of SCALAR_META) {
      const f = doc.extraction.fields?.[meta.key];
      if (f?.source?.bbox && (f.source.page ?? 1) === activePage) {
        boxes.push({ key: meta.key, label: meta.label, color: meta.color, bbox: f.source.bbox });
      }
    }
    doc.extraction.line_items.forEach((li, idx) => {
      if (li.source?.bbox && (li.source.page ?? 1) === activePage) {
        boxes.push({
          key: `line_${idx}`,
          label: `Line #${idx + 1}`,
          color: "#3b82f6",
          bbox: li.source.bbox,
        });
      }
    });
    return boxes;
  }, [doc, activePage, showBoxes]);

  if (loading) {
    return <div className="p-8 text-sm text-muted">Loading Review Workspace…</div>;
  }

  if (error || !doc) {
    return (
      <div className="rounded-xl border border-red-500/30 bg-red-500/10 p-6 space-y-3">
        <p className="text-sm font-medium text-red-800 dark:text-red-300">{error || "Document not found"}</p>
        <Link href="/documents" className="inline-block text-xs font-medium text-cobalt hover:underline">
          ← Back to Documents Queue
        </Link>
      </div>
    );
  }

  const ext = doc.extraction;
  const issues = ext?.validation_issues || [];
  const notAnInvoiceIssue = issues.find((i) => i.rule_code === "NOT_AN_INVOICE" && !i.resolved);
  const isNotAnInvoice = Boolean(doc.not_an_invoice || ext?.not_an_invoice || notAnInvoiceIssue);
  const hasPageViewer = doc.pages.length > 0 && doc.pages.some((p) => p.has_image);
  const currentPageIdx = Math.max(0, doc.pages.findIndex((p) => p.page_number === activePage));

  return (
    <div className="space-y-4">
      {/* Top Workspace Header */}
      <div className="flex flex-col gap-3 rounded-xl border border-border bg-surface p-3.5 sm:p-4 shadow-sm lg:flex-row lg:items-center lg:justify-between">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <Link href="/documents" className="text-xs font-medium text-muted hover:text-ink">
              ← Queue
            </Link>
            <span className="text-border">/</span>
            <span className="rounded border border-border bg-well px-1.5 py-0.5 font-mono text-[10px] text-muted">
              {shortMime(doc.detected_mime)}
            </span>
            <h1 className="font-mono text-sm font-semibold text-ink truncate max-w-[260px] sm:max-w-md">
              {ext?.values.invoice_number || doc.filename || doc.id}
            </h1>
            <span className={`rounded-full border px-2 py-0.5 font-mono text-[10px] font-medium ${statusBadgeClass(doc.status)}`}>
              {doc.status}
            </span>
            {isNotAnInvoice && (
              <span className="rounded-full border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 font-mono text-[10px] font-semibold text-rose-800 dark:text-rose-300">
                Not an invoice
              </span>
            )}
            {ext && (
              <span className="rounded-full border border-border bg-well px-2 py-0.5 font-mono text-[10px] text-muted">
                v{ext.version} · {doc.extraction_mode}
              </span>
            )}
          </div>
          <p className="mt-1 text-xs text-muted truncate">
            {doc.filename} · Pages {doc.page_start}–{doc.page_end}
            {ext?.overall_confidence != null ? ` · Confidence ${(ext.overall_confidence * 100).toFixed(1)}%` : ""}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <button
            type="button"
            disabled={!prevDocId}
            onClick={() => prevDocId && router.push(`/documents/${prevDocId}`)}
            title="Previous document (K)"
            className="rounded-lg border border-border bg-canvas px-2.5 py-1.5 text-xs font-medium text-ink disabled:opacity-40 hover:bg-well"
          >
            ← Prev (K)
          </button>
          <button
            type="button"
            disabled={!nextDocId}
            onClick={() => nextDocId && router.push(`/documents/${nextDocId}`)}
            title="Next document (J)"
            className="rounded-lg border border-border bg-canvas px-2.5 py-1.5 text-xs font-medium text-ink disabled:opacity-40 hover:bg-well"
          >
            Next (J) →
          </button>
          <button
            type="button"
            onClick={() => setShowHistory((v) => !v)}
            className={`rounded-lg border px-2.5 py-1.5 text-xs font-medium transition ${
              showHistory ? "border-cobalt bg-cobalt/12 text-cobalt" : "border-border bg-canvas text-ink hover:bg-well"
            }`}
          >
            Audit ({history?.corrections.length ?? 0})
          </button>
          <button
            type="button"
            onClick={() => setShowJson((v) => !v)}
            className={`rounded-lg border px-2.5 py-1.5 text-xs font-medium transition ${
              showJson ? "border-cobalt bg-cobalt/12 text-cobalt" : "border-border bg-canvas text-ink hover:bg-well"
            }`}
          >
            JSON
          </button>
          <button
            type="button"
            onClick={() => setShowShortcuts((v) => !v)}
            aria-label="Keyboard shortcuts"
            className="rounded-lg border border-border bg-canvas px-2.5 py-1.5 font-mono text-xs text-muted hover:text-ink hover:bg-well"
          >
            ?
          </button>
          <button
            type="button"
            disabled={approving || doc.status === "failed"}
            onClick={() => void handleApprove(false)}
            className="rounded-lg border border-emerald-600/40 bg-emerald-600/12 px-3 py-1.5 text-xs font-semibold text-emerald-800 dark:text-emerald-300 hover:bg-emerald-600 hover:text-white disabled:opacity-40 transition"
          >
            Approve
          </button>
          <button
            type="button"
            disabled={approving || doc.status === "failed"}
            onClick={() => void handleApprove(true)}
            title="Approve and advance to next document (Shift+Enter)"
            className="rounded-lg bg-cobalt px-3 py-1.5 text-xs font-semibold text-white shadow-sm hover:opacity-95 disabled:opacity-40 transition"
          >
            Approve &amp; Next
          </button>
        </div>
      </div>

      {toast && (
        <div className="rounded-xl border border-cobalt/30 bg-cobalt/10 px-4 py-2.5 text-xs font-medium text-ink">
          {toast}
        </div>
      )}

      {showShortcuts && (
        <div className="rounded-xl border border-border bg-surface p-4 shadow-sm text-xs flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap gap-4">
            <span><kbd className="rounded border border-border bg-well px-1.5 py-0.5 font-mono">Tab</kbd> Next field</span>
            <span><kbd className="rounded border border-border bg-well px-1.5 py-0.5 font-mono">Enter</kbd> Jump to next unverified field</span>
            <span><kbd className="rounded border border-border bg-well px-1.5 py-0.5 font-mono">Shift+Enter</kbd> Approve &amp; Next</span>
            <span><kbd className="rounded border border-border bg-well px-1.5 py-0.5 font-mono">J</kbd> / <kbd className="rounded border border-border bg-well px-1.5 py-0.5 font-mono">K</kbd> Next / Prev document</span>
          </div>
          <button type="button" onClick={() => setShowShortcuts(false)} className="text-muted hover:text-ink">
            Close
          </button>
        </div>
      )}

      {doc.status === "failed" && (
        <div className="rounded-xl border border-red-500/30 bg-red-500/10 p-4 text-sm text-red-800 dark:text-red-300">
          <strong>Ingestion Failed:</strong> {doc.failure_reason || "Unreadable or unsupported document"}
        </div>
      )}

      {isNotAnInvoice && (
        <div
          role="alert"
          className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 shadow-sm flex flex-col gap-1.5 sm:flex-row sm:items-start sm:justify-between"
        >
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded-full border border-rose-500/40 bg-rose-500/20 px-2 py-0.5 font-mono text-[10px] font-bold uppercase tracking-wide text-rose-800 dark:text-rose-200">
                NOT_AN_INVOICE
              </span>
              <h2 className="text-sm font-semibold text-rose-900 dark:text-rose-200">
                {notAnInvoiceIssue?.message || "This document doesn't look like an invoice or receipt"}
              </h2>
            </div>
            <p className="text-xs text-rose-900/85 dark:text-rose-200/85">
              ProofDesk&apos;s pre-extraction document-type gate classified this file as a non-invoice document, so all
              fields were intentionally left empty (<code className="font-mono">null</code>, reason:{" "}
              <code className="font-mono">document is not an invoice</code>) instead of guessing from prose text.
            </p>
          </div>
        </div>
      )}

      {/* Split-Screen Review Workspace */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12 items-start">
        {/* LEFT PANE: Interactive Evidence Viewer + Color-Coded Bounding Boxes */}
        <section className="lg:col-span-6 xl:col-span-6 rounded-xl border border-border bg-surface shadow-sm overflow-hidden flex flex-col">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-well/40 px-3.5 py-2.5 text-xs">
            <span className="font-mono font-semibold text-ink">
              {hasPageViewer
                ? doc.pages.length > 1
                  ? `Source Page ${activePage} (${currentPageIdx + 1} of ${doc.pages.length})`
                  : `Source Page ${activePage}`
                : "Spreadsheet Cell Provenance"}
            </span>
            {hasPageViewer && (
              <div className="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => setZoom((z) => Math.max(60, z - 20))}
                  className="rounded border border-border bg-surface px-2 py-1 font-mono hover:bg-well"
                >
                  −
                </button>
                <span className="font-mono w-11 text-center">{zoom}%</span>
                <button
                  type="button"
                  onClick={() => setZoom((z) => Math.min(200, z + 20))}
                  className="rounded border border-border bg-surface px-2 py-1 font-mono hover:bg-well"
                >
                  +
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setZoom(100);
                    setRotation(0);
                  }}
                  className="rounded border border-border bg-surface px-2 py-1 hover:bg-well"
                >
                  Fit
                </button>
                <button
                  type="button"
                  onClick={() => setRotation((r) => (r + 90) % 360)}
                  className="rounded border border-border bg-surface px-2 py-1 hover:bg-well"
                >
                  Rotate
                </button>
                <button
                  type="button"
                  onClick={() => setShowBoxes((v) => !v)}
                  className={`rounded border px-2 py-1 font-medium ${
                    showBoxes ? "border-cobalt bg-cobalt/12 text-cobalt" : "border-border bg-surface text-muted"
                  }`}
                >
                  Boxes {showBoxes ? "ON" : "OFF"}
                </button>
              </div>
            )}
          </div>

          {hasPageViewer ? (
            <>
              <div className="relative bg-well/50 p-3 sm:p-4 overflow-auto max-h-[760px] flex items-start justify-center">
                <div
                  className="relative inline-block shrink-0 transition-transform origin-top"
                  style={{
                    width: `${zoom}%`,
                    transform: rotation ? `rotate(${rotation}deg)` : undefined,
                  }}
                >
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img
                    src={pageImageUrl(doc.id, activePage)}
                    alt={`Page ${activePage} of ${doc.filename || "document"}`}
                    className="block w-full h-auto rounded-lg border border-border shadow-md bg-white"
                  />
                  {/* Color-coded clickable highlight boxes */}
                  {activeBoxes.map((b) => {
                    const isFocused = activeField === b.key;
                    const left = `${b.bbox[0] * 100}%`;
                    const top = `${b.bbox[1] * 100}%`;
                    const width = `${Math.max(1.2, (b.bbox[2] - b.bbox[0]) * 100)}%`;
                    const height = `${Math.max(1.2, (b.bbox[3] - b.bbox[1]) * 100)}%`;
                    return (
                      <button
                        key={b.key}
                        type="button"
                        onClick={() => {
                          if (!b.key.startsWith("line_")) focusField(b.key);
                          else setActiveField(b.key);
                        }}
                        onMouseEnter={() => setActiveField(b.key)}
                        title={`${b.label} — click to inspect/edit`}
                        style={{
                          left,
                          top,
                          width,
                          height,
                          borderColor: b.color,
                          backgroundColor: isFocused ? `${b.color}38` : `${b.color}18`,
                          boxShadow: isFocused ? `0 0 0 2px ${b.color}` : undefined,
                        }}
                        className="absolute rounded-[3px] border-2 transition-all cursor-pointer focus:outline-none"
                      >
                        {isFocused && (
                          <span
                            style={{ backgroundColor: b.color }}
                            className="absolute -top-5 left-0 whitespace-nowrap rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold text-white shadow"
                          >
                            {b.label}
                          </span>
                        )}
                      </button>
                    );
                  })}
                </div>
              </div>

              {doc.pages.length > 1 && (
                <div className="flex items-center justify-between border-t border-border bg-well/30 px-4 py-2 text-xs">
                  <button
                    type="button"
                    disabled={currentPageIdx <= 0}
                    onClick={() => setActivePage(doc.pages[currentPageIdx - 1].page_number)}
                    className="rounded border border-border bg-surface px-2.5 py-1 disabled:opacity-40 hover:bg-well"
                  >
                    ← Prev Page
                  </button>
                  <span className="font-mono text-muted">
                    Page {activePage} / {doc.pages[doc.pages.length - 1].page_number}
                  </span>
                  <button
                    type="button"
                    disabled={currentPageIdx >= doc.pages.length - 1}
                    onClick={() => setActivePage(doc.pages[currentPageIdx + 1].page_number)}
                    className="rounded border border-border bg-surface px-2.5 py-1 disabled:opacity-40 hover:bg-well"
                  >
                    Next Page →
                  </button>
                </div>
              )}
            </>
          ) : (
            /* Structured Cell Provenance Viewer for XLSX / XLS / CSV */
            <div className="p-4 space-y-3">
              <p className="text-xs text-muted">
                Structured spreadsheet ingestion — every value is anchored to an exact workbook cell reference (cached values only; zero formula/macro execution).
              </p>
              <div className="rounded-lg border border-border overflow-hidden">
                <table className="w-full text-left text-xs">
                  <thead className="bg-well/60 font-mono text-[11px] uppercase text-muted border-b border-border">
                    <tr>
                      <th className="px-3 py-2">Field</th>
                      <th className="px-3 py-2">Cell Ref</th>
                      <th className="px-3 py-2">Source Evidence</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {SCALAR_META.map((m) => {
                      const f = ext?.fields?.[m.key];
                      const active = activeField === m.key;
                      return (
                        <tr
                          key={m.key}
                          onClick={() => focusField(m.key)}
                          className={`cursor-pointer transition ${active ? "bg-cobalt/10" : "hover:bg-well/40"}`}
                        >
                          <td className="px-3 py-2 font-medium flex items-center gap-2">
                            <span className="h-2 w-2 rounded-full" style={{ backgroundColor: m.color }} />
                            {m.label}
                          </td>
                          <td className="px-3 py-2 font-mono text-cobalt">
                            {f?.source?.cell_ref || "—"}
                          </td>
                          <td className="px-3 py-2 font-mono text-muted truncate max-w-[220px]">
                            {f?.source?.snippet || "—"}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </section>

        {/* RIGHT PANE: Validation Alerts + Inline Editable Fields + Proof Snippets + Line Items + Audit */}
        <section className="lg:col-span-6 xl:col-span-6 space-y-4">
          {/* 1. Pinned Validation Alerts */}
          {issues.length > 0 && (
            <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 p-3.5 space-y-2">
              <div className="flex items-center justify-between">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-amber-900 dark:text-amber-300">
                  Validation Alerts ({issues.length})
                </h2>
              </div>
              <ul className="space-y-1.5">
                {issues.map((iss) => (
                  <li
                    key={iss.id}
                    className={`rounded-lg border px-3 py-2 text-xs ${
                      iss.severity === "error"
                        ? "border-red-500/35 bg-red-500/10 text-red-900 dark:text-red-200"
                        : "border-amber-500/35 bg-surface/80 text-amber-900 dark:text-amber-200"
                    }`}
                  >
                    <div className="flex items-center gap-2 font-mono text-[10px] font-semibold uppercase">
                      <span>{iss.severity}</span>
                      <span>·</span>
                      <span>{iss.rule_code}</span>
                      {iss.field_name && <span>· {iss.field_name}</span>}
                    </div>
                    <p className="mt-0.5">{iss.message}</p>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {/* 2. Structured Header Fields with Proof & Inline Editing */}
          {ext && (
            <div className="rounded-xl border border-border bg-surface p-4 shadow-sm space-y-3">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold">Extracted Fields &amp; Source Proof</h2>
                <span className="font-mono text-[11px] text-muted">
                  Hover or click any field to highlight proof
                </span>
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                {SCALAR_META.map((m) => {
                  const meta = ext.fields?.[m.key];
                  const isFocused = activeField === m.key;
                  const isUngrounded = !meta?.value && Boolean(meta?.ungrounded_reason);
                  return (
                    <div
                      key={m.key}
                      onMouseEnter={() => {
                        setActiveField(m.key);
                        if (meta?.source?.page && meta.source.page !== activePage) {
                          setActivePage(meta.source.page);
                        }
                      }}
                      className={`rounded-xl border p-3 transition ${
                        isFocused
                          ? "border-cobalt bg-cobalt/5 ring-1 ring-cobalt/30"
                          : isUngrounded
                            ? "border-red-500/40 bg-red-500/5"
                            : "border-border bg-canvas/50"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-1.5">
                        <label
                          htmlFor={`field-${m.key}`}
                          className="flex items-center gap-1.5 text-[11px] font-semibold text-muted"
                        >
                          <span
                            className="h-2.5 w-2.5 rounded-full shrink-0"
                            style={{ backgroundColor: m.color }}
                          />
                          {m.label}
                        </label>
                        <div className="flex items-center gap-1 shrink-0">
                          {meta && (
                            <span className="rounded bg-well px-1.5 py-0.5 font-mono text-[10px] text-muted">
                              {meta.method}
                            </span>
                          )}
                          <span
                            className={`rounded-full border px-1.5 py-0.5 font-mono text-[10px] font-medium ${confidenceBadgeClass(
                              meta?.confidence
                            )}`}
                          >
                            {meta ? `${Math.round(meta.confidence * 100)}%` : "0%"}
                          </span>
                        </div>
                      </div>

                      <input
                        id={`field-${m.key}`}
                        ref={(el) => {
                          inputRefs.current[m.key] = el;
                        }}
                        type="text"
                        value={draftValues[m.key] ?? ""}
                        onFocus={() => setActiveField(m.key)}
                        onChange={(e) => {
                          setDraftValues((prev) => ({ ...prev, [m.key]: e.target.value }));
                          setDirty(true);
                        }}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && !e.shiftKey) {
                            e.preventDefault();
                            jumpToNextUnverified(m.key);
                          }
                        }}
                        placeholder="null (empty)"
                        className={`mt-1.5 w-full rounded-lg border border-border bg-surface px-2.5 py-1.5 text-xs text-ink placeholder:text-muted/60 focus:border-cobalt focus:outline-none ${
                          m.mono ? "font-mono tabular-nums" : ""
                        }`}
                      />

                      {/* Proof Snippet OR Explicit Ungrounded Reason */}
                      {meta?.source ? (
                        <p
                          title={meta.source.snippet || ""}
                          className="mt-1.5 truncate font-mono text-[10px] text-muted"
                        >
                          <span className="text-emerald-700 dark:text-emerald-400 font-semibold">
                            ✓ {meta.source.cell_ref || `p.${meta.source.page ?? 1}`}
                          </span>{" "}
                          {meta.source.snippet || "Verified in document"}
                        </p>
                      ) : meta?.ungrounded_reason ? (
                        <p className="mt-1.5 text-[10px] font-medium text-red-700 dark:text-red-400">
                          ✕ {meta.ungrounded_reason}
                        </p>
                      ) : (
                        <p className="mt-1.5 font-mono text-[10px] text-muted">Not present in source</p>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* 3. Editable Line Items Table */}
          {ext && (
            <div className="rounded-xl border border-border bg-surface p-4 shadow-sm space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="text-sm font-semibold">Line Items ({draftLines.length})</h2>
                  <p className="font-mono text-[11px] text-muted">
                    Live sum: <strong className="text-ink">{linesSum.toFixed(2)}</strong>
                    {draftValues.subtotal ? ` · Subtotal: ${draftValues.subtotal}` : ""}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setDraftLines((prev) => [
                      ...prev,
                      {
                        description: "",
                        quantity: "1",
                        unit_price: "0.00",
                        amount: "0.00",
                        currency: draftValues.currency || "USD",
                      },
                    ]);
                    setDirty(true);
                  }}
                  className="rounded-lg border border-border bg-canvas px-2.5 py-1 text-xs font-medium text-ink hover:bg-well"
                >
                  + Add Row
                </button>
              </div>

              {draftLines.length === 0 ? (
                <p className="text-xs text-muted">No line items extracted for this document.</p>
              ) : (
                <div className="overflow-x-auto rounded-lg border border-border">
                  <table className="w-full text-left text-xs">
                    <thead className="bg-well/50 font-mono text-[10px] uppercase text-muted border-b border-border">
                      <tr>
                        <th className="px-2.5 py-2">Description</th>
                        <th className="px-2 py-2 w-16">Qty</th>
                        <th className="px-2 py-2 w-24">Unit Price</th>
                        <th className="px-2 py-2 w-24">Amount</th>
                        <th className="px-2 py-2 w-10"></th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border">
                      {draftLines.map((li, idx) => (
                        <tr
                          key={idx}
                          onMouseEnter={() => setActiveField(`line_${idx}`)}
                          className={activeField === `line_${idx}` ? "bg-cobalt/8" : ""}
                        >
                          <td className="px-2 py-1.5">
                            <input
                              type="text"
                              value={li.description}
                              onChange={(e) => {
                                const v = e.target.value;
                                setDraftLines((prev) =>
                                  prev.map((row, i) => (i === idx ? { ...row, description: v } : row))
                                );
                                setDirty(true);
                              }}
                              className="w-full rounded border border-transparent bg-transparent px-1.5 py-1 text-xs focus:border-cobalt focus:bg-surface focus:outline-none"
                            />
                          </td>
                          <td className="px-1.5 py-1.5">
                            <input
                              type="text"
                              value={li.quantity}
                              onChange={(e) => {
                                const v = e.target.value;
                                setDraftLines((prev) =>
                                  prev.map((row, i) => (i === idx ? { ...row, quantity: v } : row))
                                );
                                setDirty(true);
                              }}
                              className="w-full rounded border border-transparent bg-transparent px-1.5 py-1 font-mono text-xs focus:border-cobalt focus:bg-surface focus:outline-none"
                            />
                          </td>
                          <td className="px-1.5 py-1.5">
                            <input
                              type="text"
                              value={li.unit_price}
                              onChange={(e) => {
                                const v = e.target.value;
                                setDraftLines((prev) =>
                                  prev.map((row, i) => (i === idx ? { ...row, unit_price: v } : row))
                                );
                                setDirty(true);
                              }}
                              className="w-full rounded border border-transparent bg-transparent px-1.5 py-1 font-mono text-xs focus:border-cobalt focus:bg-surface focus:outline-none"
                            />
                          </td>
                          <td className="px-1.5 py-1.5">
                            <input
                              type="text"
                              value={li.amount}
                              onChange={(e) => {
                                const v = e.target.value;
                                setDraftLines((prev) =>
                                  prev.map((row, i) => (i === idx ? { ...row, amount: v } : row))
                                );
                                setDirty(true);
                              }}
                              className="w-full rounded border border-transparent bg-transparent px-1.5 py-1 font-mono font-semibold text-xs focus:border-cobalt focus:bg-surface focus:outline-none"
                            />
                          </td>
                          <td className="px-1.5 py-1.5 text-center">
                            <button
                              type="button"
                              aria-label={`Remove line item ${idx + 1}`}
                              onClick={() => {
                                setDraftLines((prev) => prev.filter((_, i) => i !== idx));
                                setDirty(true);
                              }}
                              className="text-red-600 dark:text-red-400 hover:underline text-xs"
                            >
                              ✕
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}

          {/* 4. Save Correction Bar (creates version v+1 + audit log + re-validates) */}
          {dirty && ext && (
            <div className="sticky bottom-3 rounded-xl border border-cobalt/40 bg-surface p-3.5 shadow-lg flex flex-col gap-2.5 sm:flex-row sm:items-center">
              <input
                type="text"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="Correction audit reason (e.g., Fixed vendor typo)…"
                className="flex-1 rounded-lg border border-border bg-canvas px-3 py-2 text-xs text-ink focus:border-cobalt focus:outline-none"
              />
              <div className="flex items-center gap-2 shrink-0">
                <button
                  type="button"
                  onClick={() => void loadWorkspace()}
                  className="rounded-lg border border-border bg-canvas px-3 py-2 text-xs font-medium text-muted hover:text-ink"
                >
                  Discard
                </button>
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => void handleSaveCorrection()}
                  className="rounded-lg bg-cobalt px-4 py-2 text-xs font-semibold text-white shadow-sm hover:opacity-95 disabled:opacity-50"
                >
                  {saving ? "Saving…" : `Save v${ext.version + 1} & Re-Validate`}
                </button>
              </div>
            </div>
          )}

          {/* 5. Version & Audit Trail Drawer */}
          {showHistory && history && (
            <div className="rounded-xl border border-border bg-surface p-4 shadow-sm space-y-3">
              <h2 className="text-sm font-semibold">
                Version History ({history.versions.length}) &amp; Audit Log ({history.corrections.length})
              </h2>
              <div className="flex flex-wrap gap-2">
                {history.versions.map((v) => (
                  <span
                    key={v.id}
                    className={`rounded-full border px-2.5 py-0.5 font-mono text-[11px] ${
                      v.is_current
                        ? "border-cobalt bg-cobalt/12 text-cobalt font-semibold"
                        : "border-border bg-well text-muted"
                    }`}
                  >
                    v{v.version} · {v.created_by}
                  </span>
                ))}
              </div>
              {history.corrections.length === 0 ? (
                <p className="text-xs text-muted">No manual corrections recorded yet.</p>
              ) : (
                <div className="space-y-2">
                  {history.corrections.map((c) => (
                    <div key={c.id} className="rounded-lg border border-border bg-well/30 p-3 text-xs space-y-1">
                      <div className="flex items-center justify-between font-mono text-[11px] text-muted">
                        <span>actor: {c.actor}</span>
                        <span>{new Date(c.created_at).toLocaleString()}</span>
                      </div>
                      {c.reason && <p className="font-medium text-ink">{c.reason}</p>}
                      <pre className="overflow-x-auto rounded bg-canvas p-2 font-mono text-[11px] text-muted">
                        {JSON.stringify(c.changes, null, 2)}
                      </pre>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* 6. Raw Grounded Extraction JSON Inspector */}
          {showJson && ext && (
            <div
              ref={jsonPanelRef}
              data-testid="json-inspector"
              className="scroll-mt-20 rounded-xl border border-border bg-surface p-4 shadow-sm space-y-2"
            >
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold">Grounded Extraction JSON</h2>
                <button
                  type="button"
                  onClick={() => {
                    void navigator.clipboard.writeText(JSON.stringify(ext, null, 2));
                    setToast("Copied extraction JSON to clipboard.");
                  }}
                  className="rounded border border-border bg-canvas px-2.5 py-1 text-xs hover:bg-well"
                >
                  Copy JSON
                </button>
              </div>
              <pre className="max-h-96 overflow-auto rounded-lg border border-border bg-canvas p-3 font-mono text-[11px] text-ink">
                {JSON.stringify(ext, null, 2)}
              </pre>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
