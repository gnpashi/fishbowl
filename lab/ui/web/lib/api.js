// The Admin API, and a small cache of its GET answers shared by every component that asks
// for the same path: one request at a time per path, answers kept between pages (a page
// you come back to shows at once, then refreshes), polling paused while the tab is hidden.
import { useEffect, useState } from "./html.js";

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

export async function api(path, options = {}) {
  const { json, ...rest } = options;
  const opts = { ...rest, headers: { ...(rest.headers || {}) } };
  if (json !== undefined) {
    opts.body = JSON.stringify(json);
    opts.headers["Content-Type"] = "application/json";
  }
  // State-changing calls carry this header (the Admin API refuses them without it).
  if (opts.method && opts.method !== "GET") opts.headers["X-Fishbowl-Request"] = "1";
  const response = await fetch(path, opts);
  const isJson = (response.headers.get("content-type") || "").includes("json");
  const body = isJson ? await response.json() : await response.text();
  if (!response.ok) {
    const detail = body && body.detail;
    throw new ApiError(typeof detail === "string" ? detail : detail ? JSON.stringify(detail) : `HTTP ${response.status}`, response.status);
  }
  return body;
}

export const post = (path, json) => api(path, { method: "POST", ...(json === undefined ? {} : { json }) });
export const put = (path, json) => api(path, { method: "PUT", json });
export const del = (path) => api(path, { method: "DELETE" });

const cache = new Map();  // path -> {data, error, at, inflight, subscribers:Set}

function entry(path) {
  let e = cache.get(path);
  if (!e) {
    e = { data: undefined, error: null, at: 0, inflight: null, subscribers: new Set() };
    cache.set(path, e);
  }
  return e;
}

function notify(e) {
  for (const fn of e.subscribers) fn();
}

export function load(path) {
  const e = entry(path);
  if (e.inflight) return e.inflight;
  e.inflight = api(path)
    .then((data) => { e.data = data; e.error = null; })
    .catch((err) => { e.error = err; })
    .finally(() => { e.at = Date.now(); e.inflight = null; notify(e); });
  return e.inflight;
}

// Refresh every cached path that starts with one of these prefixes (after a change).
export function invalidate(...prefixes) {
  for (const [path, e] of cache) {
    if (prefixes.some((p) => path.startsWith(p))) {
      if (e.subscribers.size) load(path);
      else cache.delete(path);
    }
  }
}

// {data, error, loading, reload} for a GET path (null: nothing); `interval` ms: poll.
export function useApi(path, { interval = 0, maxAge = 0 } = {}) {
  const [, rerender] = useState(0);
  useEffect(() => {
    if (!path) return undefined;
    const e = entry(path);
    const fn = () => rerender((n) => n + 1);
    e.subscribers.add(fn);
    if (e.data === undefined || Date.now() - e.at > maxAge) load(path);
    let timer;
    if (interval) {
      timer = setInterval(() => { if (!document.hidden) load(path); }, interval);
    }
    const onVisible = () => { if (!document.hidden && interval) load(path); };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      e.subscribers.delete(fn);
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [path, interval]);
  if (!path) return { data: undefined, error: null, loading: false, reload: () => {} };
  const e = entry(path);
  return { data: e.data, error: e.error, loading: e.data === undefined && !e.error, reload: () => load(path) };
}
