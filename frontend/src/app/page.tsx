"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import {
  apiFetch,
  shortMime,
  statusBadgeClass,
  type DocumentSummary,
  type HealthResponse,
  type MetricsResponse,
} from "@/lib/api";

export default function DashboardPage() {
  const [metrics, setMetrics] = useState<MetricsResponse | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [recentDocs, setRecentDocs] = useState<DocumentSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [m, h, docs] = await Promise.all([
        apiFetch<MetricsResponse>("/api/v1/metrics"),
        fetch("/api/health", { cache: "no-store" }).then((r) => r.json() as Promise<HealthResponse>),
        apiFetch<{ total: number; items: DocumentSummary[] }>("/api/v1/documents?limit=8"),
      ]);
      setMetrics(m);
      setHealth(h);
      setRecentDocs(docs.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load dashboard data");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const op = metrics?.operational;
  const initialLoading = loading && !metrics;

  return (
    <div className="space-y-6">
      {/* Header row */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="font-mono text-xs uppercase tracking-wider text-muted">
            Operational Overview
          </p>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight">ProofDesk Ledger</h1>
          <p className="mt-1 text-sm text-muted">
            Every extracted value is verified against source coordinates or returned null with a reason.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/upload"
            className="rounded-lg bg-cobalt px-3.5 py-2 text-sm font-medium text-white shadow-sm hover:opacity-95 transition"
          >
            + Upload Documents
          </Link>
          <Link
            href="/documents?status=needs_review"
            className="rounded-lg border border-border bg-surface px-3.5 py-2 text-sm font-medium text-ink hover:bg-well transition"
          >
            Review Queue{initialLoading ? "" : ` (${op?.needs_review_count ?? 0})`}
          </Link>
          <Link
            href="/reconcile"
            className="rounded-lg border border-border bg-surface px-3.5 py-2 text-sm font-medium text-ink hover:bg-well transition"
          >
            Reconcile
          </Link>
          <button
            type="button"
            onClick={() => void loadAll()}
            className="rounded-lg border border-border bg-surface px-3 py-2 text-sm font-medium text-muted hover:bg-well hover:text-ink transition"
          >
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-800 dark:text-red-300">
          {error}
        </div>
      )}

      {/* Primary KPI Grid */}
      <section aria-label="Operational KPIs" className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        {initialLoading
          ? Array.from({ length: 6 }).map((_, idx) => (
              <div
                key={`kpi-skel-${idx}`}
                className="rounded-xl border border-border bg-surface p-4 shadow-sm animate-pulse"
                aria-busy="true"
              >
                <div className="h-3 w-20 rounded bg-well" />
                <div className="mt-3 h-7 w-14 rounded bg-well" />
                <div className="mt-2.5 h-2.5 w-24 rounded bg-well" />
              </div>
            ))
          : [
              {
                label: "Total Documents",
                value: String(op?.total_documents ?? 0),
                sub: `${op?.processed_today ?? 0} today`,
                tone: "text-ink",
              },
              {
                label: "Extracted",
                value: String(op?.extracted_count ?? 0),
                sub: `${op?.approved_count ?? 0} approved`,
                tone: "text-emerald-700 dark:text-emerald-400",
              },
              {
                label: "Needs Review",
                value: String(op?.needs_review_count ?? 0),
                sub: `${op?.open_issues_count ?? 0} open issues`,
                tone: (op?.needs_review_count ?? 0) > 0 ? "text-amber-700 dark:text-amber-400" : "text-ink",
              },
              {
                label: "Failure Rate",
                value: `${op?.failure_rate_pct ?? 0}%`,
                sub: `${op?.failed_count ?? 0} failed`,
                tone:
                  (op?.failed_count ?? 0) > 0
                    ? "text-red-700 dark:text-red-400"
                    : "text-emerald-700 dark:text-emerald-400",
              },
              {
                label: "Avg Confidence",
                value: op?.avg_confidence != null ? `${(op.avg_confidence * 100).toFixed(1)}%` : "—",
                sub: "grounded fields",
                tone: "text-cobalt",
              },
              {
                label: "Reconciliations",
                value: String(op?.total_reconciliations ?? 0),
                sub: "PDF / Excel / CSV",
                tone: "text-ink",
              },
            ].map((kpi) => (
              <div
                key={kpi.label}
                className="rounded-xl border border-border bg-surface p-4 shadow-sm"
              >
                <p className="text-xs font-medium text-muted">{kpi.label}</p>
                <p className={`mt-1.5 font-mono text-2xl font-semibold tabular-nums ${kpi.tone}`}>
                  {kpi.value}
                </p>
                <p className="mt-1 text-[11px] text-muted">{kpi.sub}</p>
              </div>
            ))}
      </section>

      {/* Two-column layout: Recent Documents + Live System Readiness */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-3">
        {/* Recent Documents */}
        <section className="lg:col-span-2 rounded-xl border border-border bg-surface shadow-sm overflow-hidden">
          <div className="flex items-center justify-between border-b border-border px-4 py-3.5 sm:px-5">
            <div>
              <h2 className="text-sm font-semibold">Recent Documents</h2>
              <p className="text-xs text-muted">Click any invoice to inspect bounding boxes &amp; source proof</p>
            </div>
            <Link href="/documents" className="text-xs font-medium text-cobalt hover:underline">
              View all →
            </Link>
          </div>

          {initialLoading ? (
            <div className="divide-y divide-border" aria-busy="true" aria-label="Loading recent documents">
              {Array.from({ length: 4 }).map((_, idx) => (
                <div
                  key={`doc-skel-${idx}`}
                  className="flex flex-col gap-2 px-4 py-3.5 sm:px-5 sm:flex-row sm:items-center sm:justify-between animate-pulse"
                >
                  <div className="space-y-2 flex-1">
                    <div className="flex items-center gap-2">
                      <div className="h-4 w-10 rounded bg-well" />
                      <div className="h-4 w-36 rounded bg-well" />
                      <div className="h-4 w-20 rounded-full bg-well" />
                    </div>
                    <div className="h-3 w-56 rounded bg-well" />
                  </div>
                  <div className="flex items-center gap-3 shrink-0">
                    <div className="h-5 w-20 rounded bg-well" />
                    <div className="h-4 w-14 rounded bg-well" />
                  </div>
                </div>
              ))}
            </div>
          ) : recentDocs.length === 0 ? (
            <div className="p-8 text-center">
              <p className="text-sm text-muted">No documents ingested yet.</p>
              <Link
                href="/upload"
                className="mt-3 inline-flex rounded-lg bg-cobalt px-3.5 py-2 text-xs font-medium text-white"
              >
                Upload your first invoice
              </Link>
            </div>
          ) : (
            <div className="divide-y divide-border">
              {recentDocs.map((doc) => (
                <Link
                  key={doc.id}
                  href={`/documents/${doc.id}`}
                  className="flex flex-col gap-2 px-4 py-3 sm:px-5 sm:flex-row sm:items-center sm:justify-between hover:bg-well/60 transition"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="rounded border border-border bg-well px-1.5 py-0.5 font-mono text-[10px] font-medium text-muted">
                        {shortMime(doc.detected_mime)}
                      </span>
                      <span className="font-mono text-xs font-semibold text-ink truncate">
                        {doc.invoice_number || doc.filename}
                      </span>
                      <span
                        className={`rounded-full border px-2 py-0.5 font-mono text-[10px] font-medium ${statusBadgeClass(
                          doc.status
                        )}`}
                      >
                        {doc.status}
                      </span>
                      {doc.not_an_invoice && (
                        <span className="rounded-full border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 font-mono text-[10px] font-semibold text-rose-800 dark:text-rose-300">
                          Not an invoice
                        </span>
                      )}
                    </div>
                    <p className="mt-0.5 text-xs text-muted truncate">
                      {doc.not_an_invoice ? "Not an invoice or receipt" : doc.supplier_name || "Unknown supplier"} · {doc.filename}
                      {doc.invoice_date ? ` · ${doc.invoice_date}` : ""}
                    </p>
                  </div>
                  <div className="flex items-center justify-between sm:justify-end gap-3 shrink-0">
                    <span className="font-mono text-sm font-semibold tabular-nums text-ink">
                      {doc.total ? `${doc.currency || ""} ${doc.total}`.trim() : "—"}
                    </span>
                    {doc.open_issues_count > 0 && (
                      <span className="rounded-full bg-amber-500/15 px-2 py-0.5 font-mono text-[10px] font-semibold text-amber-800 dark:text-amber-300">
                        {doc.open_issues_count} issue{doc.open_issues_count === 1 ? "" : "s"}
                      </span>
                    )}
                    <span className="text-xs font-medium text-cobalt">Review →</span>
                  </div>
                </Link>
              ))}
            </div>
          )}
        </section>

        {/* System Health & Pipeline Readiness */}
        <section className="rounded-xl border border-border bg-surface p-4 sm:p-5 shadow-sm flex flex-col justify-between gap-4">
          <div>
            <div className="flex items-center justify-between">
              <div>
                <p className="font-mono text-[11px] uppercase tracking-wider text-muted">
                  Live Health Probe
                </p>
                <h2 className="mt-0.5 text-sm font-semibold">Infrastructure Services</h2>
              </div>
              <span
                className={`rounded-full border px-2.5 py-0.5 font-mono text-[11px] font-semibold ${
                  health?.status === "ok"
                    ? "border-emerald-500/30 bg-emerald-500/15 text-emerald-800 dark:text-emerald-300"
                    : "border-amber-500/30 bg-amber-500/15 text-amber-800 dark:text-amber-300"
                }`}
              >
                ● {(health?.status || "checking").toUpperCase()}
              </span>
            </div>

            <div className="mt-3 space-y-2">
              {health?.services ? (
                Object.entries(health.services).map(([key, svc]) => (
                  <div
                    key={key}
                    className="flex items-center justify-between rounded-lg border border-border bg-well/40 px-3 py-2"
                  >
                    <div className="min-w-0">
                      <p className="text-xs font-medium capitalize text-ink">{key}</p>
                      <p className="font-mono text-[11px] text-muted truncate">{svc.detail}</p>
                    </div>
                    <span
                      className={`ml-2 shrink-0 rounded-full px-2 py-0.5 font-mono text-[10px] font-semibold ${
                        svc.status === "ok"
                          ? "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300"
                          : "bg-red-500/15 text-red-800 dark:text-red-300"
                      }`}
                    >
                      {svc.status.toUpperCase()}
                    </span>
                  </div>
                ))
              ) : (
                <div className="space-y-2 animate-pulse" aria-busy="true" aria-label="Checking infrastructure services">
                  {Array.from({ length: 4 }).map((_, idx) => (
                    <div
                      key={`svc-skel-${idx}`}
                      className="flex items-center justify-between rounded-lg border border-border bg-well/40 px-3 py-2.5"
                    >
                      <div className="space-y-1.5">
                        <div className="h-3 w-16 rounded bg-well" />
                        <div className="h-2.5 w-32 rounded bg-well" />
                      </div>
                      <div className="h-4 w-10 rounded-full bg-well" />
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          <div className="border-t border-border pt-3">
            <p className="font-mono text-[10px] uppercase tracking-wider text-muted">
              Celery Queues
            </p>
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              {(health?.queues || ["ingest", "ocr", "extract", "validate", "embed", "reconcile"]).map(
                (q) => (
                  <span
                    key={q}
                    className="rounded border border-border bg-well px-2 py-0.5 font-mono text-[11px] text-ink"
                  >
                    {q}
                  </span>
                )
              )}
            </div>
            <div className="mt-3 flex items-center justify-between text-xs">
              <Link href="/evaluation" className="font-medium text-cobalt hover:underline">
                View Benchmark &amp; 1,000-page Stress Report →
              </Link>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
