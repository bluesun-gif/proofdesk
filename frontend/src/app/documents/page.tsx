"use client";

import Link from "next/link";
import { Suspense, useCallback, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import {
  apiFetch,
  confidenceBadgeClass,
  shortMime,
  statusBadgeClass,
  type DocumentSummary,
} from "@/lib/api";

function DocumentsQueueContent() {
  const sp = useSearchParams();
  const [statusFilter, setStatusFilter] = useState(sp.get("status") || "");
  const [supplier, setSupplier] = useState("");
  const [currency, setCurrency] = useState("");
  const [fileType, setFileType] = useState("");
  const [hasIssues, setHasIssues] = useState("");
  const [offset, setOffset] = useState(0);
  const limit = 25;

  const [total, setTotal] = useState(0);
  const [items, setItems] = useState<DocumentSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [retrying, setRetrying] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const fetchDocs = useCallback(async () => {
    setLoading(true);
    try {
      const qs = new URLSearchParams({ limit: String(limit), offset: String(offset) });
      if (statusFilter) qs.set("status", statusFilter);
      if (supplier.trim()) qs.set("supplier", supplier.trim());
      if (currency) qs.set("currency", currency);
      if (fileType) qs.set("file_type", fileType);
      if (hasIssues) qs.set("has_issues", hasIssues);

      const data = await apiFetch<{ total: number; items: DocumentSummary[] }>(
        `/api/v1/documents?${qs.toString()}`
      );
      setTotal(data.total);
      setItems(data.items);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Failed to load documents");
    } finally {
      setLoading(false);
    }
  }, [statusFilter, supplier, currency, fileType, hasIssues, offset]);

  useEffect(() => {
    void fetchDocs();
  }, [fetchDocs]);

  async function handleRetryFailed() {
    setRetrying(true);
    setNotice(null);
    try {
      const res = await apiFetch<{ retried_count: number }>("/api/v1/jobs/retry-failed", {
        method: "POST",
      });
      setNotice(`Retried ${res.retried_count} failed job(s).`);
      await fetchDocs();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Retry failed");
    } finally {
      setRetrying(false);
    }
  }

  function resetFilters() {
    setStatusFilter("");
    setSupplier("");
    setCurrency("");
    setFileType("");
    setHasIssues("");
    setOffset(0);
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="font-mono text-xs uppercase tracking-wider text-muted">Document Queue</p>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight">
            Documents <span className="font-mono text-lg text-muted">({total})</span>
          </h1>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={retrying}
            onClick={() => void handleRetryFailed()}
            className="rounded-lg border border-border bg-surface px-3 py-2 text-xs font-medium text-ink hover:bg-well disabled:opacity-50 transition"
          >
            {retrying ? "Retrying…" : "Retry Failed Jobs"}
          </button>
          <Link
            href="/upload"
            className="rounded-lg bg-cobalt px-3.5 py-2 text-xs font-medium text-white shadow-sm hover:opacity-95 transition"
          >
            + Upload
          </Link>
        </div>
      </div>

      {notice && (
        <div className="rounded-xl border border-cobalt/30 bg-cobalt/10 px-4 py-2.5 text-xs text-ink">
          {notice}
        </div>
      )}

      {/* Multi-facet Filter Bar */}
      <div className="rounded-xl border border-border bg-surface p-3.5 shadow-sm grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-6">
        <input
          type="text"
          value={supplier}
          onChange={(e) => {
            setSupplier(e.target.value);
            setOffset(0);
          }}
          placeholder="Filter by supplier…"
          className="rounded-lg border border-border bg-canvas px-3 py-2 text-xs text-ink placeholder:text-muted focus:border-cobalt focus:outline-none"
        />
        <select
          aria-label="Filter by status"
          value={statusFilter}
          onChange={(e) => {
            setStatusFilter(e.target.value);
            setOffset(0);
          }}
          className="rounded-lg border border-border bg-canvas px-3 py-2 text-xs text-ink focus:border-cobalt focus:outline-none"
        >
          <option value="">All statuses</option>
          <option value="needs_review">Needs Review</option>
          <option value="extracted">Extracted</option>
          <option value="approved">Approved</option>
          <option value="failed">Failed</option>
        </select>
        <select
          aria-label="Filter by currency"
          value={currency}
          onChange={(e) => {
            setCurrency(e.target.value);
            setOffset(0);
          }}
          className="rounded-lg border border-border bg-canvas px-3 py-2 text-xs text-ink focus:border-cobalt focus:outline-none"
        >
          <option value="">All currencies</option>
          <option value="USD">USD</option>
          <option value="EUR">EUR</option>
          <option value="GBP">GBP</option>
          <option value="CAD">CAD</option>
          <option value="BDT">BDT</option>
          <option value="MYR">MYR</option>
        </select>
        <select
          aria-label="Filter by file type"
          value={fileType}
          onChange={(e) => {
            setFileType(e.target.value);
            setOffset(0);
          }}
          className="rounded-lg border border-border bg-canvas px-3 py-2 text-xs text-ink focus:border-cobalt focus:outline-none"
        >
          <option value="">All formats</option>
          <option value="pdf">PDF</option>
          <option value="png">PNG</option>
          <option value="jpg">JPG</option>
          <option value="tiff">TIFF</option>
          <option value="xlsx">XLSX</option>
          <option value="xls">XLS</option>
          <option value="csv">CSV</option>
        </select>
        <select
          aria-label="Filter by validation issues"
          value={hasIssues}
          onChange={(e) => {
            setHasIssues(e.target.value);
            setOffset(0);
          }}
          className="rounded-lg border border-border bg-canvas px-3 py-2 text-xs text-ink focus:border-cobalt focus:outline-none"
        >
          <option value="">Issues: Any</option>
          <option value="true">Has open issues</option>
          <option value="false">Zero issues</option>
        </select>
        <button
          type="button"
          onClick={resetFilters}
          className="rounded-lg border border-border bg-well px-3 py-2 text-xs font-medium text-ink hover:bg-well/80 transition"
        >
          Reset Filters
        </button>
      </div>

      {/* Desktop Table */}
      <div className="hidden md:block rounded-xl border border-border bg-surface shadow-sm overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-border bg-well/50 font-mono text-[11px] uppercase text-muted">
            <tr>
              <th className="px-4 py-3">Document / Inv #</th>
              <th className="px-4 py-3">Supplier</th>
              <th className="px-4 py-3">Date</th>
              <th className="px-4 py-3 text-right">Total</th>
              <th className="px-4 py-3">Confidence</th>
              <th className="px-4 py-3">Status</th>
              <th className="px-4 py-3 text-right">Action</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {loading ? (
              <tr>
                <td colSpan={7} className="px-4 py-8 text-center text-muted">
                  Loading documents…
                </td>
              </tr>
            ) : items.length === 0 ? (
              <tr>
                <td colSpan={7} className="px-4 py-8 text-center text-muted">
                  No documents match these filters.
                </td>
              </tr>
            ) : (
              items.map((doc) => (
                <tr key={doc.id} className="hover:bg-well/40 transition">
                  <td className="px-4 py-3">
                    <div className="flex items-center gap-2">
                      <span className="rounded border border-border bg-well px-1.5 py-0.5 font-mono text-[10px] text-muted">
                        {shortMime(doc.detected_mime)}
                      </span>
                      <div className="min-w-0">
                        <div className="font-mono font-semibold text-ink">
                          {doc.invoice_number || "—"}
                        </div>
                        <div className="text-[11px] text-muted truncate max-w-[220px]">
                          {doc.filename} (p.{doc.page_start}
                          {doc.page_end > doc.page_start ? `–${doc.page_end}` : ""})
                        </div>
                      </div>
                    </div>
                  </td>
                  <td className="px-4 py-3 max-w-[200px] truncate">{doc.supplier_name || "—"}</td>
                  <td className="px-4 py-3 font-mono tabular-nums text-muted">
                    {doc.invoice_date || "—"}
                  </td>
                  <td className="px-4 py-3 text-right font-mono font-semibold tabular-nums">
                    {doc.total ? `${doc.currency || ""} ${doc.total}`.trim() : "—"}
                  </td>
                  <td className="px-4 py-3">
                    <span
                      className={`inline-flex rounded-full border px-2 py-0.5 font-mono text-[10px] font-medium ${confidenceBadgeClass(
                        doc.overall_confidence
                      )}`}
                    >
                      {doc.overall_confidence != null
                        ? `${Math.round(doc.overall_confidence * 100)}%`
                        : "—"}
                    </span>
                  </td>
                  <td className="px-4 py-3">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span
                        className={`inline-flex rounded-full border px-2 py-0.5 font-mono text-[10px] font-medium ${statusBadgeClass(
                          doc.status
                        )}`}
                      >
                        {doc.status}
                      </span>
                      {doc.not_an_invoice && (
                        <span className="inline-flex rounded-full border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 font-mono text-[10px] font-semibold text-rose-800 dark:text-rose-300">
                          Not an invoice
                        </span>
                      )}
                      {doc.open_issues_count > 0 && (
                        <span className="rounded-full bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-800 dark:text-amber-300">
                          {doc.open_issues_count}!
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="px-4 py-3 text-right">
                    <Link
                      href={`/documents/${doc.id}`}
                      className="rounded-md bg-cobalt/12 px-2.5 py-1 font-medium text-cobalt hover:bg-cobalt hover:text-white transition"
                    >
                      Review →
                    </Link>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {/* Mobile Cards (Zero Horizontal Scroll at 390px) */}
      <div className="md:hidden space-y-2.5">
        {loading ? (
          <div className="rounded-xl border border-border bg-surface p-6 text-center text-xs text-muted">
            Loading documents…
          </div>
        ) : items.length === 0 ? (
          <div className="rounded-xl border border-border bg-surface p-6 text-center text-xs text-muted">
            No documents match these filters.
          </div>
        ) : (
          items.map((doc) => (
            <Link
              key={doc.id}
              href={`/documents/${doc.id}`}
              className="block rounded-xl border border-border bg-surface p-3.5 shadow-sm space-y-2"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono text-xs font-semibold text-ink truncate">
                  {doc.invoice_number || doc.filename}
                </span>
                <div className="flex items-center gap-1 shrink-0">
                  {doc.not_an_invoice && (
                    <span className="rounded-full border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 font-mono text-[10px] font-semibold text-rose-800 dark:text-rose-300">
                      Not an invoice
                    </span>
                  )}
                  <span className={`rounded-full border px-2 py-0.5 font-mono text-[10px] font-medium ${statusBadgeClass(doc.status)}`}>
                    {doc.status}
                  </span>
                </div>
              </div>
              <p className="text-xs text-muted truncate">
                {doc.not_an_invoice ? "Not an invoice or receipt" : doc.supplier_name || "Unknown supplier"} · {shortMime(doc.detected_mime)}
              </p>
              <div className="flex items-center justify-between text-xs pt-1 border-t border-border/60">
                <span className="font-mono text-muted">{doc.invoice_date || "—"}</span>
                <span className="font-mono font-semibold text-ink">
                  {doc.total ? `${doc.currency || ""} ${doc.total}`.trim() : "—"}
                </span>
              </div>
            </Link>
          ))
        )}
      </div>

      {/* Pagination */}
      <div className="flex items-center justify-between text-xs text-muted">
        <span>
          Showing {total === 0 ? 0 : offset + 1}–{Math.min(total, offset + limit)} of {total}
        </span>
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={offset === 0}
            onClick={() => setOffset(Math.max(0, offset - limit))}
            className="rounded-lg border border-border bg-surface px-3 py-1.5 font-medium text-ink disabled:opacity-40 hover:bg-well"
          >
            Previous
          </button>
          <button
            type="button"
            disabled={offset + limit >= total}
            onClick={() => setOffset(offset + limit)}
            className="rounded-lg border border-border bg-surface px-3 py-1.5 font-medium text-ink disabled:opacity-40 hover:bg-well"
          >
            Next
          </button>
        </div>
      </div>
    </div>
  );
}

export default function DocumentsPage() {
  return (
    <Suspense fallback={<div className="p-6 text-sm text-muted">Loading queue…</div>}>
      <DocumentsQueueContent />
    </Suspense>
  );
}
