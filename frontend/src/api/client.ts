// Fetch wrapper: adds the bearer token and turns the standard error body
// {"error": {code, message, details}} into an ApiError the UI can show as is.
import type { Role, Token } from "./types";

const TOKEN_KEY = "vrcs.token";

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public details: any = {}) {
    super(message);
  }
  /** The guidance the backend attaches to errors (e.g. which cameras to re-record). */
  get advice(): string | undefined {
    const a = this.details?.advice;
    return Array.isArray(a) ? a.join(" ") : a;
  }
}

export function getToken(): Token | null {
  const raw = localStorage.getItem(TOKEN_KEY);
  if (!raw) return null;
  try {
    const t = JSON.parse(raw) as Token;
    if (new Date(t.expires_at).getTime() < Date.now()) {
      localStorage.removeItem(TOKEN_KEY);
      return null;
    }
    return t;
  } catch {
    return null;
  }
}

export function setToken(t: Token | null): void {
  if (t) localStorage.setItem(TOKEN_KEY, JSON.stringify(t));
  else localStorage.removeItem(TOKEN_KEY);
  window.dispatchEvent(new Event("vrcs-auth"));
}

const RANK: Record<Role, number> = { viewer: 0, operator: 1, approver: 2, admin: 3 };
export function can(role: Role): boolean {
  const t = getToken();
  return !!t && RANK[t.role] >= RANK[role];
}

export async function api<T = any>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const headers = new Headers(init.headers);
  const t = getToken();
  if (t) headers.set("Authorization", `Bearer ${t.access_token}`);
  let body = init.body;
  if (init.json !== undefined) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(init.json);
  }
  const res = await fetch(path, { ...init, headers, body });
  if (!res.ok) {
    let code = `HTTP_${res.status}`;
    let message = res.statusText;
    let details: any = {};
    try {
      const j = await res.json();
      if (j?.error) ({ code, message, details = {} } = j.error);
      else if (j?.detail) message = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch {
      /* not JSON */
    }
    if (res.status === 401) setToken(null);
    throw new ApiError(res.status, code, message, details);
  }
  const ct = res.headers.get("content-type") || "";
  if (path.startsWith("/api/") && ct.includes("text/html")) {
    // The SPA fallback answered: the backend has no such route (usually a server older than the dashboard).
    throw new ApiError(404, "API_ROUTE_MISSING", `${path.split("?")[0]} is not served by this backend: restart the VRCS server so it runs the current code`);
  }
  return (ct.includes("application/json") ? res.json() : (res.text() as any)) as Promise<T>;
}

export const post = <T = any>(path: string, json?: unknown) => api<T>(path, { method: "POST", json: json ?? {} });
export const patch = <T = any>(path: string, json: unknown) => api<T>(path, { method: "PATCH", json });
