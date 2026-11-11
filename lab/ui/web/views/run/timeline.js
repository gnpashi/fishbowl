// Timeline: one lane per agent (and the lab), time across; click a mark for the event.
import { h, html, useMemo } from "../../lib/html.js";
import { clock } from "../../lib/format.js";
import { Empty } from "../../components/ui.js";
import { summarize } from "./common.js";

const MARKS = [
  ["llm.response", "model call", "tl-call"], ["message.sent", "message", "tl-msg"],
  ["file.written", "file written", "tl-file"], ["rejected", "refused", "tl-bad"],
  ["agent.crashed", "crash", "tl-bad"], ["agent.exited", "exited", "tl-end"],
  ["world.event", "world event", "tl-world"], ["budget.adjusted", "budget changed", "tl-world"],
];
const markOf = (type) => MARKS.find(([t]) => type === t || (t === "rejected" && type.endsWith(".rejected")));

const Swatch = ({ cls }) => h("svg", { width: 12, height: 12, viewBox: "0 0 12 12", class: "icon", "aria-hidden": "true" },
  cls === "tl-call" ? h("rect", { x: 5, y: 1, width: 2, height: 10, class: cls })
    : cls === "tl-world" ? h("rect", { x: 5, y: 0, width: 2, height: 12, class: cls })
    : cls === "tl-note" ? h("path", { d: "M6,11 l-5,-8 h10 z", class: cls })
    : h("circle", { cx: 6, cy: 6, r: 4.5, class: cls }));

export function TimelineTab({ run, events, notes, showEvent }) {
  const svg = useMemo(() => {
    const all = events.events;
    const evs = all.filter((e) => markOf(e.type));
    if (!evs.length) return null;
    const t0 = Date.parse(run.started_at || evs[0].ts);
    const t1 = Math.max(Date.parse(evs[evs.length - 1].ts), t0 + 1000);
    const lanes = ["lab", ...run.agents.map((a) => a.agent_id)];
    const W = 1000, left = 84, laneH = 26, top = 12, H = top + lanes.length * laneH + 24;
    const x = (ts) => left + ((Date.parse(ts) - t0) / (t1 - t0)) * (W - left - 10);
    const lane = new Map(lanes.map((l, i) => [l, i]));
    const y = (agent) => top + (lane.get(agent) ?? 0) * laneH + laneH / 2;
    const byId = new Map(all.map((e) => [e.id, e]));
    const calls = [], marks = [];  // calls and world events first: under the marks that matter more
    for (const e of evs) {
      const [, label, cls] = markOf(e.type);
      const tip = h("title", null, `${clock(e.ts)} ${e.agent_id || "lab"}: ${label} — ${summarize(e)}`.slice(0, 300));
      const onClick = () => showEvent(e.id);
      if (e.type === "world.event") calls.push(h("line", { x1: x(e.ts), x2: x(e.ts), y1: top, y2: H - 22, class: cls, onClick }, tip));
      else if (cls === "tl-call") calls.push(h("rect", { x: x(e.ts) - 1, y: y(e.agent_id) - 6, width: 2, height: 12, class: cls, onClick }, tip));
      else marks.push(h("circle", { cx: x(e.ts), cy: y(e.agent_id), r: cls === "tl-msg" ? 4 : 5, class: cls, onClick }, tip));
    }
    for (const n of notes) {
      const e = byId.get(n.from_event_id);
      if (!e) continue;
      marks.push(h("path", { d: `M${x(e.ts)},${top - 2} l-5,-8 h10 z`, class: "tl-note", onClick: () => showEvent(e.id) },
        h("title", null, `Note: ${n.text}`.slice(0, 300))));
    }
    const minutes = (t1 - t0) / 60000;
    const step = minutes > 600 ? 120 : minutes > 120 ? 30 : minutes > 30 ? 10 : minutes > 6 ? 2 : 0.5;
    const ticks = [];
    for (let m = 0; m <= minutes; m += step) {
      const tx = left + (m / minutes) * (W - left - 10);
      ticks.push(h("line", { x1: tx, x2: tx, y1: top, y2: H - 22, class: "tl-grid" }),
        h("text", { x: tx, y: H - 8, class: "tl-tick" }, m < 1 ? `${m * 60}s` : `${m}m`));
    }
    return h("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", "aria-label": "Timeline of the run" },
      ...ticks,
      ...lanes.map((l) => h("text", { x: 4, y: y(l) + 4, class: "tl-lane" }, l)),
      ...lanes.map((l) => h("line", { x1: left, x2: W - 10, y1: y(l), y2: y(l), class: "tl-axis" })),
      ...calls, ...marks);
  }, [events.version, notes, run.agents.length]);

  if (!svg) return html`<div class="card"><${Empty}>Nothing to show yet.</${Empty}></div>`;
  const legend = MARKS.filter(([, , cls], i, all) => all.findIndex((m) => m[2] === cls) === i);
  return html`<div class="card">
    <div class="legend">${legend.map(([, label, cls]) => html`<span><${Swatch} cls=${cls} /> ${label}</span>`)}
      <span><${Swatch} cls="tl-note" /> note</span></div>
    <div class="scroll timeline">${svg}</div>
    <p class="muted small">Hover a mark for what happened; click it to open the event.</p>
  </div>`;
}
