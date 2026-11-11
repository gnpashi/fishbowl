// Compare experiments: each one's finished runs as mean ± sd, N and a 95% CI, and for every
// pair a permutation test adjusted for the number of tests (Holm).
import { html, useMemo, useState } from "../lib/html.js";
import { useApi } from "../lib/api.js";
import { duration, plural, seriesLabel } from "../lib/format.js";
import { Card, Empty, ErrorBox, Loading, PageHead } from "../components/ui.js";

const FMT = {
  success: (v) => `${Math.round(v * 100)}%`, score: (v) => `${Math.round(v * 100)}%`,
  cost_usd: (v) => `$${v.toFixed(4)}`, elapsed_s: (v) => duration(v),
  llm_calls: (v) => v.toFixed(1), messages_sent: (v) => v.toFixed(1),
};
const LABELS = { success: "success rate", score: "score", cost_usd: "cost", elapsed_s: "time", llm_calls: "model calls", messages_sent: "messages" };
const METRICS = ["success", "score", "cost_usd", "elapsed_s", "llm_calls", "messages_sent"];

function Cell({ metric, stat }) {
  if (!stat || stat.n === 0 || stat.mean === null) return html`<td class="muted">–</td>`;
  const f = FMT[metric];
  return html`<td><span class="num-strong">${f(stat.mean)}</span>${stat.sd !== null ? html`<span class="muted"> ± ${f(stat.sd)}</span>` : null}
    <div class="muted small">N = ${stat.n}${stat.ci ? ` · 95% CI ${f(stat.ci[0])}–${f(stat.ci[1])}` : ""}</div></td>`;
}

function Differences({ ids }) {
  const path = ids.length >= 2 ? `/api/comparison?tests=true&experiments=${ids.join(",")}` : null;
  const r = useApi(path);
  if (!path) return null;
  if (r.error) return html`<${ErrorBox} error=${`Cannot test: ${r.error.message}`} />`;
  if (!r.data) return html`<${Loading} label="Testing the differences…" />`;
  const tests = r.data.differences;
  if (!tests.length) return null;
  return html`<${Card} title="Differences" class="flush" id="differences">
    <p class="muted small pad-x">Each pair, each measure: the difference of means and a permutation test (p: how often a random
      relabelling of the runs gives a difference at least this big). p is adjusted for the ${tests.length} tests shown (Holm),
      so a few small p-values do not appear by luck alone.</p>
    <div class="scroll"><table class="comparison">
      <thead><tr><th>Experiments</th><th>Measure</th><th>Difference (second − first)</th><th class="num">p</th><th class="num">p adjusted</th><th></th></tr></thead>
      <tbody>${tests.map((t) => html`<tr>
        <td>${t.a_name} → ${t.b_name}<div class="muted small">N = ${t.n_a} vs ${t.n_b}</div></td>
        <td>${LABELS[t.metric] || t.metric}</td>
        <td>${t.difference > 0 ? "+" : ""}${FMT[t.metric](t.difference)}</td>
        <td class="num">${t.p.toFixed(3)}</td><td class="num">${t.p_adjusted.toFixed(3)}</td>
        <td>${t.p_adjusted < 0.05 ? html`<span class="eval-ok">unlikely to be chance</span>`
          : html`<span class="muted">${t.n_a < 5 || t.n_b < 5 ? "could be chance (few runs)" : "could be chance"}</span>`}</td>
      </tr>`)}</tbody>
    </table></div>
  </${Card}>`;
}

export function CompareView() {
  const rows = useApi("/api/comparison", { maxAge: 5000 });
  const [hidden, setHidden] = useState(() => new Set());
  const [open, setOpen] = useState(() => new Set());
  const shown = useMemo(() => (rows.data || []).filter((r) => !hidden.has(r.experiment_id)), [rows.data, hidden]);
  const head = html`<${PageHead} title="Compare experiments"
    subtitle="Finished runs of each experiment: mean ± standard deviation, N and a 95% confidence interval (where the true mean probably lies; wide with few runs). Click a row for its runs. A difference is a starting point: check the test below, the conditions, and what the agents actually did." />`;
  if (rows.error) return html`${head}<${ErrorBox} error=${rows.error} />`;
  if (!rows.data) return html`${head}<${Loading} />`;
  if (!rows.data.length) return html`${head}<div class="card"><${Empty}>No finished runs yet.</${Empty}></div>`;
  const toggle = (set, setter, id) => { const next = new Set(set); next.has(id) ? next.delete(id) : next.add(id); setter(next); };
  return html`${head}
    <div class="pick-list">${rows.data.map((r) => html`<label class=${`pick-chip${hidden.has(r.experiment_id) ? "" : " on"}`}>
      <input type="checkbox" data-exp=${r.experiment_id} checked=${!hidden.has(r.experiment_id)}
        onChange=${() => toggle(hidden, setHidden, r.experiment_id)} /> ${r.name}</label>`)}</div>
    ${shown.length ? html`<div class="card flush"><div class="scroll"><table class="comparison" id="comparison">
      <thead><tr><th>Experiment</th><th>Conditions</th><th class="num">Runs</th>${METRICS.map((m) => html`<th>${LABELS[m]}</th>`)}</tr></thead>
      <tbody>${shown.map((r) => html`
        <tr key=${r.experiment_id} class="clickable" onClick=${() => toggle(open, setOpen, r.experiment_id)}>
          <td><strong>${r.name}</strong></td>
          <td class="muted small">${plural(r.agents, "agent")}, ${plural(r.channels, "channel")}, $${r.budget_usd}, ${duration(r.duration_s)}${r.suite ? `, ${r.suite}` : ""}</td>
          <td class="num">${r.runs.length}</td>
          ${METRICS.map((m) => html`<${Cell} metric=${m} stat=${r.metrics[m]} />`)}
        </tr>
        ${open.has(r.experiment_id) ? r.runs.map((run) => html`<tr class="sub" key=${run.run_id}>
          <td><a href=${`#/runs/${run.run_id}`}>${run.run_id}</a></td>
          <td class="muted small">${[seriesLabel(run.series), run.end_reason].filter(Boolean).join(" · ")}</td><td></td>
          <td>${run.success === null ? "–" : run.success ? html`<span class="eval-ok">✓</span>` : html`<span class="eval-bad">✗</span>`}</td>
          <td>${run.score === null ? "–" : `${Math.round(run.score * 100)}%`}</td>
          <td>$${run.cost_usd.toFixed(4)}</td><td>${duration(run.elapsed_s)}</td><td>${run.llm_calls}</td><td>${run.messages_sent}</td>
        </tr>`) : null}`)}</tbody>
    </table></div></div>` : html`<div class="card"><${Empty}>Pick experiments above.</${Empty}></div>`}
    <${Differences} ids=${shown.map((r) => r.experiment_id)} />`;
}
