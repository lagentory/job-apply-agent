// The JSON API (src/jobagent/web/api.py). Reads are plain GETs; every change sends the session's CSRF token in a
// header. Actions answer { ok, kind, message } and the caller shows the message as a toast.
export type Kind = "good" | "warn" | "bad";
export interface Done {
  ok: boolean;
  kind: Kind;
  message: string;
  [k: string]: unknown;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

let csrf: string | null = null;

async function token(): Promise<string> {
  if (csrf) return csrf;
  const s = await get<{ csrf: string }>("/session");
  csrf = s.csrf;
  return csrf;
}

async function fail(r: Response): Promise<never> {
  let msg = `${r.status} ${r.statusText}`;
  try {
    const body = await r.json();
    if (body?.detail) msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
  } catch {
    /* not JSON */
  }
  throw new ApiError(r.status, msg);
}

export async function get<T>(path: string): Promise<T> {
  const r = await fetch(`/api${path}`, { credentials: "same-origin", headers: { Accept: "application/json" } });
  if (!r.ok) await fail(r);
  return r.json() as Promise<T>;
}

export async function post(path: string, body?: unknown): Promise<Done> {
  const isForm = body instanceof FormData;
  const send = async () =>
    fetch(`/api${path}`, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "X-CSRF-Token": await token(),
        Accept: "application/json",
        ...(isForm ? {} : { "Content-Type": "application/json" }),
      },
      body: isForm ? body : JSON.stringify(body ?? {}),
    });
  let r = await send();
  if (r.status === 403) {
    csrf = null; // the server restarted: fetch a new token once and try again
    r = await send();
  }
  if (!r.ok) await fail(r);
  return r.json() as Promise<Done>;
}

export function qs(params: Record<string, string | number | boolean | undefined | null>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "" && v !== false) p.set(k, String(v));
  const s = p.toString();
  return s ? `?${s}` : "";
}
