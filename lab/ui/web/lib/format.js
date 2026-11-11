// Numbers, times and words, the same everywhere.
export const usd = (x, digits = 4) => (x === null || x === undefined ? "–" : `$${Number(x).toFixed(digits)}`);
export const money = (v, currency) => `${currency === "USD" || !currency ? "$" : `${currency} `}${Number(v).toFixed(2)}`;
export const plural = (n, word, many = `${word}s`) => `${n} ${n === 1 ? word : many}`;

export function duration(seconds) {
  if (seconds === null || seconds === undefined) return "–";
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return h ? `${h}h ${m}m` : m ? `${m}m ${r}s` : `${r}s`;
}

export const time = (iso) => (iso ? new Date(iso).toLocaleString() : "–");
export const clock = (iso) => (iso ? new Date(iso).toLocaleTimeString() : "");

export function ago(value) {
  if (!value) return "never";
  const t = typeof value === "number" ? value * 1000 : new Date(value).getTime();
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 172800) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

export function runDuration(run) {
  if (run.elapsed_s !== null && run.elapsed_s !== undefined) return run.elapsed_s;
  if (run.started_at && run.ended_at) return (new Date(run.ended_at) - new Date(run.started_at)) / 1000;
  return null;
}

export const ended = (run) => run && (run.state === "finished" || run.state === "failed");
export const active = (run) => run && ["queued", "starting", "running", "paused", "stopping"].includes(run.state);

export const seriesLabel = (series) => (series ? `${series.mode === "generations" ? "gen " : ""}${series.index + 1}/${series.of}` : "");
