import { NextRequest } from "next/server";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

function getBackendBase(): string {
  return (
    process.env.BACKEND_INTERNAL_URL ||
    process.env.NEXT_PUBLIC_API_BASE_URL ||
    "http://127.0.0.1:8000"
  ).replace(/\/$/, "");
}

async function handleProxy(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
): Promise<Response> {
  const { path } = await context.params;
  const subPath = path.join("/");
  const search = request.nextUrl.search || "";
  const targetUrl = `${getBackendBase()}/${subPath}${search}`;

  const headers = new Headers();
  const contentType = request.headers.get("content-type");
  if (contentType) {
    headers.set("content-type", contentType);
  }
  const accept = request.headers.get("accept");
  if (accept) {
    headers.set("accept", accept);
  }

  // Inject server-side write API key cleanly (never leaked in browser JS bundle)
  const method = request.method.toUpperCase();
  if (method !== "GET" && method !== "HEAD" && method !== "OPTIONS") {
    const incomingKey = request.headers.get("x-api-key");
    const incomingAuth = request.headers.get("authorization");
    if (incomingAuth) {
      headers.set("authorization", incomingAuth);
    } else {
      headers.set(
        "x-api-key",
        incomingKey || process.env.PROOFDESK_API_KEY || "proofdesk-dev-key-change-me"
      );
    }
  }

  const init: RequestInit & { duplex?: "half" } = {
    method,
    headers,
    cache: "no-store",
  };

  if (method !== "GET" && method !== "HEAD") {
    const bodyBuf = await request.arrayBuffer();
    if (bodyBuf.byteLength > 0) {
      init.body = bodyBuf;
    }
  }

  try {
    const upstream = await fetch(targetUrl, init);
    const outHeaders = new Headers();
    const passThrough = [
      "content-type",
      "content-disposition",
      "cache-control",
      "x-accel-buffering",
    ];
    for (const h of passThrough) {
      const val = upstream.headers.get(h);
      if (val) outHeaders.set(h, val);
    }

    return new Response(upstream.body, {
      status: upstream.status,
      statusText: upstream.statusText,
      headers: outHeaders,
    });
  } catch (err) {
    const msg = err instanceof Error ? err.message : "Backend unavailable";
    return Response.json({ detail: `Proxy error: ${msg}` }, { status: 502 });
  }
}

export const GET = handleProxy;
export const POST = handleProxy;
export const PATCH = handleProxy;
export const DELETE = handleProxy;
