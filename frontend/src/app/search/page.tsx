"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import {
  apiFetch,
  shortMime,
  statusBadgeClass,
  type SearchResponse,
} from "@/lib/api";

function HighlightedSnippet({ text }: { text: string }) {
  if (!text) return null;
  const parts = text.split(/(<mark>.*?<\/mark>)/gi);
  return (
    <p className="mt-1.5 text-xs text-muted leading-relaxed">
      {parts.map((part, i) => {
        const m = part.match(/^<mark>(.*)<\/mark>$/i);
        if (m) {
          return (
            <mark
              key={i}
              className="rounded bg-amber-400/35 px-1 text-ink font-medium"
            >
              {m[1]}
            </mark>
          );
        }
        return <span key={i}>{part}</span>;
      })}
    </p>
  );
}

export default function SearchPage() {
  const [q, setQ] = useState("cloud compute");
  const [mode, setMode] = useState<"keyword" | "semantic" | "hybrid">("hybrid");
  const [supplier, setSupplier] = useState("");
  const [currency, setCurrency] = useState("");
  const [status, setStatus] = useState("");
  const [hasIssues, setHasIssues] = useState("");
  const [amountMin, setAmountMin] = useState("");
  const [amountMax, setAmountMax] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");

  const [data, setData] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runSearch = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const qs = new URLSearchParams({ q, mode, limit: "25" });
      if (supplier.trim()) qs.set("supplier", supplier.trim());
      if (currency) qs.set("currency", currency);
      if (status) qs.set("status", status);
      if (hasIssues) qs.set("has_issues", hasIssues);
      if (amountMin) qs.set("amount_min", amountMin);
      if (amountMax) qs.set("amount_max", amountMax);
      if (dateFrom) qs.set("date_from", dateFrom);
      if (dateTo) qs.set("date_to", dateTo);

      const res = await apiFetch<SearchResponse>(`/api/v1/search?${qs.toString()}`);
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Search failed");
    } finally {
      setLoading(false);
    }
  }, [q, mode, supplier, currency, status, hasIssues, amountMin, amountMax, dateFrom, dateTo]);

  useEffect(() => {
    void runSearch();
  }, [runSearch]);

  return (
    <div className="space-y-5">
      <div>
        <p className="font-mono text-xs uppercase tracking-wider text-muted">
          PostgreSQL tsvector + pgvector HNSW + RRF
        </p>
        <h1 className="mt-1 text-2xl font-semibold tracking-tight">Hybrid Document Search</h1>
        <p className="mt-1 text-sm text-muted">
          Search across extracted fields, line items, and full OCR text using exact keywords, local BAAI/bge-small-en-v1.5 vector embeddings, or Reciprocal Rank Fusion.
        </p>
      </div>

      {/* Unified Query + Mode Toggle + Structured Filters */}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void runSearch();
        }}
        className="rounded-xl border border-border bg-surface p-4 shadow-sm space-y-3.5"
      >
        <div className="flex flex-col gap-2.5 md:flex-row">
          <input
            type="text"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Search invoice #, vendor, line item, or natural language (e.g. cloud hosting)…"
            className="flex-1 rounded-lg border border-border bg-canvas px-3.5 py-2.5 text-sm text-ink placeholder:text-muted focus:border-cobalt focus:outline-none"
          />

          <div
            role="group"
            aria-label="Search mode"
            className="inline-flex rounded-lg border border-border bg-well p-1 shrink-0"
          >
            {(["keyword", "semantic", "hybrid"] as const).map((m) => (
              <button
                key={m}
                type="button"
                onClick={() => setMode(m)}
                className={`rounded-md px-3 py-1.5 text-xs font-medium capitalize transition ${
                  mode === m ? "bg-surface text-cobalt shadow-sm" : "text-muted hover:text-ink"
                }`}
              >
                {m === "hybrid" ? "Hybrid (RRF)" : m}
              </button>
            ))}
          </div>

          <button
            type="submit"
            disabled={loading}
            className="rounded-lg bg-cobalt px-5 py-2.5 text-sm font-medium text-white shadow-sm hover:opacity-95 disabled:opacity-50"
          >
            {loading ? "Searching…" : "Search"}
          </button>
        </div>

        {/* Structured Filters */}
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-8">
          <input
            type="text"
            value={supplier}
            onChange={(e) => setSupplier(e.target.value)}
            placeholder="Supplier"
            className="rounded-lg border border-border bg-canvas px-2.5 py-1.5 text-xs text-ink"
          />
          <select
            aria-label="Currency"
            value={currency}
            onChange={(e) => setCurrency(e.target.value)}
            className="rounded-lg border border-border bg-canvas px-2.5 py-1.5 text-xs text-ink"
          >
            <option value="">Currency</option>
            <option value="USD">USD</option>
            <option value="EUR">EUR</option>
            <option value="GBP">GBP</option>
            <option value="CAD">CAD</option>
            <option value="BDT">BDT</option>
            <option value="MYR">MYR</option>
          </select>
          <select
            aria-label="Status"
            value={status}
            onChange={(e) => setStatus(e.target.value)}
            className="rounded-lg border border-border bg-canvas px-2.5 py-1.5 text-xs text-ink"
          >
            <option value="">Status</option>
            <option value="extracted">Extracted</option>
            <option value="needs_review">Needs Review</option>
            <option value="approved">Approved</option>
          </select>
          <select
            aria-label="Issues filter"
            value={hasIssues}
            onChange={(e) => setHasIssues(e.target.value)}
            className="rounded-lg border border-border bg-canvas px-2.5 py-1.5 text-xs text-ink"
          >
            <option value="">Issues: Any</option>
            <option value="true">Flagged only</option>
            <option value="false">Clean only</option>
          </select>
          <input
            type="number"
            step="0.01"
            value={amountMin}
            onChange={(e) => setAmountMin(e.target.value)}
            placeholder="Min amt"
            className="rounded-lg border border-border bg-canvas px-2.5 py-1.5 font-mono text-xs text-ink"
          />
          <input
            type="number"
            step="0.01"
            value={amountMax}
            onChange={(e) => setAmountMax(e.target.value)}
            placeholder="Max amt"
            className="rounded-lg border border-border bg-canvas px-2.5 py-1.5 font-mono text-xs text-ink"
          />
          <input
            type="date"
            aria-label="Date from"
            value={dateFrom}
            onChange={(e) => setDateFrom(e.target.value)}
            className="rounded-lg border border-border bg-canvas px-2 py-1.5 font-mono text-xs text-ink"
          />
          <input
            type="date"
            aria-label="Date to"
            value={dateTo}
            onChange={(e) => setDateTo(e.target.value)}
            className="rounded-lg border border-border bg-canvas px-2 py-1.5 font-mono text-xs text-ink"
          />
        </div>
      </form>

      {error && (
        <div className="rounded-xl border border-red-500/30 bg-red-500/10 p-3.5 text-xs text-red-800 dark:text-red-300">
          {error}
        </div>
      )}

      {/* Results List */}
      <section className="space-y-3">
        <div className="flex items-center justify-between text-xs text-muted">
          <span>
            {data
              ? `${data.total} result(s) in ${data.mode.toUpperCase()} mode`
              : "Enter a query above"}
          </span>
        </div>

        {data && data.items.length === 0 ? (
          <div className="rounded-xl border border-border bg-surface p-8 text-center text-sm text-muted">
            No matching documents found. Try switching to <strong className="text-ink">Semantic</strong> or broadening filters.
          </div>
        ) : (
          <div className="space-y-2.5">
            {data?.items.map((hit) => (
              <div
                key={hit.document_id}
                className="rounded-xl border border-border bg-surface p-4 shadow-sm hover:border-cobalt/50 transition"
              >
                <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="rounded border border-border bg-well px-1.5 py-0.5 font-mono text-[10px] text-muted">
                        {shortMime(hit.detected_mime)}
                      </span>
                      <Link
                        href={`/documents/${hit.document_id}`}
                        className="font-mono text-sm font-semibold text-cobalt hover:underline"
                      >
                        {hit.invoice_number || hit.filename}
                      </Link>
                      <span className={`rounded-full border px-2 py-0.5 font-mono text-[10px] ${statusBadgeClass(hit.status)}`}>
                        {hit.status}
                      </span>
                      <span className="rounded-full border border-border bg-well px-2 py-0.5 font-mono text-[10px] text-muted">
                        score {hit.score.toFixed(4)}
                      </span>
                      {hit.keyword_rank != null && (
                        <span className="rounded-full bg-blue-500/12 px-2 py-0.5 font-mono text-[10px] text-blue-800 dark:text-blue-300">
                          KW #{hit.keyword_rank}
                        </span>
                      )}
                      {hit.semantic_score != null && (
                        <span className="rounded-full bg-emerald-500/12 px-2 py-0.5 font-mono text-[10px] text-emerald-800 dark:text-emerald-300">
                          COS {hit.semantic_score.toFixed(3)}
                        </span>
                      )}
                    </div>
                    <p className="mt-1 text-xs text-ink">
                      {hit.supplier_name || "Unknown supplier"}
                      {hit.customer_name ? ` → ${hit.customer_name}` : ""}
                      {hit.invoice_date ? ` · ${hit.invoice_date}` : ""}
                      {" · "}
                      <span className="text-muted">{hit.filename}</span>
                    </p>
                    <HighlightedSnippet text={hit.snippet} />
                  </div>

                  <div className="flex items-center justify-between sm:flex-col sm:items-end gap-2 shrink-0">
                    <span className="font-mono text-sm font-semibold tabular-nums">
                      {hit.total ? `${hit.currency || ""} ${hit.total}`.trim() : "—"}
                    </span>
                    <Link
                      href={`/documents/${hit.document_id}`}
                      className="rounded-lg bg-cobalt/12 px-3 py-1.5 text-xs font-medium text-cobalt hover:bg-cobalt hover:text-white transition"
                    >
                      Open Proof →
                    </Link>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
