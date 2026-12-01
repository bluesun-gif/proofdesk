"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { jobEventsUrl, PROXY_BASE, statusBadgeClass } from "@/lib/api";

interface UploadResultItem {
  filename: string;
  file_id?: string;
  job_id?: string;
  document_ids?: string[];
  total_pages?: number;
  chunks?: number;
  status: string;
  failure_reason?: string | null;
  idempotent_reuse?: boolean;
  async_fanout?: boolean;
  queued?: boolean;
}

interface LiveJobProgress {
  job_id: string;
  filename: string;
  status: string;
  processed_pages: number;
  total_pages: number;
  failed_pages: number;
  pct: number;
  message: string;
  first_document_id?: string | null;
  invoice_count?: number;
  done: boolean;
  logs: string[];
}

const SUPPORTED_FORMATS = ["PDF (Digital & Scanned)", "JPG / JPEG", "PNG", "Multi-Frame TIFF", "XLSX (Multi-Sheet)", "XLS", "CSV"];

export default function UploadPage() {
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [dragActive, setDragActive] = useState(false);
  const [forceRulesOnly, setForceRulesOnly] = useState(false);
  const [asyncMode, setAsyncMode] = useState(false);
  const [allowDuplicate, setAllowDuplicate] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [results, setResults] = useState<UploadResultItem[]>([]);
  const [liveJobs, setLiveJobs] = useState<Record<string, LiveJobProgress>>({});
  const sourcesRef = useRef<EventSource[]>([]);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    return () => {
      sourcesRef.current.forEach((es) => es.close());
      sourcesRef.current = [];
    };
  }, []);

  function addFiles(list: FileList | File[]) {
    const incoming = Array.from(list);
    setSelectedFiles((prev) => [...prev, ...incoming]);
  }

  function removeFile(idx: number) {
    setSelectedFiles((prev) => prev.filter((_, i) => i !== idx));
  }

  function subscribeJobSSE(jobId: string, filename: string, totalPages: number) {
    setLiveJobs((prev) => ({
      ...prev,
      [jobId]: {
        job_id: jobId,
        filename,
        status: "running",
        processed_pages: 0,
        total_pages: totalPages,
        failed_pages: 0,
        pct: 0,
        message: "Connected to SSE progress stream…",
        done: false,
        logs: [],
      },
    }));

    const es = new EventSource(jobEventsUrl(jobId));
    sourcesRef.current.push(es);

    const handlePayload = (raw: string, isDoneEvent: boolean) => {
      try {
        const d = JSON.parse(raw);
        setLiveJobs((prev) => {
          const cur = prev[jobId];
          if (!cur) return prev;
          const nextLogs = d.message ? [...cur.logs.slice(-7), String(d.message)] : cur.logs;
          return {
            ...prev,
            [jobId]: {
              ...cur,
              status: d.status || cur.status,
              processed_pages: d.processed_pages ?? cur.processed_pages,
              total_pages: d.total_pages ?? cur.total_pages,
              failed_pages: d.failed_pages ?? cur.failed_pages,
              pct: d.pct ?? cur.pct,
              message: d.message || cur.message,
              first_document_id: d.first_document_id || d.document_id || cur.first_document_id,
              invoice_count: d.invoice_count ?? cur.invoice_count,
              done: Boolean(d.done) || isDoneEvent,
              logs: nextLogs,
            },
          };
        });
        if (d.done || isDoneEvent) {
          const docIds: string[] = Array.isArray(d.document_ids)
            ? d.document_ids
            : d.first_document_id || d.document_id
              ? [String(d.first_document_id || d.document_id)]
              : [];
          setResults((prev) =>
            prev.map((item) =>
              item.job_id === jobId
                ? {
                    ...item,
                    status: d.status || "succeeded",
                    document_ids: docIds.length > 0 ? docIds : item.document_ids,
                    failure_reason: d.error_message || item.failure_reason,
                    queued: false,
                  }
                : item
            )
          );
          es.close();
        }
      } catch {
        // ignore malformed frame
      }
    };

    es.addEventListener("snapshot", (ev) => handlePayload((ev as MessageEvent).data, false));
    es.addEventListener("progress", (ev) => handlePayload((ev as MessageEvent).data, false));
    es.addEventListener("done", (ev) => handlePayload((ev as MessageEvent).data, true));
    es.onerror = () => {
      es.close();
    };
  }

  async function handleUpload() {
    if (selectedFiles.length === 0) return;
    setUploading(true);
    setError(null);
    try {
      const fd = new FormData();
      for (const f of selectedFiles) {
        fd.append("files", f);
      }
      const qs = new URLSearchParams({
        force_rules_only: String(forceRulesOnly),
        async_mode: String(asyncMode),
        allow_duplicate: String(allowDuplicate),
      });
      const res = await fetch(`${PROXY_BASE}/api/v1/documents?${qs.toString()}`, {
        method: "POST",
        body: fd,
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `Upload failed (HTTP ${res.status})`);
      }
      const data = (await res.json()) as { count: number; job_ids?: string[]; results: UploadResultItem[] };
      setResults((prev) => [...data.results, ...prev]);
      setSelectedFiles([]);

      for (const item of data.results) {
        const shouldTrackSSE =
          Boolean(item.job_id) &&
          (item.queued || item.async_fanout || item.status === "queued" || item.status === "running");
        if (shouldTrackSSE && item.job_id) {
          subscribeJobSSE(item.job_id, item.filename, item.total_pages || 1);
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setUploading(false);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="font-mono text-xs uppercase tracking-wider text-muted">Document Ingestion</p>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight">Upload &amp; Process</h1>
          <p className="mt-1 text-sm text-muted">
            Drop invoices, receipts, multi-invoice PDFs, or Excel/CSV ledgers. Every upload returns <code className="font-mono">202 Accepted</code> immediately, queues to Celery workers, and streams live SSE progress (large PDFs auto fan-out by page chunk).
          </p>
        </div>
        <Link
          href="/documents"
          className="self-start sm:self-auto rounded-lg border border-border bg-surface px-3.5 py-2 text-sm font-medium text-ink hover:bg-well transition"
        >
          Go to Documents Queue →
        </Link>
      </div>

      {/* Dropzone */}
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragActive(true);
        }}
        onDragLeave={() => setDragActive(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragActive(false);
          if (e.dataTransfer.files.length > 0) addFiles(e.dataTransfer.files);
        }}
        className={`rounded-2xl border-2 border-dashed p-6 sm:p-10 text-center transition ${
          dragActive
            ? "border-cobalt bg-cobalt/8"
            : "border-border bg-surface hover:border-cobalt/50"
        }`}
      >
        <input
          ref={inputRef}
          type="file"
          multiple
          accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.xlsx,.xls,.csv"
          onChange={(e) => {
            if (e.target.files) addFiles(e.target.files);
            e.target.value = "";
          }}
          className="hidden"
        />
        <p className="text-base font-semibold text-ink">
          Drag &amp; drop financial documents here
        </p>
        <p className="mt-1 text-xs text-muted">
          Magic-byte verified · SHA-256 idempotent · Cached-value spreadsheet reads (no macro execution)
        </p>
        <button
          type="button"
          onClick={() => inputRef.current?.click()}
          className="mt-4 rounded-lg bg-cobalt px-4 py-2 text-sm font-medium text-white shadow-sm hover:opacity-95 transition"
        >
          Select Files
        </button>

        <div className="mt-5 flex flex-wrap items-center justify-center gap-1.5">
          {SUPPORTED_FORMATS.map((fmt) => (
            <span
              key={fmt}
              className="rounded-full border border-border bg-well px-2.5 py-0.5 font-mono text-[11px] text-muted"
            >
              {fmt}
            </span>
          ))}
        </div>
      </div>

      {/* Options + Selected Queue */}
      <div className="rounded-xl border border-border bg-surface p-4 sm:p-5 shadow-sm space-y-4">
        <div className="flex flex-wrap items-center gap-4 text-xs">
          <label className="inline-flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={forceRulesOnly}
              onChange={(e) => setForceRulesOnly(e.target.checked)}
              className="rounded border-border text-cobalt focus:ring-cobalt"
            />
            <span>Force offline <code className="font-mono">rules_only</code> mode</span>
          </label>
          <label className="inline-flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={asyncMode}
              onChange={(e) => setAsyncMode(e.target.checked)}
              className="rounded border-border text-cobalt focus:ring-cobalt"
            />
            <span>Force multi-chunk PDF page fan-out even for small PDFs (auto for 12+ page PDFs)</span>
          </label>
          <label className="inline-flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={allowDuplicate}
              onChange={(e) => setAllowDuplicate(e.target.checked)}
              className="rounded border-border text-cobalt focus:ring-cobalt"
            />
            <span>Allow duplicate file re-ingestion</span>
          </label>
        </div>

        {selectedFiles.length > 0 && (
          <div className="space-y-2 border-t border-border pt-3">
            <div className="flex items-center justify-between">
              <p className="text-xs font-semibold text-ink">
                Staged Files ({selectedFiles.length})
              </p>
              <button
                type="button"
                onClick={() => setSelectedFiles([])}
                className="text-xs text-muted hover:text-ink"
              >
                Clear all
              </button>
            </div>
            <ul className="divide-y divide-border rounded-lg border border-border bg-well/30">
              {selectedFiles.map((f, idx) => (
                <li key={`${f.name}-${idx}`} className="flex items-center justify-between px-3 py-2 text-xs">
                  <span className="font-mono truncate pr-2">{f.name}</span>
                  <div className="flex items-center gap-3 shrink-0">
                    <span className="font-mono text-muted">
                      {(f.size / 1024).toFixed(1)} KB
                    </span>
                    <button
                      type="button"
                      onClick={() => removeFile(idx)}
                      className="text-red-600 dark:text-red-400 hover:underline"
                    >
                      Remove
                    </button>
                  </div>
                </li>
              ))}
            </ul>
            <button
              type="button"
              disabled={uploading}
              onClick={() => void handleUpload()}
              className="w-full sm:w-auto rounded-lg bg-cobalt px-5 py-2.5 text-sm font-medium text-white shadow-sm hover:opacity-95 disabled:opacity-50 transition"
            >
              {uploading ? "Uploading & Processing…" : `Process ${selectedFiles.length} File${selectedFiles.length === 1 ? "" : "s"}`}
            </button>
          </div>
        )}

        {error && (
          <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3.5 py-2.5 text-xs text-red-800 dark:text-red-300">
            {error}
          </div>
        )}
      </div>

      {/* Live SSE Background Worker Progress Cards */}
      {Object.values(liveJobs).length > 0 && (
        <section className="space-y-3">
          <h2 className="text-sm font-semibold">Live Background Worker Progress (SSE)</h2>
          {Object.values(liveJobs).map((job) => (
            <div key={job.job_id} className="rounded-xl border border-border bg-surface p-4 shadow-sm space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <p className="font-mono text-xs font-semibold text-ink">{job.filename}</p>
                  <p className="text-xs text-muted">{job.message}</p>
                </div>
                <span className={`rounded-full border px-2.5 py-0.5 font-mono text-[11px] font-medium ${statusBadgeClass(job.status)}`}>
                  {job.status} · {job.processed_pages}/{job.total_pages} pages ({job.pct}%)
                </span>
              </div>
              <div className="h-2.5 w-full overflow-hidden rounded-full bg-well">
                <div
                  className="h-full rounded-full bg-cobalt transition-all duration-300"
                  style={{ width: `${Math.min(100, Math.max(2, job.pct))}%` }}
                />
              </div>
              {job.logs.length > 0 && (
                <div className="rounded-lg border border-border bg-well/40 p-2.5 font-mono text-[11px] text-muted space-y-0.5 max-h-32 overflow-y-auto">
                  {job.logs.map((ln, i) => (
                    <div key={i}>{ln}</div>
                  ))}
                </div>
              )}
              {job.done && job.first_document_id && (
                <div className="flex items-center gap-3">
                  <Link
                    href={`/documents/${job.first_document_id}`}
                    className="rounded-lg bg-cobalt px-3 py-1.5 text-xs font-medium text-white"
                  >
                    Open First Split Invoice →
                  </Link>
                  <Link href="/documents" className="text-xs font-medium text-cobalt hover:underline">
                    View all {job.invoice_count || ""} extracted documents
                  </Link>
                </div>
              )}
            </div>
          ))}
        </section>
      )}

      {/* Synchronous Processing Results */}
      {results.length > 0 && (
        <section className="rounded-xl border border-border bg-surface shadow-sm overflow-hidden">
          <div className="border-b border-border px-4 py-3 sm:px-5">
            <h2 className="text-sm font-semibold">Ingestion Results ({results.length})</h2>
          </div>
          <div className="divide-y divide-border">
            {results.map((r, i) => (
              <div
                key={`${r.filename}-${r.job_id || i}`}
                className="flex flex-col gap-2 px-4 py-3 sm:px-5 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="font-mono text-xs font-semibold text-ink">{r.filename}</span>
                    <span className={`rounded-full border px-2 py-0.5 font-mono text-[10px] font-medium ${statusBadgeClass(r.status)}`}>
                      {r.status}
                    </span>
                    {r.idempotent_reuse && (
                      <span className="rounded-full border border-border bg-well px-2 py-0.5 font-mono text-[10px] text-muted">
                        SHA-256 reused
                      </span>
                    )}
                    {r.async_fanout && (
                      <span className="rounded-full border border-cobalt/30 bg-cobalt/10 px-2 py-0.5 font-mono text-[10px] text-cobalt">
                        Celery fan-out ({r.chunks} chunks)
                      </span>
                    )}
                  </div>
                  {r.failure_reason && (
                    <p className="mt-1 text-xs text-red-700 dark:text-red-400">
                      Failure reason: {r.failure_reason}
                    </p>
                  )}
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  {r.document_ids && r.document_ids.length > 0 && r.status !== "failed" && (
                    <Link
                      href={`/documents/${r.document_ids[0]}`}
                      className="rounded-lg bg-cobalt px-3 py-1.5 text-xs font-medium text-white hover:opacity-95"
                    >
                      Open Review Workspace →
                    </Link>
                  )}
                </div>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
