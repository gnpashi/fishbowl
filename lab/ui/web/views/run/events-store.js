// A run's events (every model call's messages: many MB for a long run), loaded only when a
// tab that shows them is opened: history in pages of 1000, then the live stream from where
// it ends. One store per run, kept while you switch tabs.
import { useEffect, useState } from "../../lib/html.js";
import { api } from "../../lib/api.js";

const stores = new Map();

function storeFor(runId) {
  let s = stores.get(runId);
  if (!s) {
    s = { runId, status: "idle", events: [], cursor: 0, stream: null, subscribers: new Set(), timer: null, version: 0 };
    stores.set(runId, s);
  }
  return s;
}

function notify(s, soon = false) {
  s.version += 1;
  if (!soon) { s.subscribers.forEach((fn) => fn()); return; }
  if (s.timer) return;  // many events at once: one redraw every quarter second
  s.timer = setTimeout(() => { s.timer = null; s.subscribers.forEach((fn) => fn()); }, 250);
}

async function start(s) {
  if (s.status !== "idle" && s.status !== "error") return;
  s.status = "loading";
  s.events = [];
  s.cursor = 0;
  notify(s);
  try {
    for (;;) {
      const page = await api(`/api/events?run_id=${encodeURIComponent(s.runId)}&since=${s.cursor}&limit=1000`);
      s.events.push(...page.events);
      s.cursor = page.next_cursor;
      notify(s, true);
      if (page.events.length < 1000) break;
    }
  } catch (err) {
    s.status = "error";
    s.error = err;
    notify(s);
    return;
  }
  s.status = "ready";
  notify(s);
  s.stream = new EventSource(`/api/events/stream?run_id=${encodeURIComponent(s.runId)}&since=${s.cursor}`);
  s.stream.onmessage = (message) => {
    const event = JSON.parse(message.data);
    s.events.push(event);
    s.lastType = event.type;
    notify(s, true);
  };
}

export function closeRunEvents(runId) {
  const s = stores.get(runId);
  if (s) {
    if (s.stream) s.stream.close();
    stores.delete(runId);
  }
}

// {status, events, error} for a run; `enabled`: start loading now.
export function useRunEvents(runId, enabled) {
  const s = storeFor(runId);
  const [, rerender] = useState(0);
  useEffect(() => {
    const fn = () => rerender((n) => n + 1);
    s.subscribers.add(fn);
    return () => s.subscribers.delete(fn);
  }, [runId]);
  useEffect(() => { if (enabled) start(s); }, [runId, enabled]);
  return s;
}
