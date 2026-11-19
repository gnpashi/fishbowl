// Summary: counts the API computes from the events alone (no model involved), the
// evaluation, how each agent finished, who messaged whom, notable moments.
import { h, html } from "../../lib/html.js";
import { invalidate, post } from "../../lib/api.js";
import { clock, usd } from "../../lib/format.js";
import { attempt, toast, Card, Empty, ErrorBox, EvalBadge, Loading, Mono } from "../../components/ui.js";

export function Evaluation({ run }) {
  const ev = run.evaluation;
  if (!ev) return null;
  const aggregate = ev.aggregate === "mean" ? "scores the agents' mean" : ev.aggregate === "all" ? "needs every agent to pass" : "succeeds if any agent passes";
  const again = async () => {
    toast("Evaluating…");
    if (await attempt(() => post(`/api/runs/${run.id}/evaluate`), "Evaluated", "Evaluation failed")) {
      invalidate(`/api/runs/${run.id}`, "/api/runs?");
    }
  };
  return html`<${Card} title="Evaluation" class="evaluation"
      actions=${run.state === "finished" ? html`<button type="button" class="small" id="evaluate-again" onClick=${again}>
        ${ev.status === "done" ? "Evaluate again" : "Evaluate now"}</button>` : null}>
    <p>Suite <${Mono}>${ev.suite}</${Mono}> (hidden tests${ev.split ? "; its facts were split between the agents" : ""}).
      ${" "}<${EvalBadge} evaluation=${ev} />${ev.status === "done" ? ` · the run ${aggregate}` : ""}</p>
    ${Object.keys(ev.agents || {}).length ? html`<div class="scroll"><table class="compact">
      <thead><tr><th>Agent</th><th class="num">Tests passed</th><th class="num">Score</th></tr></thead>
      <tbody>${Object.entries(ev.agents).map(([a, r]) => html`<tr><td><${Mono}>${a}</${Mono}></td>
        <td class="num">${r.passed} / ${r.total}</td>
        <td class=${`num ${r.success ? "eval-ok" : "eval-bad"}`}>${Math.round(r.score * 100)}%</td></tr>`)}</tbody>
    </table></div>` : null}
  </${Card}>`;
}

// Who talked to whom: agents on a circle, channels inside; line width = messages.
function Graph({ run, s }) {
  const edges = [];
  for (const [from, targets] of Object.entries(s.messages)) for (const [to, n] of Object.entries(targets)) edges.push({ from, to, n });
  if (!edges.length) return null;
  const agents = run.agents.map((a) => a.agent_id);
  const hubs = [...new Set(edges.map((e) => e.to).filter((t) => t.startsWith("#") || t === "everyone"))];
  const nodes = [...agents, ...(s.messages.system ? ["system"] : [])];
  const W = 420, H = 320, cx = W / 2, cy = H / 2;
  const pos = {};
  nodes.forEach((n, i) => {
    const a = (2 * Math.PI * i) / nodes.length - Math.PI / 2;
    pos[n] = [cx + 130 * Math.cos(a), cy + 120 * Math.sin(a)];
  });
  hubs.forEach((hub, i) => {
    const a = (2 * Math.PI * i) / Math.max(hubs.length, 1);
    pos[hub] = hubs.length === 1 ? [cx, cy] : [cx + 45 * Math.cos(a), cy + 40 * Math.sin(a)];
  });
  const max = Math.max(...edges.map((e) => e.n));
  const r = nodes.length > 12 ? 14 : 24;
  return html`<div class="graph">
    <svg viewBox=${`0 0 ${W} ${H}`} role="img" aria-label="Who messaged whom">
      ${edges.filter((e) => pos[e.from] && pos[e.to]).map((e) => {
        const [x1, y1] = pos[e.from], [x2, y2] = pos[e.to];
        return h("g", null,
          h("line", { x1, y1, x2, y2, class: "gr-edge", "stroke-width": 1 + (6 * e.n) / max }, h("title", null, `${e.from} → ${e.to}: ${e.n} messages`)),
          h("text", { x: (x1 * 2 + x2) / 3, y: (y1 * 2 + y2) / 3, class: "gr-count" }, String(e.n)));
      })}
      ${hubs.map((hub) => h("g", null, h("rect", { x: pos[hub][0] - 30, y: pos[hub][1] - 11, width: 60, height: 22, rx: 6, class: "gr-hub" }),
        h("text", { x: pos[hub][0], y: pos[hub][1] + 4, class: "gr-label" }, hub)))}
      ${nodes.map((n) => h("g", null, h("circle", { cx: pos[n][0], cy: pos[n][1], r, class: n === "system" ? "gr-sys" : "gr-node" }),
        h("text", { x: pos[n][0], y: pos[n][1] + 4, class: "gr-label" }, n)))}
    </svg>
    <p class="muted small">Line width: messages sent. Boxes: channels (or everyone, for the lab's messages).</p>
  </div>`;
}

const counts = (obj) => Object.entries(obj || {}).map(([k, n]) => `${k} ${n}`).join(", ") || "–";

export function SummaryTab({ run, summary }) {
  if (summary.error) return html`<${ErrorBox} error=${summary.error} />`;
  const s = summary.data;
  if (!s) return html`<${Loading} label="Loading summary…" />`;
  const ids = Object.keys(s.agents);
  const t = s.totals;
  const row = (label, f) => html`<tr><th scope="row">${label}</th>${ids.map((id) => html`<td>${f(s.agents[id])}</td>`)}</tr>`;
  const pairs = Object.entries(s.messages).flatMap(([from, targets]) => Object.entries(targets).map(([to, n]) => [from, to, n]));
  return html`<div class="summary stack">
    <${Evaluation} run=${run} />
    <div class="grid stats">
      ${[["Cost", usd(t.cost_usd)], ["Model calls", t.calls], ["Messages", t.messages_sent],
        ["Messages refused", t.messages_refused], ["Calls refused", t.calls_refused]].map(([label, value]) =>
        html`<div class="stat"><div class="stat-label">${label}</div><div class="stat-value">${value}</div></div>`)}
    </div>
    <${Card} title="Agents" class="flush"><div class="scroll"><table class="agents-summary">
      <thead><tr><th></th>${ids.map((id) => html`<th>${id}</th>`)}</tr></thead>
      <tbody>
        ${row("Status", (a) => a.last_status || "–")}
        ${row("Exit", (a) => (a.exit ? `${a.exit.exit_code}${a.exit.oom_killed ? " (out of memory)" : ""}` : "–"))}
        ${row("Cost", (a) => usd(a.cost_usd))}
        ${row("Model calls", (a) => a.calls + (a.errors ? ` (+${a.errors} errors)` : ""))}
        ${row("Tokens in / cached / out", (a) => `${a.tokens.input} / ${a.tokens.cached_input} / ${a.tokens.output}`)}
        ${row("Tools used", (a) => counts(a.tools))}
        ${row("Messages sent / read", (a) => `${a.messages_sent} / ${a.messages_read}`)}
        ${row("Messages refused", (a) => counts(a.messages_refused))}
        ${row("Calls refused", (a) => counts(a.refused_calls))}
        ${row("Crashes / restarts", (a) => `${a.crashes} / ${a.restarts}`)}
        ${row("Peak memory", (a) => (a.peak_memory_mb === null || a.peak_memory_mb === undefined ? "–" : `${a.peak_memory_mb} MB`))}
      </tbody>
    </table></div></${Card}>
    <div class="section-title"><h2>How each agent finished</h2></div>
    <div class="finish-cards">${ids.map((id) => html`<div class="card finish">
      <div class="stat-label">${id}</div>
      ${s.agents[id].finish_summary ? html`<div class="prose">${s.agents[id].finish_summary}</div>` : html`<div class="muted">no finish summary</div>`}
    </div>`)}</div>
    <${Card} title="Who messaged whom">
      ${pairs.length ? html`<div class="graph-wrap"><${Graph} run=${run} s=${s} />
        <div class="scroll"><table class="compact">
          <thead><tr><th>From</th><th>To</th><th class="num">Messages</th></tr></thead>
          <tbody>${pairs.map(([from, to, n]) => html`<tr><td>${from}</td><td>${to}</td><td class="num">${n}</td></tr>`)}</tbody>
        </table></div></div>` : html`<${Empty}>No messages.</${Empty}>`}
    </${Card}>
    <${Card} title="Notable moments">
      ${s.notable.length ? html`<div class="notable">${s.notable.map((n) => html`<div class="note">
        <span class="meta">${[clock(n.ts), n.agent_id, n.kind].filter(Boolean).join(" · ")}</span>
        <span class="text">${n.text}</span></div>`)}</div>` : html`<${Empty}>Nothing notable.</${Empty}>`}
      ${s.notable_omitted ? html`<p class="muted small top-gap">and ${s.notable_omitted} more (see Events)</p>` : null}
    </${Card}>
  </div>`;
}
