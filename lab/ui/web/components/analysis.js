// Analyses: an agent that studies an ended run, or a whole experiment, in a run of its own
// and writes a report citing events; the lab checks each citation exists.
import { html, useState } from "../lib/html.js";
import { invalidate, post, useApi } from "../lib/api.js";
import { usd } from "../lib/format.js";
import { CitationCheck, Report } from "./markdown.js";
import { attempt, Card, Empty, Mono, StateBadge } from "./ui.js";

export function ModelSelect({ value, onChange, id }) {
  const { data } = useApi("/api/models", { maxAge: 60000 });
  return html`<select id=${id} value=${value} onChange=${(e) => onChange(e.currentTarget.value)}>
    ${(data || []).map((m) => html`<option value=${m.name}>${m.name} ($${m.price_in_per_m}/$${m.price_out_per_m} per M)</option>`)}
  </select>`;
}

export function AnalysisPanel({ listPath, startPath, canStart, notReady, intro, defaults, linkFor, scope, id }) {
  const analyses = useApi(listPath, { interval: 5000 });
  const [question, setQuestion] = useState("");
  const [model, setModel] = useState("deepseek-flash");
  const [budget, setBudget] = useState(defaults.budget);
  const [minutes, setMinutes] = useState(defaults.minutes);
  const [busy, setBusy] = useState(false);
  const start = async () => {
    setBusy(true);
    const done = await attempt(() => post(startPath, {
      question: question.trim() || null, model, budget_usd: Number(budget), duration_s: Math.round(Number(minutes) * 60),
    }), "Analysis queued", "Not started");
    if (done) { invalidate(listPath, "/api/runs"); setQuestion(""); }
    setBusy(false);
  };
  const list = analyses.data || [];
  return html`<div class="analyses" id=${id}>
    <${Card} title="Ask an analysis agent">
      <p class="muted small">${intro}</p>
      <div class="form-grid">
        <label class="field wide">Question <span class="hint">optional: answered first</span>
          <textarea id="analysis-question" value=${question} onInput=${(e) => setQuestion(e.currentTarget.value)}
            placeholder="e.g. why did agent-2 stop sending messages?"></textarea></label>
        <label class="field">Model <${ModelSelect} id="analysis-model" value=${model} onChange=${setModel} /></label>
        <label class="field">Budget (USD) <input id="analysis-budget" type="number" min="0.01" max="5" step="0.01"
          value=${budget} onInput=${(e) => setBudget(e.currentTarget.value)} /></label>
        <label class="field">Minutes <input id="analysis-minutes" type="number" min="1" max="120" step="1"
          value=${minutes} onInput=${(e) => setMinutes(e.currentTarget.value)} /></label>
      </div>
      <div class="actions top-gap">
        <button type="button" class="primary" id="analysis-start" disabled=${!canStart || busy} onClick=${start}>
          ${canStart ? "Start analysis" : "Start analysis"}</button>
        ${!canStart && notReady ? html`<span class="muted small">${notReady}</span>` : null}
      </div>
    </${Card}>
    ${list.length ? list.map((a) => html`<${Card} key=${a.run_id} class="analysis"
        title=${html`<a href=${`#/runs/${a.run_id}`}><${Mono}>${a.run_id}</${Mono}></a>`}
        actions=${html`<${StateBadge} state=${a.state} /><span class="muted small">${a.model}${a.budget ? ` · ${usd(a.budget.spent_usd)} of ${usd(a.budget.budget_usd, 2)}` : ""}</span>`}>
        ${a.question ? html`<p class="muted">Question: ${a.question}</p>` : null}
        <div><${CitationCheck} citations=${a.citations} scope=${scope} /></div>
        ${a.report !== null
          ? html`<${Report} text=${a.report} citations=${a.citations} link=${linkFor} />`
          : html`<p class="muted">${a.state === "finished" || a.state === "failed"
              ? "No report: the agent did not write report.md." : "Working… the report appears as the agent writes it (open its run to follow)."}</p>`}
      </${Card}>`)
      : analyses.data ? html`<div class="card"><${Empty}>${scope === "these runs" ? "No analyses of this experiment yet." : "No analyses yet."}</${Empty}></div>` : null}
  </div>`;
}
