"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import {
  apiFetch,
  PROXY_BASE,
  reconciliationExportUrl,
  shortMime,
  type DocumentSummary,
  type ReconciliationDetail,
  type ReconciliationListItem,
} from "@/lib/api";

function matchBadge(status: string): string {
  switch (status) {
    case "matched":
      return "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300 border-emerald-500/30";
    case "mismatched":
      return "bg-red-500/15 text-red-800 dark:text-red-300 border-red-500/30";
    default:
      return "bg-amber-500/15 text-amber-800 dark:text-amber-300 border-amber-500/30";
  }
}

export default function ReconcilePage() {
  const [runs, setRuns] = useState<ReconciliationListItem[]>([]);
  const [activeRun, setActiveRun] = useState<ReconciliationDetail | null>(null);
  const [allDocs, setAllDocs] = useState<DocumentSummary[]>([]);
  const [filterStatus, setFilterStatus] = useState<string>("all");

  // New run wizard state
  const [wizardTab, setWizardTab] = useState<"upload" | "existing">("upload");
  const [runName, setRunName] = useState("Vendor PDFs vs ERP Ledger");
  const [labelA, setLabelA] = useState("Source A (PDFs)");
  const [labelB, setLabelB] = useState("Source B (Excel / CSV)");
  const [filesA, setFilesA] = useState<File[]>([]);
  const [filesB, setFilesB] = useState<File[]>([]);
  const [selectedA, setSelectedA] = useState<string[]>([]);
  const [selectedB, setSelectedB] = useState<string[]>([]);

  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadRunsAndDocs = useCallback(async (selectId?: string) => {
    try {
      const [rList, docsResp] = await Promise.all([
        apiFetch<{ items: ReconciliationListItem[] }>("/api/v1/reconciliations"),
        apiFetch<{ items: DocumentSummary[] }>("/api/v1/documents?limit=50"),
      ]);
      setRuns(rList.items);
      setAllDocs(docsResp.items.filter((d) => d.status !== "failed"));
      const targetId = selectId || rList.items[0]?.id;
      if (targetId) {
        const detail = await apiFetch<ReconciliationDetail>(
          `/api/v1/reconciliations/${encodeURIComponent(targetId)}`
        );
        setActiveRun(detail);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load reconciliations");
    }
  }, []);

  useEffect(() => {
    void loadRunsAndDocs();
  }, [loadRunsAndDocs]);

  async function selectRun(id: string) {
    try {
      const detail = await apiFetch<ReconciliationDetail>(
        `/api/v1/reconciliations/${encodeURIComponent(id)}`
      );
      setActiveRun(detail);
      setFilterStatus("all");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load run");
    }
  }

  async function handleRunUploadReconcile() {
    if (filesA.length === 0 || filesB.length === 0) {
      setError("Select at least one file for both Source A and Source B.");
      return;
    }
    setRunning(true);
    setError(null);
    try {
      const fd = new FormData();
      fd.append("name", runName);
      fd.append("source_a_label", labelA);
      fd.append("source_b_label", labelB);
      filesA.forEach((f) => fd.append("files_a", f));
      filesB.forEach((f) => fd.append("files_b", f));

      const res = await fetch(`${PROXY_BASE}/api/v1/reconciliations/upload`, {
        method: "POST",
        body: fd,
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `Reconciliation failed (HTTP ${res.status})`);
      }
      const created = (await res.json()) as ReconciliationDetail;
      setFilesA([]);
      setFilesB([]);
      await loadRunsAndDocs(created.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Reconciliation failed");
    } finally {
      setRunning(false);
    }
  }

  async function handleRunExistingReconcile() {
    if (selectedA.length === 0 || selectedB.length === 0) {
      setError("Pick at least one document in Source A and one in Source B.");
      return;
    }
    setRunning(true);
    setError(null);
    try {
      const created = await apiFetch<ReconciliationDetail>("/api/v1/reconciliations", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: runName,
          source_a_label: labelA,
          source_b_label: labelB,
          source_a_doc_ids: selectedA,
          source_b_doc_ids: selectedB,
        }),
      });
      await loadRunsAndDocs(created.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Reconciliation failed");
    } finally {
      setRunning(false);
    }
  }

  const visibleItems = activeRun
    ? activeRun.items.filter((i) => filterStatus === "all" || i.match_status === filterStatus)
    : [];

  return (
    <div className="space-y-6">
      <div>
        <p className="font-mono text-xs uppercase tracking-wider text-muted">
          Cross-Document Verification
        </p>
        <h1 className="mt-1 text-2xl font-semibold tracking-tight">
          Reconciliation (PDF ↔ PDF · PDF ↔ Excel · PDF ↔ CSV)
        </h1>
        <p className="mt-1 text-sm text-muted">
          2-stage exact invoice-number + fuzzy supplier/amount/date matching with side-by-side discrepancy deltas and 1-click CSV/XLSX exports.
        </p>
      </div>

      {/* Create Reconciliation Wizard */}
      <section className="rounded-xl border border-border bg-surface p-4 sm:p-5 shadow-sm space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold">Launch New Reconciliation Run</h2>
          <div className="inline-flex rounded-lg border border-border bg-well p-1 text-xs">
            <button
              type="button"
              onClick={() => setWizardTab("upload")}
              className={`rounded-md px-3 py-1 font-medium ${
                wizardTab === "upload" ? "bg-surface text-cobalt shadow-sm" : "text-muted"
              }`}
            >
              Upload Two Batches
            </button>
            <button
              type="button"
              onClick={() => setWizardTab("existing")}
              className={`rounded-md px-3 py-1 font-medium ${
                wizardTab === "existing" ? "bg-surface text-cobalt shadow-sm" : "text-muted"
              }`}
            >
              Compare Existing Docs
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <input
            type="text"
            value={runName}
            onChange={(e) => setRunName(e.target.value)}
            placeholder="Run name"
            className="rounded-lg border border-border bg-canvas px-3 py-2 text-xs text-ink"
          />
          <input
            type="text"
            value={labelA}
            onChange={(e) => setLabelA(e.target.value)}
            placeholder="Source A label"
            className="rounded-lg border border-border bg-canvas px-3 py-2 text-xs text-ink"
          />
          <input
            type="text"
            value={labelB}
            onChange={(e) => setLabelB(e.target.value)}
            placeholder="Source B label"
            className="rounded-lg border border-border bg-canvas px-3 py-2 text-xs text-ink"
          />
        </div>

        {wizardTab === "upload" ? (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <div className="rounded-xl border border-dashed border-border bg-canvas/50 p-3.5 space-y-2">
              <p className="text-xs font-semibold text-ink">{labelA}</p>
              <input
                type="file"
                multiple
                accept=".pdf,.png,.jpg,.jpeg,.tiff,.xlsx,.xls,.csv"
                onChange={(e) => setFilesA(Array.from(e.target.files || []))}
                className="block w-full text-xs text-muted file:mr-3 file:rounded-md file:border-0 file:bg-cobalt/12 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-cobalt"
              />
              {filesA.length > 0 && (
                <p className="font-mono text-[11px] text-muted">{filesA.length} file(s) staged</p>
              )}
            </div>

            <div className="rounded-xl border border-dashed border-border bg-canvas/50 p-3.5 space-y-2">
              <p className="text-xs font-semibold text-ink">{labelB}</p>
              <input
                type="file"
                multiple
                accept=".pdf,.png,.jpg,.jpeg,.tiff,.xlsx,.xls,.csv"
                onChange={(e) => setFilesB(Array.from(e.target.files || []))}
                className="block w-full text-xs text-muted file:mr-3 file:rounded-md file:border-0 file:bg-cobalt/12 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-cobalt"
              />
              {filesB.length > 0 && (
                <p className="font-mono text-[11px] text-muted">{filesB.length} file(s) staged</p>
              )}
            </div>
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {[
              { title: `${labelA} (${selectedA.length} selected)`, list: selectedA, setList: setSelectedA },
              { title: `${labelB} (${selectedB.length} selected)`, list: selectedB, setList: setSelectedB },
            ].map((pane) => (
              <div key={pane.title} className="rounded-xl border border-border bg-canvas/50 p-3 space-y-2">
                <p className="text-xs font-semibold text-ink">{pane.title}</p>
                <div className="max-h-44 overflow-y-auto divide-y divide-border rounded border border-border bg-surface">
                  {allDocs.slice(0, 25).map((d) => {
                    const checked = pane.list.includes(d.id);
                    return (
                      <label key={d.id} className="flex items-center gap-2 px-2.5 py-1.5 text-xs cursor-pointer hover:bg-well/40">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) => {
                            if (e.target.checked) pane.setList([...pane.list, d.id]);
                            else pane.setList(pane.list.filter((id) => id !== d.id));
                          }}
                        />
                        <span className="font-mono text-[10px] text-muted">{shortMime(d.detected_mime)}</span>
                        <span className="font-mono font-medium truncate">{d.invoice_number || d.filename}</span>
                        <span className="ml-auto font-mono text-muted shrink-0">
                          {d.total ? `${d.currency || ""} ${d.total}` : ""}
                        </span>
                      </label>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        )}

        {error && (
          <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-800 dark:text-red-300">
            {error}
          </div>
        )}

        <button
          type="button"
          disabled={running}
          onClick={() =>
            void (wizardTab === "upload" ? handleRunUploadReconcile() : handleRunExistingReconcile())
          }
          className="rounded-lg bg-cobalt px-4 py-2 text-xs font-semibold text-white shadow-sm hover:opacity-95 disabled:opacity-50"
        >
          {running ? "Reconciling…" : "Run Reconciliation"}
        </button>
      </section>

      {/* Past Runs Selector */}
      {runs.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-mono text-[11px] uppercase text-muted">Saved Runs:</span>
          {runs.map((r) => (
            <button
              key={r.id}
              type="button"
              onClick={() => void selectRun(r.id)}
              className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition ${
                activeRun?.id === r.id
                  ? "border-cobalt bg-cobalt/12 text-cobalt"
                  : "border-border bg-surface text-ink hover:bg-well"
              }`}
            >
              {r.name} ({r.summary.matched}✓ / {r.summary.mismatched}Δ)
            </button>
          ))}
        </div>
      )}

      {/* Active Run Summary + Diff Table + Exports */}
      {activeRun && (
        <section className="space-y-4">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <h2 className="text-lg font-semibold">{activeRun.name}</h2>
              <p className="text-xs text-muted">
                {activeRun.source_a_label} ({activeRun.summary.source_a_count} docs) ↔{" "}
                {activeRun.source_b_label} ({activeRun.summary.source_b_count} docs) · Total |Delta|:{" "}
                <strong className="font-mono text-ink">{activeRun.summary.total_absolute_delta}</strong>
              </p>
            </div>
            <div className="flex items-center gap-2">
              <a
                href={reconciliationExportUrl(activeRun.id, "csv")}
                className="rounded-lg border border-border bg-surface px-3 py-1.5 text-xs font-medium text-ink hover:bg-well"
              >
                ↓ Export CSV
              </a>
              <a
                href={reconciliationExportUrl(activeRun.id, "xlsx")}
                className="rounded-lg bg-cobalt px-3 py-1.5 text-xs font-medium text-white hover:opacity-95"
              >
                ↓ Export XLSX
              </a>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            {[
              { key: "matched", label: "Matched", count: activeRun.summary.matched, tone: "text-emerald-700 dark:text-emerald-400" },
              { key: "mismatched", label: "Mismatched", count: activeRun.summary.mismatched, tone: "text-red-700 dark:text-red-400" },
              { key: "missing_in_a", label: `Missing in ${activeRun.source_a_label}`, count: activeRun.summary.missing_in_a, tone: "text-amber-700 dark:text-amber-400" },
              { key: "missing_in_b", label: `Missing in ${activeRun.source_b_label}`, count: activeRun.summary.missing_in_b, tone: "text-amber-700 dark:text-amber-400" },
            ].map((card) => (
              <button
                key={card.key}
                type="button"
                onClick={() => setFilterStatus(filterStatus === card.key ? "all" : card.key)}
                className={`text-left rounded-xl border p-3.5 transition ${
                  filterStatus === card.key
                    ? "border-cobalt bg-cobalt/8"
                    : "border-border bg-surface hover:bg-well/40"
                }`}
              >
                <p className="text-[11px] font-medium text-muted truncate">{card.label}</p>
                <p className={`mt-1 font-mono text-2xl font-semibold tabular-nums ${card.tone}`}>
                  {card.count}
                </p>
              </button>
            ))}
          </div>

          {/* Side-by-Side Comparison Cards / Table */}
          <div className="rounded-xl border border-border bg-surface shadow-sm divide-y divide-border overflow-hidden">
            {visibleItems.map((it) => {
              const diffEntries = Object.entries(it.field_diffs || {});
              return (
                <div key={it.id} className="p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className={`rounded-full border px-2.5 py-0.5 font-mono text-[10px] font-semibold uppercase ${matchBadge(it.match_status)}`}>
                        {it.match_status.replaceAll("_", " ")}
                      </span>
                      <span className="font-mono text-[11px] text-muted">
                        {it.match_method}
                        {it.match_score != null ? ` (${Math.round(it.match_score * 100)}%)` : ""}
                      </span>
                    </div>
                  </div>

                  <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                    {/* Source A */}
                    <div className="rounded-lg border border-border bg-canvas/60 p-3 text-xs space-y-1">
                      <p className="font-mono text-[10px] uppercase text-muted">{activeRun.source_a_label}</p>
                      {it.doc_a ? (
                        <>
                          <div className="flex items-center justify-between gap-2">
                            <Link
                              href={`/documents/${it.doc_a.document_id}`}
                              className="font-mono font-semibold text-cobalt hover:underline"
                            >
                              {it.doc_a.invoice_number || it.doc_a.filename}
                            </Link>
                            <span className="font-mono font-semibold">
                              {it.doc_a.currency} {it.doc_a.total}
                            </span>
                          </div>
                          <p className="text-muted">
                            {it.doc_a.supplier_name} · {it.doc_a.invoice_date} · {it.doc_a.filename}
                          </p>
                        </>
                      ) : (
                        <p className="italic text-amber-700 dark:text-amber-400">Not found in {activeRun.source_a_label}</p>
                      )}
                    </div>

                    {/* Source B */}
                    <div className="rounded-lg border border-border bg-canvas/60 p-3 text-xs space-y-1">
                      <p className="font-mono text-[10px] uppercase text-muted">{activeRun.source_b_label}</p>
                      {it.doc_b ? (
                        <>
                          <div className="flex items-center justify-between gap-2">
                            <Link
                              href={`/documents/${it.doc_b.document_id}`}
                              className="font-mono font-semibold text-cobalt hover:underline"
                            >
                              {it.doc_b.invoice_number || it.doc_b.filename}
                            </Link>
                            <span className="font-mono font-semibold">
                              {it.doc_b.currency} {it.doc_b.total}
                            </span>
                          </div>
                          <p className="text-muted">
                            {it.doc_b.supplier_name} · {it.doc_b.invoice_date} · {it.doc_b.filename}
                          </p>
                        </>
                      ) : (
                        <p className="italic text-amber-700 dark:text-amber-400">Not found in {activeRun.source_b_label}</p>
                      )}
                    </div>
                  </div>

                  {/* Field-Level Discrepancy Diff Pills */}
                  {diffEntries.length > 0 && (
                    <div className="flex flex-wrap gap-2">
                      {diffEntries.map(([field, d]) => (
                        <div
                          key={field}
                          className="rounded-lg border border-red-500/30 bg-red-500/10 px-2.5 py-1 font-mono text-[11px] text-red-900 dark:text-red-200"
                        >
                          <strong>{field}:</strong> {d.a ?? "null"} → {d.b ?? "null"}
                          {d.delta ? ` (Δ ${d.delta})` : ""}
                          {d.delta_days != null ? ` (${d.delta_days > 0 ? "+" : ""}${d.delta_days}d)` : ""}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      )}
    </div>
  );
}
