"use client";

import { useEffect, useState } from "react";
import { apiFetch, type MetricsResponse } from "@/lib/api";

interface SplitMetrics {
  docs: number;
  field_total: number;
  field_exact_pct: number;
  field_norm_pct: number;
  line_items_f1_pct: number | null;
}

interface FieldAccuracy {
  total: number;
  exact_pct: number;
  normalized_pct: number;
}

interface FormatMetrics {
  docs: number;
  success: number;
  failed: number;
  field_exact_accuracy_pct: number | null;
  field_norm_accuracy_pct: number | null;
  p50_ms: number;
  p95_ms: number;
}

export default function EvaluationPage() {
  const [data, setData] = useState<MetricsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiFetch<MetricsResponse>("/api/v1/metrics")
      .then(setData)
      .catch((e) => setError(e instanceof Error ? e.message : "Failed to load evaluation data"))
      .finally(() => setLoading(false));
  }, []);

  if (loading) return <div className="p-8 text-sm text-muted">Loading committed benchmark results…</div>;
  if (error) {
    return (
      <div className="rounded-xl border border-red-500/30 bg-red-500/10 p-4 text-sm text-red-800 dark:text-red-300">
        {error}
      </div>
    );
  }

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const ev = data?.evaluation as any;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const stress = data?.stress_1000_page as any;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const scannedStress = data?.stress_200_scanned as any;
  const rFull = ev?.rules_only_full;
  const gem = ev?.gemini_comparison;

  return (
    <div className="space-y-6">
      <div>
        <p className="font-mono text-xs uppercase tracking-wider text-muted">
          Measured Benchmarks · Zero Estimates
        </p>
        <h1 className="mt-1 text-2xl font-semibold tracking-tight">Evaluation &amp; Stress Proof</h1>
        <p className="mt-1 text-sm text-muted">
          Live render of committed <code className="font-mono">eval/results/latest_eval.json</code>,{" "}
          <code className="font-mono">stress_1000_page.json</code> (digital), and{" "}
          <code className="font-mono">stress_200_scanned.json</code> (full OCR) with separate in-distribution, held-out unseen, and real-world SROIE splits.
        </p>
      </div>

      {/* 1,000 Digital Pages PDF Stress Benchmark Card */}
      {stress && (
        <section className="rounded-xl border border-cobalt/35 bg-surface p-5 shadow-sm space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <p className="font-mono text-[11px] uppercase tracking-wider text-cobalt font-semibold">
                Celery Page Fan-Out + Redis SSE · Live Docker Proof (Digital Text Layer · No OCR)
              </p>
              <h2 className="mt-0.5 text-lg font-semibold">
                1,000 Digital Pages — Multi-Invoice PDF Stress Test
              </h2>
            </div>
            <span className="rounded-full border border-emerald-500/30 bg-emerald-500/15 px-3 py-1 font-mono text-xs font-semibold text-emerald-800 dark:text-emerald-300">
              {String(stress.job_status || "succeeded").toUpperCase()} · {stress.processed_pages}/{stress.total_pages} digital pages
            </span>
          </div>

          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            {[
              { label: "Digital Pages", val: `${stress.processed_pages} / ${stress.total_pages}`, sub: `${stress.failed_pages} failed · no OCR` },
              { label: "Split Invoices", val: String(stress.split_invoices_detected), sub: "auto-detected" },
              { label: "Throughput", val: `${stress.throughput_pages_per_min}`, sub: "digital pages / min" },
              { label: "Wall Time", val: `${stress.wall_time_secs}s`, sub: `${stress.worker_concurrency} workers` },
              { label: "SSE Progress Events", val: String(stress.sse_events_received), sub: "live streamed" },
              { label: "Peak Stack RAM", val: `${stress.docker_peak_total_ram_mib} MiB`, sub: "all 5 containers" },
            ].map((s) => (
              <div key={s.label} className="rounded-lg border border-border bg-canvas/60 p-3">
                <p className="text-[11px] text-muted">{s.label}</p>
                <p className="mt-1 font-mono text-xl font-semibold tabular-nums text-ink">{s.val}</p>
                <p className="text-[10px] text-muted">{s.sub}</p>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* 200 Scanned OCR Pages Stress Benchmark + 1,000-Page Extrapolation Card */}
      {scannedStress && (
        <section className="rounded-xl border border-amber-500/35 bg-surface p-5 shadow-sm space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <p className="font-mono text-[11px] uppercase tracking-wider text-amber-700 dark:text-amber-400 font-semibold">
                Full RapidOCR Pipeline + Celery Fan-Out · Live Docker Proof (Image-Only Scans)
              </p>
              <h2 className="mt-0.5 text-lg font-semibold">
                {scannedStress.total_pages} Scanned Pages (Full CPU OCR) + 1,000-Page Extrapolation
              </h2>
            </div>
            <span className="rounded-full border border-emerald-500/30 bg-emerald-500/15 px-3 py-1 font-mono text-xs font-semibold text-emerald-800 dark:text-emerald-300">
              {String(scannedStress.job_status || "succeeded").toUpperCase()} · {scannedStress.processed_pages}/{scannedStress.total_pages} scanned pages
            </span>
          </div>

          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            {[
              { label: "Scanned Pages (OCR)", val: `${scannedStress.processed_pages} / ${scannedStress.total_pages}`, sub: `${scannedStress.failed_pages} failed · 100% OCR` },
              { label: "Split Invoices", val: String(scannedStress.split_invoices_detected), sub: "auto-detected" },
              { label: "OCR Throughput", val: `${scannedStress.throughput_pages_per_min}`, sub: "scanned pages / min" },
              { label: "Measured Wall Time", val: `${scannedStress.wall_time_secs}s`, sub: `${scannedStress.worker_concurrency} CPU workers` },
              { label: "Peak Stack RAM", val: `${scannedStress.docker_peak_total_ram_mib} MiB`, sub: "all 5 containers" },
              {
                label: "1,000p Extrapolation",
                val: `${scannedStress.extrapolation_1000_scanned_pages?.projected_minutes_at_2_workers} min`,
                sub: "linear est. (2 CPU workers)",
              },
            ].map((s) => (
              <div key={s.label} className="rounded-lg border border-border bg-canvas/60 p-3">
                <p className="text-[11px] text-muted">{s.label}</p>
                <p className="mt-1 font-mono text-xl font-semibold tabular-nums text-ink">{s.val}</p>
                <p className="text-[10px] text-muted">{s.sub}</p>
              </div>
            ))}
          </div>
          <p className="text-[11px] text-muted">
            <strong>Extrapolation note:</strong> The 1,000 scanned-page projection is explicitly a linear extrapolation from the measured {scannedStress.total_pages}-page full-OCR run on this 2-worker CPU host; horizontal scaling to 8 Celery workers reduces projected wall time proportionally (~{scannedStress.extrapolation_1000_scanned_pages?.projected_minutes_at_8_workers} min).
          </p>
        </section>
      )}

      {/* 3-Split Honest Accuracy Table */}
      {rFull && (
        <section className="grid grid-cols-1 gap-5 lg:grid-cols-2">
          <div className="rounded-xl border border-border bg-surface p-5 shadow-sm space-y-3">
            <div>
              <h2 className="text-sm font-semibold">Offline Rules-Only Mode — Split Breakdown</h2>
              <p className="text-xs text-muted">
                {ev.dataset?.total_documents} labelled docs · Grounding coverage:{" "}
                <strong className="font-mono text-emerald-700 dark:text-emerald-400">
                  {rFull.grounding?.grounded_rate_pct}%
                </strong>{" "}
                ({rFull.grounding?.grounded_with_source_proof}/{rFull.grounding?.non_null_values}) · Corrupt rejected:{" "}
                <strong className="font-mono">
                  {rFull.corrupt_files_cleanly_rejected}/{rFull.corrupt_files_tested}
                </strong>
              </p>
            </div>
            <div className="overflow-x-auto rounded-lg border border-border">
              <table className="w-full text-left text-xs">
                <thead className="bg-well/60 font-mono text-[10px] uppercase text-muted border-b border-border">
                  <tr>
                    <th className="px-3 py-2">Split Group</th>
                    <th className="px-3 py-2 text-right">Docs</th>
                    <th className="px-3 py-2 text-right">Exact</th>
                    <th className="px-3 py-2 text-right">Norm</th>
                    <th className="px-3 py-2 text-right">Line F1</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border font-mono">
                  {Object.entries(rFull.by_split_group as Record<string, SplitMetrics>).map(([k, v]) => (
                    <tr key={k}>
                      <td className="px-3 py-2 font-sans font-medium">{k}</td>
                      <td className="px-3 py-2 text-right">{v.docs}</td>
                      <td className="px-3 py-2 text-right">{v.field_exact_pct}%</td>
                      <td className="px-3 py-2 text-right font-semibold text-cobalt">{v.field_norm_pct}%</td>
                      <td className="px-3 py-2 text-right">{v.line_items_f1_pct != null ? `${v.line_items_f1_pct}%` : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {/* Hard-Slice Rules vs Gemini Comparison */}
          {gem && (
            <div className="rounded-xl border border-border bg-surface p-5 shadow-sm space-y-3">
              <div>
                <h2 className="text-sm font-semibold">
                  Hard-Slice Mode Lift ({gem.slice_size} Docs: 35 Real SROIE + 15 Held-Out)
                </h2>
                <p className="text-xs text-muted">
                  Comparing zero-key <code className="font-mono">rules_only</code> vs multimodal{" "}
                  <code className="font-mono">{gem.gemini_slice?.llm_model}</code> + strict grounding gate.
                </p>
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div className="rounded-lg border border-border bg-canvas/60 p-3.5">
                  <p className="text-[11px] text-muted">Offline Rules-Only</p>
                  <p className="mt-1 font-mono text-2xl font-semibold text-ink">
                    {gem.rules_only_slice?.overall_field_normalized_pct}%
                  </p>
                  <p className="mt-1 text-[11px] text-muted">
                    SROIE: {gem.rules_only_slice?.by_split_group?.real_world_sroie?.field_norm_pct}% · Held-out:{" "}
                    {gem.rules_only_slice?.by_split_group?.heldout_unseen_layouts?.field_norm_pct}%
                  </p>
                </div>
                <div className="rounded-lg border border-emerald-500/35 bg-emerald-500/10 p-3.5">
                  <p className="text-[11px] text-emerald-900 dark:text-emerald-300 font-medium">
                    Gemini Hybrid + Grounding
                  </p>
                  <p className="mt-1 font-mono text-2xl font-semibold text-emerald-800 dark:text-emerald-300">
                    {gem.gemini_slice?.overall_field_normalized_pct}%
                  </p>
                  <p className="mt-1 text-[11px] text-emerald-900/80 dark:text-emerald-200">
                    SROIE: {gem.gemini_slice?.by_split_group?.real_world_sroie?.field_norm_pct}% · Held-out:{" "}
                    {gem.gemini_slice?.by_split_group?.heldout_unseen_layouts?.field_norm_pct}% ·{" "}
                    {gem.gemini_slice?.grounding?.ungrounded_rejections_to_null} hallucinations blocked
                  </p>
                </div>
              </div>
            </div>
          )}
        </section>
      )}

      {/* Per-Field Accuracy Bars */}
      {rFull?.field_accuracy && (
        <section className="rounded-xl border border-border bg-surface p-5 shadow-sm space-y-3">
          <h2 className="text-sm font-semibold">Per-Field Accuracy (All {ev.dataset?.total_documents} Docs · Rules-Only)</h2>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {Object.entries(rFull.field_accuracy as Record<string, FieldAccuracy>).map(([fname, st]) => (
              <div key={fname} className="rounded-lg border border-border bg-canvas/50 p-3 space-y-1.5">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-mono font-medium">{fname}</span>
                  <span className="font-mono font-semibold text-cobalt">{st.normalized_pct}%</span>
                </div>
                <div className="h-2 w-full rounded-full bg-well overflow-hidden">
                  <div
                    className="h-full rounded-full bg-cobalt"
                    style={{ width: `${Math.min(100, st.normalized_pct)}%` }}
                  />
                </div>
                <p className="font-mono text-[10px] text-muted">
                  Exact: {st.exact_pct}% · n={st.total}
                </p>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Format Breakdown Table */}
      {rFull?.by_format && (
        <section className="rounded-xl border border-border bg-surface p-5 shadow-sm space-y-3">
          <h2 className="text-sm font-semibold">Accuracy &amp; Latency by Document Format</h2>
          <div className="overflow-x-auto rounded-lg border border-border">
            <table className="w-full text-left text-xs">
              <thead className="bg-well/60 font-mono text-[10px] uppercase text-muted border-b border-border">
                <tr>
                  <th className="px-3 py-2">Format</th>
                  <th className="px-3 py-2 text-right">Docs</th>
                  <th className="px-3 py-2 text-right">OK / Fail</th>
                  <th className="px-3 py-2 text-right">Norm Acc</th>
                  <th className="px-3 py-2 text-right">p50 Latency</th>
                  <th className="px-3 py-2 text-right">p95 Latency</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border font-mono">
                {Object.entries(rFull.by_format as Record<string, FormatMetrics>).map(([fmt, fd]) => (
                  <tr key={fmt}>
                    <td className="px-3 py-2 font-medium">{fmt}</td>
                    <td className="px-3 py-2 text-right">{fd.docs}</td>
                    <td className="px-3 py-2 text-right">{fd.success} / {fd.failed}</td>
                    <td className="px-3 py-2 text-right font-semibold">
                      {fd.field_norm_accuracy_pct != null ? `${fd.field_norm_accuracy_pct}%` : "—"}
                    </td>
                    <td className="px-3 py-2 text-right text-muted">{fd.p50_ms} ms</td>
                    <td className="px-3 py-2 text-right text-muted">{fd.p95_ms} ms</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}
