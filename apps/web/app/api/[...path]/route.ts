import { NextRequest, NextResponse } from "next/server";

const API = process.env.FORECASTLAB_API_ORIGIN || "http://127.0.0.1:8765";

// Where the Python API is: production's own, a preview's own if it has one, and nothing for a preview without.
function origin(): string | null {
  if (!process.env.VERCEL || process.env.VERCEL_ENV === "production") return API;
  return process.env.FORECASTLAB_PREVIEW_API_ORIGIN || null;
}

// The few request headers the API needs, plus the shared secret that proves the call came from this site.
function forwarded(request: NextRequest): Headers {
  const headers = new Headers();
  for (const key of ["content-type", "cookie", "origin", "x-csrf-token"]) {
    const value = request.headers.get(key);
    if (value) headers.set(key, value);
  }
  if (process.env.FORECASTLAB_INTERNAL_SECRET) headers.set("x-forecastlab-internal", process.env.FORECASTLAB_INTERNAL_SECRET);
  return headers;
}

function returned(response: Response): NextResponse {
  const headers = new Headers({ "cache-control": "private, no-store" });
  for (const key of ["content-type", "location"]) {
    const value = response.headers.get(key);
    if (value) headers.set(key, value);
  }
  for (const cookie of response.headers.getSetCookie()) headers.append("set-cookie", cookie);
  return new NextResponse(response.body, { status: response.status, headers });
}

// Every /api call from the browser goes through here to the Python API.
async function proxy(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  const { path } = await context.params;
  if (path.some(part => part === "." || part === ".." || /[\\/]/.test(part))) {
    return NextResponse.json({ detail: "Invalid API path" }, { status: 400 });
  }
  const api = origin();
  if (!api) return NextResponse.json({ detail: "This preview has no production data" }, { status: 503 });
  const init: RequestInit = { method: request.method, headers: forwarded(request), redirect: "manual", cache: "no-store" };
  if (request.method !== "GET" && request.method !== "HEAD") init.body = await request.arrayBuffer();  // Next answers HEAD with the GET handler; fetch refuses a body on either
  try {
    return returned(await fetch(`${api}/api/${path.map(encodeURIComponent).join("/")}${request.nextUrl.search}`, init));
  } catch {
    return NextResponse.json({ error: "api_unreachable", detail: "The forecasting service is temporarily unavailable" }, { status: 502 });
  }
}

export { proxy as GET, proxy as POST, proxy as DELETE };
