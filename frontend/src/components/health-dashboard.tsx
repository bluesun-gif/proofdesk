"use client";

import { useCallback, useEffect, useState } from "react";

interface ServiceHealth {
  status: string;
  detail: string | null;
}

interface HealthPayload {
  service: string;
  version: string;
  status: string;
  timestamp: string;
  extraction_mode: string;
  extraction_mode_label: string;
  llm_model: string | null;
  services: Record<string, ServiceHealth>;
  queues: string[];
}

const SERVICE_LABELS: Record<string, string> = {
  api: "FastAPI Backend",
  database: "Database & pgvector",
  redis: "Redis Broker",
  worker: "Celery Workers",
};

function badgeClasses(status: string): string {
  if (status === "ok") {
    return "bg-emerald-100 text-emerald-800 border-emerald-200 dark:bg-emerald-950/60 dark:text-emerald-300 dark:border-emerald-800/60";
  }
  if (status === "degraded") {
    return "bg-amber-100 text-amber-800 border-amber-200 dark:bg-amber-950/60 dark:text-amber-300 dark:border-amber-800/60";
  }
  return "bg-rose-100 text-rose-800 border-rose-200 dark:bg-rose-950/60 dark:text-rose-300 dark:border-rose-800/60";
}

export function HealthDashboard({ apiDocsUrl }: { apiDocsUrl: string }) {
  const [health, setHealth] = useState<HealthPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [dark, setDark] = useState(false);

  const loadHealth = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetch("/api/health", { cache: "no-store" });
      const data = (await res.json()) as HealthPayload;
      setHealth(data);
    } catch {
      setHealth({
        service: "ProofDesk",
        version: "0.1.0",
        status: "unreachable",
        timestamp: new Date().toISOString(),
        extraction_mode: "unknown",
        extraction_mode_label: "Unable to contact /api/health",
        llm_model: null,
        services: {
          api: { status: "unavailable", detail: "Network error" },
          database: { status: "unavailable", detail: "Unknown" },
          redis: { status: "unavailable", detail: "Unknown" },
          worker: { status: "unavailable", detail: "Unknown" },
        },
        queues: [],
      });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadHealth();
  }, [loadHealth]);

  const toggleTheme = () => {
    const next = !dark;
    setDark(next);
    document.documentElement.classList.toggle("dark", next);
  };

  return (
    <div className="mx-auto flex min-h-screen max-w-5xl flex-col px-4 py-8 sm:px-6 lg:px-8">
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-border pb-6">
        <div className="flex items-center gap-3">
          <div
            aria-hidden="true"
            className="flex h-10 w-10 items-center justify-center rounded-lg bg-cobalt font-mono text-sm font-bold text-white shadow-sm"
          >
            PD
          </div>
          <div>
            <h1 className="text-xl font-semibold tracking-tight text-ink">ProofDesk</h1>
            <p className="text-sm text-muted">Document intelligence that shows its proof</p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <a
            href={apiDocsUrl}
            target="_blank"
            rel="noreferrer"
            className="rounded-lg border border-border bg-surface px-3.5 py-2 text-sm font-medium text-ink transition hover:border-cobalt focus:outline-none focus:ring-2 focus:ring-cobalt"
          >
            OpenAPI /docs
          </a>
          <button
            type="button"
            onClick={toggleTheme}
            aria-label="Toggle dark or light theme"
            className="rounded-lg border border-border bg-surface px-3.5 py-2 text-sm font-medium text-ink transition hover:border-cobalt focus:outline-none focus:ring-2 focus:ring-cobalt"
          >
            {dark ? "Light theme" : "Dark theme"}
          </button>
          <button
            type="button"
            onClick={() => void loadHealth()}
            disabled={loading}
            className="rounded-lg bg-cobalt px-3.5 py-2 text-sm font-medium text-white transition hover:opacity-90 disabled:opacity-60 focus:outline-none focus:ring-2 focus:ring-cobalt focus:ring-offset-2"
          >
            {loading ? "Checking…" : "Refresh"}
          </button>
        </div>
      </header>

      <main className="mt-8 flex-1 space-y-6">
        <section
          aria-label="Overall system readiness"
          className="rounded-xl border border-border bg-surface p-6 shadow-sm"
        >
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div>
              <p className="font-mono text-xs uppercase tracking-wider text-muted">
                Gate 1 Scaffold · Live Readiness Probe
              </p>
              <h2 className="mt-1 text-2xl font-semibold tracking-tight text-ink">
                System Health Status
              </h2>
            </div>
            {health && (
              <span
                className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 font-mono text-xs font-semibold uppercase ${badgeClasses(
                  health.status
                )}`}
              >
                <span className="h-2 w-2 rounded-full bg-current" />
                {health.status}
              </span>
            )}
          </div>

          {health && (
            <div className="mt-5 rounded-lg border border-border bg-well p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <p className="text-xs font-medium uppercase tracking-wide text-muted">
                    Active Extraction Mode
                  </p>
                  <p className="mt-0.5 text-sm font-semibold text-ink">
                    {health.extraction_mode_label}
                  </p>
                </div>
                <span className="rounded-md border border-border bg-surface px-2.5 py-1 font-mono text-xs text-muted">
                  mode: {health.extraction_mode}
                  {health.llm_model ? ` · ${health.llm_model}` : ""}
                </span>
              </div>
            </div>
          )}

          <div className="mt-6 grid grid-cols-1 gap-4 sm:grid-cols-2">
            {Object.entries(health?.services ?? {}).map(([key, svc]) => (
              <div
                key={key}
                className="flex items-start justify-between gap-3 rounded-lg border border-border bg-canvas/50 p-4"
              >
                <div className="min-w-0">
                  <p className="text-sm font-semibold text-ink">
                    {SERVICE_LABELS[key] ?? key}
                  </p>
                  <p className="mt-1 break-words font-mono text-xs text-muted">
                    {svc.detail ?? "—"}
                  </p>
                </div>
                <span
                  className={`shrink-0 rounded-full border px-2.5 py-0.5 font-mono text-xs font-medium uppercase ${badgeClasses(
                    svc.status
                  )}`}
                >
                  {svc.status}
                </span>
              </div>
            ))}
          </div>
        </section>

        <section
          aria-label="Pipeline worker queues"
          className="rounded-xl border border-border bg-surface p-6 shadow-sm"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold uppercase tracking-wide text-muted">
              Configured Celery Pipeline Queues
            </h3>
            {health && (
              <span className="font-mono text-xs tabular-nums text-muted">
                v{health.version} · checked {new Date(health.timestamp).toLocaleTimeString()}
              </span>
            )}
          </div>
          <div className="mt-4 flex flex-wrap gap-2">
            {(health?.queues ?? []).map((q) => (
              <span
                key={q}
                className="rounded-md border border-border bg-well px-3 py-1 font-mono text-xs font-medium text-ink"
              >
                {q}
              </span>
            ))}
          </div>
          <p className="mt-4 text-xs text-muted">
            Full ProofDesk screens (Dashboard, Upload, Queue, Review Workspace, Search, Reconcile,
            Evaluation) are intentionally deferred until Gate 1 Blueprint approval.
          </p>
        </section>
      </main>
    </div>
  );
}
