// Small shared pieces: icons, badges, buttons, cards, empty states, toasts.
import { h, html, useEffect, useState } from "../lib/html.js";
import { usd } from "../lib/format.js";

const ICONS = {
  download: "M8 1.5v8.5M4.5 6.5 8 10l3.5-3.5M2 12.5v1.5h12v-1.5",
  upload: "M8 10V1.5M4.5 5 8 1.5 11.5 5M2 12.5v1.5h12v-1.5",
  trash: "M2.5 4h11M6 4V2.5h4V4M4 4l.7 9.5h6.6L12 4M6.5 6.5v5M9.5 6.5v5",
  plus: "M8 3v10M3 8h10",
  chevron: "M6 3.5 10.5 8 6 12.5",
  pause: "M5.5 3.5v9M10.5 3.5v9",
  play: "M5 3l8 5-8 5z",
  stop: "M4 4h8v8H4z",
  x: "M4 4l8 8M12 4l-8 8",
  list: "M2.5 4h11M2.5 8h11M2.5 12h11",
  flask: "M6 2h4M6.5 2v4.5L3 13.5h10L9.5 6.5V2",
  compare: "M3 3.5h4v9H3zM9 6.5h4v6H9z",
  gear: "M8 5.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5zM8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4M3.4 12.6l1.4-1.4M11.2 4.8l1.4-1.4",
  copy: "M5.5 5.5h7v8h-7zM3.5 10.5v-8h7",
  bolt: "M9 1.5 3.5 9H8l-1 5.5L12.5 7H8z",
  repeat: "M3 6.5a5 5 0 0 1 9-2M13 9.5a5 5 0 0 1-9 2M12 1.5v3h-3M4 14.5v-3h3",
  search: "M7 2.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9zM10.5 10.5l3.5 3.5",
  external: "M9 2.5h4.5V7M13.5 2.5 7 9M11 9.5v4H2.5V5h4",
  server: "M2.5 3h11v4h-11zM2.5 9h11v4h-11zM5 5h.01M5 11h.01",
};

export const Icon = ({ name, size = 16 }) => h("svg",
  { width: size, height: size, viewBox: "0 0 16 16", class: "icon", "aria-hidden": "true" },
  h("path", { d: ICONS[name] || "", fill: name === "play" || name === "stop" ? "currentColor" : "none",
    stroke: "currentColor", "stroke-width": 1.6, "stroke-linecap": "round", "stroke-linejoin": "round" }));

const STATE_TONES = { running: "blue", starting: "blue", queued: "gray", paused: "amber", stopping: "amber",
  finished: "green", failed: "red" };

export const StateBadge = ({ state }) => html`<span class=${`badge state-${state} tone-${STATE_TONES[state] || "gray"}`}>
  ${state === "running" ? html`<span class="pulse" aria-hidden="true"></span>` : null}${state}</span>`;

export const Badge = ({ tone = "gray", children, title }) => html`<span class=${`badge tone-${tone}`} title=${title}>${children}</span>`;

// An evaluation's outcome in a few characters: ✓/✗ with the score, or its status.
export function EvalBadge({ evaluation }) {
  if (!evaluation) return html`<span class="muted">–</span>`;
  if (evaluation.status !== "done") {
    return html`<span class="muted small">${evaluation.status === "running" ? "evaluating…" : "to evaluate"}</span>`;
  }
  return html`<span class=${evaluation.success ? "eval-ok" : "eval-bad"} title=${`${evaluation.suite}: score ${evaluation.score}`}>
    ${evaluation.success ? "✓" : "✗"} ${Math.round(evaluation.score * 100)}%</span>`;
}

export function SpentBar({ budget }) {
  if (!budget) return html`<span class="muted">–</span>`;
  const used = budget.spent_usd + (budget.reserved_usd || 0);
  const pct = budget.budget_usd > 0 ? Math.min(100, (used / budget.budget_usd) * 100) : 0;
  return html`<div class="spent" title=${`${usd(budget.spent_usd)} of ${usd(budget.budget_usd)}`}>
    <span class="spent-text">${usd(budget.spent_usd)} <span class="muted">/ ${usd(budget.budget_usd, 2)}</span></span>
    <span class="bar"><span class=${`fill${pct > 90 ? " hot" : ""}`} ref=${(el) => { if (el) el.style.width = `${pct}%`; }}></span></span>
  </div>`;
}

export const Card = ({ title, actions, children, class: cls = "", id }) => html`<section class=${`card ${cls}`} id=${id}>
  ${title || actions ? html`<header class="card-head">${title ? html`<h2>${title}</h2>` : null}<div class="spacer"></div>${actions}</header>` : null}
  ${children}
</section>`;

export const Empty = ({ children, action }) => html`<div class="empty">${children}${action ? html`<div class="empty-action">${action}</div>` : null}</div>`;

export const Loading = ({ label = "Loading…" }) => html`<div class="loading"><span class="spinner" aria-hidden="true"></span>${label}</div>`;

export const ErrorBox = ({ error }) => html`<div class="error-box">${error && error.message ? error.message : String(error)}</div>`;

export const PageHead = ({ title, subtitle, actions, back }) => html`<div class="page-head">
  ${back ? html`<a class="back" href=${back[0]}>← ${back[1]}</a>` : null}
  <div class="page-title-row"><div class="page-title"><h1>${title}</h1>${subtitle ? html`<div class="subtitle">${subtitle}</div>` : null}</div>
  <div class="spacer"></div><div class="actions">${actions}</div></div>
</div>`;

export const Mono = ({ children }) => html`<code class="mono">${children}</code>`;

// Toasts: a small message at the bottom for a few seconds.
const toasts = { list: [], subscribers: new Set(), next: 1 };
export function toast(message, tone = "info") {
  const item = { id: toasts.next++, message, tone };
  toasts.list = [...toasts.list, item];
  toasts.subscribers.forEach((fn) => fn());
  setTimeout(() => {
    toasts.list = toasts.list.filter((t) => t !== item);
    toasts.subscribers.forEach((fn) => fn());
  }, 3200);
}

export function Toasts() {
  const [, rerender] = useState(0);
  useEffect(() => {
    const fn = () => rerender((n) => n + 1);
    toasts.subscribers.add(fn);
    return () => toasts.subscribers.delete(fn);
  }, []);
  return html`<div class="toasts" role="status" aria-live="polite">
    ${toasts.list.map((t) => html`<div key=${t.id} class=${`toast tone-${t.tone}`}>${t.message}</div>`)}
  </div>`;
}

// Run an action, show what happened; returns the result or undefined.
export async function attempt(action, done, failed = "Failed") {
  try {
    const result = await action();
    if (done) toast(done, "ok");
    return result;
  } catch (err) {
    toast(`${failed}: ${err.message}`, "bad");
    return undefined;
  }
}
