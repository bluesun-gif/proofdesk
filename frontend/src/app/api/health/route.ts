import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";

export async function GET() {
  const baseUrl =
    process.env.BACKEND_INTERNAL_URL ||
    process.env.NEXT_PUBLIC_API_BASE_URL ||
    "http://127.0.0.1:8000";

  try {
    const res = await fetch(`${baseUrl.replace(/\/$/, "")}/healthz`, {
      cache: "no-store",
      signal: AbortSignal.timeout(4000),
    });

    if (!res.ok) {
      return NextResponse.json(
        {
          service: "ProofDesk",
          status: "error",
          detail: `Backend /healthz returned HTTP ${res.status}`,
        },
        { status: 502 }
      );
    }

    const data = await res.json();
    return NextResponse.json(data, { status: 200 });
  } catch (error) {
    const message = error instanceof Error ? error.message : "Backend unreachable";
    return NextResponse.json(
      {
        service: "ProofDesk",
        version: "0.1.0",
        status: "unreachable",
        timestamp: new Date().toISOString(),
        extraction_mode: "unknown",
        extraction_mode_label: "Backend API unreachable",
        llm_model: null,
        services: {
          api: { status: "unavailable", detail: message },
          database: { status: "unavailable", detail: "API offline" },
          redis: { status: "unavailable", detail: "API offline" },
          worker: { status: "unavailable", detail: "API offline" },
        },
        queues: [],
      },
      { status: 503 }
    );
  }
}
