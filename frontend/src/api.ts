import { useCallback, useEffect, useRef, useState } from "react";

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type Any = any;
export interface User { id: number; username: string; role: "viewer" | "operator" | "admin"; csrf: string; totp: boolean }

let csrf = "";
export const setCsrf = (v: string) => { csrf = v; };
let onLogout = () => {};
export const setOnLogout = (f: () => void) => { onLogout = f; };

export class ApiError extends Error {
  constructor(message: string, public status: number, public code = "") { super(message); }
}

function detail(d: Any, status: number): string {
  const x = d?.detail;
  if (typeof x === "string") return x;
  if (Array.isArray(x)) return x.map((e) => `${(e.loc ?? []).slice(1).join(".")} : ${e.msg}`).join(" ; ");
  return `Erreur ${status}`;
}

export async function raw(method: string, path: string, body?: unknown): Promise<Response> {
  const h: Record<string, string> = {};
  if (method !== "GET") h["X-CSRF-Token"] = csrf;
  if (body !== undefined && !(body instanceof FormData)) h["Content-Type"] = "application/json";
  let r: Response;
  try {
    r = await fetch(`/api${path}`, { method, headers: h, body: body === undefined ? undefined : body instanceof FormData ? body : JSON.stringify(body), credentials: "same-origin" });
  } catch {
    throw new ApiError("Le serveur NEXUS ne répond pas.", 0);
  }
  if (!r.ok) {
    const d = await r.json().catch(() => null);
    if (r.status === 401 && !path.startsWith("/auth/")) onLogout();
    throw new ApiError(detail(d, r.status), r.status, d?.code);
  }
  return r;
}
export const api = async (method: string, path: string, body?: unknown): Promise<Any> => (await raw(method, path, body)).json();
export const get = (path: string) => api("GET", path);

/** Les listes de référence (catégories, badges, sources) servent à plusieurs composants : une seule lecture par minute. */
let meta: { at: number; data: Promise<Any> } | null = null;
export const forget = () => { meta = null; };
const read = (path: string) => {
  if (path !== "/catalog/meta") return get(path);
  if (!meta || Date.now() - meta.at > 60_000) { const data = get(path); meta = { at: Date.now(), data }; data.catch(forget); }
  return meta.data;
};

export function useApi<T = Any>(path: string | null, every = 0) {
  const [s, set] = useState<{ data: T | null; error: string; loading: boolean; path: string | null }>({ data: null, error: "", loading: true, path });
  const seq = useRef(0);
  const load = useCallback(async () => {
    if (!path) return;
    const n = ++seq.current;
    try {
      const data = await read(path);
      if (n === seq.current) set({ data, error: "", loading: false, path });
    } catch (e) {
      if (n === seq.current) set((o) => ({ data: o.path === path ? o.data : null, error: (e as Error).message, loading: false, path }));
    }
  }, [path]);
  useEffect(() => {
    set((o) => ({ ...o, loading: true }));
    void load();
    if (!every) return () => { seq.current++; };
    const i = setInterval(() => { if (!document.hidden) void load(); }, every);
    return () => { clearInterval(i); seq.current++; };
  }, [load, every]);
  return { ...s, reload: () => { if (path === "/catalog/meta") forget(); return load(); } };
}

/** Lecture d'un flux d'événements renvoyé par une requête POST. */
export async function* events(path: string, body: unknown): AsyncGenerator<Any> {
  const r = await raw("POST", path, body);
  const rd = r.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";
  for (;;) {
    const { done, value } = await rd.read();
    if (done) return;
    buf += value;
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const d = buf.slice(0, i).split("\n").find((l) => l.startsWith("data: "));
      buf = buf.slice(i + 2);
      if (d) yield JSON.parse(d.slice(6));
    }
  }
}
