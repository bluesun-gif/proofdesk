"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import type { HealthResponse } from "@/lib/api";

const NAV_ITEMS = [
  { href: "/", label: "Dashboard" },
  { href: "/upload", label: "Upload" },
  { href: "/documents", label: "Documents" },
  { href: "/search", label: "Search" },
  { href: "/reconcile", label: "Reconcile" },
  { href: "/evaluation", label: "Evaluation" },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [dark, setDark] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [health, setHealth] = useState<HealthResponse | null>(null);

  const apiDocsUrl = `${(
    process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000"
  ).replace(/\/$/, "")}/docs`;

  useEffect(() => {
    const saved = window.localStorage.getItem("proofdesk-theme");
    if (saved === "dark") {
      setDark(true);
      document.documentElement.classList.add("dark");
    }
  }, []);

  useEffect(() => {
    let active = true;
    fetch("/api/health", { cache: "no-store" })
      .then((r) => r.json())
      .then((data: HealthResponse) => {
        if (active) setHealth(data);
      })
      .catch(() => {
        if (active) setHealth(null);
      });
    return () => {
      active = false;
    };
  }, [pathname]);

  function toggleTheme() {
    const next = !dark;
    setDark(next);
    document.documentElement.classList.toggle("dark", next);
    window.localStorage.setItem("proofdesk-theme", next ? "dark" : "light");
  }

  function isActive(href: string): boolean {
    if (href === "/") return pathname === "/";
    return pathname === href || pathname.startsWith(`${href}/`);
  }

  const isRulesOnly = !health || health.extraction_mode === "rules_only";
  const healthOk = health?.status === "ok";

  return (
    <div className="min-h-screen bg-canvas text-ink flex flex-col">
      <header className="sticky top-0 z-30 border-b border-border bg-surface/95 backdrop-blur">
        <div className="mx-auto flex max-w-[1440px] items-center justify-between gap-2 xl:gap-3 px-4 py-2.5 sm:px-6">
          <div className="flex items-center gap-3 xl:gap-5 min-w-0">
            <Link href="/" className="flex items-center gap-2 shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-cobalt rounded-lg">
              <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-cobalt text-white font-mono text-xs font-bold tracking-tight shadow-sm">
                PD
              </span>
              <span className="flex flex-col leading-tight">
                <span className="text-sm font-semibold tracking-tight whitespace-nowrap">ProofDesk</span>
                <span className="hidden 2xl:inline text-[11px] text-muted whitespace-nowrap">
                  Evidence-grounded document intelligence
                </span>
              </span>
            </Link>

            <nav aria-label="Primary navigation" className="hidden lg:flex items-center gap-0.5 xl:gap-1 shrink-0">
              {NAV_ITEMS.map((item) => {
                const active = isActive(item.href);
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    className={`rounded-lg px-2 xl:px-3 py-1.5 text-[13px] xl:text-sm font-medium whitespace-nowrap transition ${
                      active
                        ? "bg-cobalt/12 text-cobalt"
                        : "text-muted hover:bg-well hover:text-ink"
                    }`}
                  >
                    {item.label}
                  </Link>
                );
              })}
            </nav>
          </div>

          <div className="flex items-center gap-1.5 xl:gap-2 shrink-0">
            <span
              title={health?.extraction_mode_label || "Checking backend status..."}
              className={`hidden md:inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono text-[11px] font-medium whitespace-nowrap max-w-[155px] xl:max-w-[230px] ${
                isRulesOnly
                  ? "border-amber-500/30 bg-amber-500/12 text-amber-800 dark:text-amber-300"
                  : "border-cobalt/30 bg-cobalt/12 text-cobalt"
              }`}
            >
              <span
                className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                  healthOk ? "bg-emerald-500" : "bg-amber-500"
                }`}
              />
              <span className="truncate">
                {isRulesOnly ? "Rules-Only Mode" : `Hybrid · ${health?.llm_model || health?.extraction_mode}`}
              </span>
            </span>

            <a
              href={apiDocsUrl}
              target="_blank"
              rel="noreferrer"
              className="hidden sm:inline-flex items-center whitespace-nowrap rounded-lg border border-border bg-surface px-2.5 py-1.5 text-xs font-medium text-ink hover:bg-well transition"
            >
              API /docs
            </a>

            <button
              type="button"
              onClick={toggleTheme}
              aria-label="Toggle color theme"
              className="whitespace-nowrap rounded-lg border border-border bg-surface px-2.5 py-1.5 text-xs font-medium text-ink hover:bg-well transition"
            >
              {dark ? "Light" : "Dark"}
            </button>

            <button
              type="button"
              onClick={() => setMobileOpen((v) => !v)}
              aria-label="Toggle navigation menu"
              aria-expanded={mobileOpen}
              className="lg:hidden whitespace-nowrap rounded-lg border border-border bg-surface px-2.5 py-1.5 text-xs font-medium text-ink hover:bg-well transition"
            >
              {mobileOpen ? "Close" : "Menu"}
            </button>
          </div>
        </div>

        {/* Always-visible slim banner when running without an LLM key */}
        {health && isRulesOnly && (
          <div className="border-t border-border/70 bg-well/70 px-4 py-1 text-center text-[11px] text-muted sm:px-6">
            Running in <strong className="text-ink font-medium">Rules-Only Mode (No API Key Required)</strong> ·
            100% offline extraction &amp; deterministic grounding gate. Set{" "}
            <code className="font-mono text-ink">GEMINI_API_KEY</code> in <code className="font-mono text-ink">.env</code>{" "}
            for smart LLM cascade on noisy scans.
          </div>
        )}

        {/* Mobile navigation drawer */}
        {mobileOpen && (
          <nav
            aria-label="Mobile navigation"
            className="lg:hidden border-t border-border bg-surface px-4 py-3 flex flex-col gap-1"
          >
            {NAV_ITEMS.map((item) => {
              const active = isActive(item.href);
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  onClick={() => setMobileOpen(false)}
                  className={`rounded-lg px-3 py-2 text-sm font-medium ${
                    active ? "bg-cobalt/12 text-cobalt" : "text-ink hover:bg-well"
                  }`}
                >
                  {item.label}
                </Link>
              );
            })}
            <a
              href={apiDocsUrl}
              target="_blank"
              rel="noreferrer"
              className="mt-1 rounded-lg border border-border px-3 py-2 text-xs font-medium text-muted hover:bg-well"
            >
              OpenAPI Swagger /docs ↗
            </a>
          </nav>
        )}
      </header>

      <main className="flex-1 w-full max-w-[1440px] mx-auto px-4 py-5 sm:px-6 sm:py-6">
        {children}
      </main>
    </div>
  );
}
