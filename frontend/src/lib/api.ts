const DISPLAY_TOKEN = "lumi.display.token";
const ADMIN_TOKEN = "lumi.admin.token";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export const tokens = {
  display: () => localStorage.getItem(DISPLAY_TOKEN),
  setDisplay: (t: string | null) => (t ? localStorage.setItem(DISPLAY_TOKEN, t) : localStorage.removeItem(DISPLAY_TOKEN)),
  admin: () => sessionStorage.getItem(ADMIN_TOKEN) ?? localStorage.getItem(ADMIN_TOKEN),
  setAdmin: (t: string | null, remember = false) => {
    sessionStorage.removeItem(ADMIN_TOKEN);
    localStorage.removeItem(ADMIN_TOKEN);
    if (t) (remember ? localStorage : sessionStorage).setItem(ADMIN_TOKEN, t);
  },
};

type Scope = "display" | "admin";

async function request<T>(scope: Scope, method: string, path: string, body?: unknown): Promise<T> {
  const token = scope === "admin" ? tokens.admin() : tokens.display();
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  let payload: BodyInit | undefined;
  if (body instanceof FormData) payload = body;
  else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  const resp = await fetch(path, { method, headers, body: payload });
  if (!resp.ok) {
    let message = resp.statusText;
    try {
      const data = await resp.json();
      message = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail ?? data);
    } catch {
      /* not json */
    }
    if (resp.status === 401 && scope === "admin") tokens.setAdmin(null);
    throw new ApiError(resp.status, message);
  }
  const ctype = resp.headers.get("content-type") ?? "";
  return (ctype.includes("application/json") ? resp.json() : resp.blob()) as Promise<T>;
}

function client(scope: Scope) {
  return {
    get: <T>(path: string) => request<T>(scope, "GET", path),
    post: <T>(path: string, body?: unknown) => request<T>(scope, "POST", path, body),
    put: <T>(path: string, body?: unknown) => request<T>(scope, "PUT", path, body),
    patch: <T>(path: string, body?: unknown) => request<T>(scope, "PATCH", path, body),
    del: <T>(path: string) => request<T>(scope, "DELETE", path),
  };
}

export const api = client("display");
export const adminApi = client("admin");

/** URL usable in <img>/<audio> (which cannot send headers): appends the token. */
export function authedUrl(path: string, scope: Scope = "display") {
  const token = scope === "admin" ? tokens.admin() : tokens.display();
  if (!token) return path;
  return `${path}${path.includes("?") ? "&" : "?"}token=${encodeURIComponent(token)}`;
}

/** Remote artwork via the caching backend proxy (same-origin, CORS-safe). */
export function artUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  if (url.startsWith("/")) return authedUrl(url);
  return authedUrl(`/api/art?url=${encodeURIComponent(url)}`);
}
