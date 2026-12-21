// The token the API expects back on every write, read from the cookie it set at sign-in.
function csrfToken(): string | null {
  if (typeof document === "undefined") return null;
  const cookie = document.cookie.split("; ").find(c => c.startsWith("forecastlab_csrf="));
  return cookie ? decodeURIComponent(cookie.split("=").slice(1).join("=")) : null;
}

// One JSON call to the API through the site's own /api proxy. A 401 sends the browser to the sign-in page.
export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body) headers.set("Content-Type", "application/json");
  const csrf = init.method && init.method !== "GET" ? csrfToken() : null;
  if (csrf) headers.set("x-csrf-token", csrf);
  const response = await fetch(path, { ...init, headers, cache: "no-store" });
  const text = await response.text();
  if (response.status === 401 && typeof window !== "undefined" && window.location.pathname !== "/login") {
    // A full navigation clears cached private client state at the auth boundary.
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    window.location.assign("/login");
    throw new Error("Sign in to ForecastLab");
  }
  if (!response.ok) throw new Error(detailOf(text) ?? `${response.status} ${path}`);
  return (text ? JSON.parse(text) : {}) as T;
}

export const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));

// The API's own error sentence, if the body carries one.
export function detailOf(text: string): string | null {
  try {
    const body: unknown = JSON.parse(text);
    return typeof body === "object" && body !== null && "detail" in body && typeof body.detail === "string" ? body.detail : null;
  } catch {
    return text ? text.slice(0, 240) : null;
  }
}

export function pct(value?: number | null) {
  return value == null ? "—" : `${(value * 100).toFixed(1)}%`;
}
