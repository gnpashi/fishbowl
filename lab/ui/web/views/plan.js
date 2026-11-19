// The planner: describe an experiment in plain words (and pick analysts' reports to learn
// from); an agent writes the design (YAML) in a run of its own, the lab checks it while it
// works, and you open it in New run to read, change and start. It never starts anything.
import { html, useState } from "../lib/html.js";
import { invalidate, post, useApi } from "../lib/api.js";
import { time } from "../lib/format.js";
import { go } from "../lib/router.js";
import { ModelSelect } from "../components/analysis.js";
import { Markdown } from "../components/markdown.js";
import { attempt, Card, Empty, ErrorBox, Loading, Mono, PageHead, StateBadge } from "../components/ui.js";

const MODEL_KEY = "fishbowl.planner.model";

function remembered() {
  try { return localStorage.getItem(MODEL_KEY); } catch { return null; }
}

function remember(model) {
  try { localStorage.setItem(MODEL_KEY, model); } catch { /* private mode: not kept */ }
}

function ReportPicker({ chosen, setChosen }) {
  const reports = useApi("/api/reports", { maxAge: 10000 });
  if (reports.error) return html`<${ErrorBox} error=${`Cannot load the reports: ${reports.error.message}`} />`;
  if (!reports.data) return html`<${Loading} />`;
  if (!reports.data.length) return html`<p class="muted small">No analysts' reports yet.</p>`;
  const toggle = (id, on) => setChosen(on ? [...chosen, id] : chosen.filter((x) => x !== id));
  return html`<div class="report-picks" id="plan-reports">${reports.data.slice(0, 40).map((r) => html`
    <label class="check" key=${r.id}><input type="checkbox" value=${r.id} checked=${chosen.includes(r.id)}
      disabled=${!chosen.includes(r.id) && chosen.length >= 10} onChange=${(e) => toggle(r.id, e.currentTarget.checked)} />
      <span>${r.experiment_name} <span class="hint">${time(r.ended_at)} · <a href=${`#/runs/${r.id}`}>${r.id}</a></span></span></label>`)}
  </div>`;
}

export function PlanView({ route }) {
  const reviseOf = route.reviseOf || null;
  const previous = useApi(reviseOf ? `/api/runs/${reviseOf}/plan` : null);
  const plans = useApi("/api/plans", { interval: 10000 });
  const [request, setRequest] = useState("");
  const [feedback, setFeedback] = useState("");
  const [chosen, setChosen] = useState(null);
  const [model, setModel] = useState(remembered() || "deepseek-v4-pro");
  const [budget, setBudget] = useState("0.50");
  const [minutes, setMinutes] = useState("20");
  const [busy, setBusy] = useState(false);
  if (reviseOf && previous.error) return html`<${PageHead} title="Revise a plan" back=${["#/plan", "Plan"]} /><${ErrorBox} error=${previous.error} />`;
  if (reviseOf && !previous.data) return html`<${PageHead} title="Revise a plan" back=${["#/plan", "Plan"]} /><${Loading} />`;
  const picks = chosen !== null ? chosen : (previous.data ? previous.data.reports : []);

  const start = async () => {
    setBusy(true);
    remember(model);
    const got = await attempt(() => post("/api/plans", {
      request: request.trim() || null, reports: picks, model, budget_usd: Number(budget),
      duration_s: Math.round(Number(minutes) * 60), revise_of: reviseOf, feedback: feedback.trim() || null,
    }), "Planner queued", "Not started");
    setBusy(false);
    if (got) { invalidate("/api/plans", "/api/runs"); go(`#/runs/${got.id}`); }
  };
  const ready = reviseOf ? true : request.trim().length > 0;
  return html`<${PageHead} title=${reviseOf ? "Revise a plan" : "Plan an experiment"} back=${["#/", "Experiments"]} />
    <${Card} title=${reviseOf ? html`Revise <a href=${`#/runs/${reviseOf}`}><${Mono}>${reviseOf}</${Mono}></a>` : "Describe the experiment"} id="plan-form">
      <p class="muted small">A planner agent turns this into a design (YAML), in a sandbox of its own: it gets the design
        format, the example designs, the evaluation suites (never their hidden tests), the models and their prices, and the
        reports you pick. While it works the lab checks its design, as New run does, and tells it what to fix. It never
        creates or starts anything: you open its design in New run, read it, change it and start it. Its cost is a run of
        its own (a machine too, when agents run on cloud workers).</p>
      <div class="form-grid">
        ${reviseOf ? html`<div class="field wide"><span>The request</span><p class="plan-request">${previous.data.request}</p></div>
          <label class="field wide">What to change <span class="hint">the planner gets its design, the lab's check and this</span>
            <textarea id="plan-feedback" value=${feedback} onInput=${(e) => setFeedback(e.currentTarget.value)}
              placeholder="e.g. use 20 agents, not 50; give every agent 150 steps"></textarea></label>`
          : html`<label class="field wide">The experiment <span class="hint">plain words, any language</span>
            <textarea id="plan-request" rows="7" value=${request} onInput=${(e) => setRequest(e.currentTarget.value)}
              placeholder="e.g. Rerun the ring with 150 steps, and add a third condition: the same ring with one extra bridge across it. One run each, $5 at most per run."></textarea></label>`}
        <div class="field wide"><span>Analysts' reports to learn from <span class="hint">up to 10</span></span>
          <${ReportPicker} chosen=${picks} setChosen=${setChosen} /></div>
        <label class="field">Model <span class="hint">a stronger model plans better</span>
          <${ModelSelect} id="plan-model" value=${model} onChange=${setModel} /></label>
        <label class="field">Budget (USD) <input id="plan-budget" type="number" min="0.01" max="5" step="0.01"
          value=${budget} onInput=${(e) => setBudget(e.currentTarget.value)} /></label>
        <label class="field">Minutes <input id="plan-minutes" type="number" min="1" max="120" step="1"
          value=${minutes} onInput=${(e) => setMinutes(e.currentTarget.value)} /></label>
      </div>
      <div class="actions top-gap">
        <button type="button" class="primary" id="plan-start" disabled=${!ready || busy} onClick=${start}>Start the planner</button>
      </div>
    </${Card}>
    <div class="section-title"><h2>Plans</h2></div>
    ${plans.data && plans.data.length ? html`<${Card} id="plan-list"><table class="table"><tbody>
        ${plans.data.map((p) => html`<tr key=${p.id}><td><a href=${`#/runs/${p.id}`}><${Mono}>${p.id}</${Mono}></a></td>
          <td><${StateBadge} state=${p.state} /></td><td class="plan-request-cell">${p.request}</td>
          <td class="muted small">${time(p.created_at)}</td></tr>`)}
      </tbody></table></${Card}>`
      : html`<${Card}><${Empty}>No plans yet.</${Empty}></${Card}>`}`;
}

// A planner run's page: its design, the lab's check, its notes; open the design in New run.
export function PlanResult({ run }) {
  const live = !["finished", "failed"].includes(run.state);
  const got = useApi(`/api/runs/${run.id}/plan`, { interval: live ? 4000 : 0 });
  const data = got.data;
  if (got.error) return html`<${ErrorBox} error=${`Cannot load the design: ${got.error.message}`} />`;
  if (!data) return html`<${Loading} />`;
  const check = data.check;
  return html`<${Card} id="plan-result">
    <p class="muted">${data.live ? "The planner is still working: this updates every few seconds." : "The planner has ended."}</p>
    <p class="plan-request">${data.request}</p>
    ${data.feedback ? html`<p class="muted small">Changes asked: ${data.feedback}</p>` : null}
    ${data.reports.length ? html`<p class="muted small">Reports given: ${data.reports.map((r) => html`<a href=${`#/runs/${r}`}>${r}</a> `)}</p>` : null}
    <div id="plan-check">${!check ? html`<p class="muted">No design.yaml yet.</p>`
      : check.ok ? html`<p class="eval-ok">Valid: ${check.agents} agents, ${check.repetitions} run(s), $${check.budget_usd} per run</p>`
      : html`<div><p class="eval-bad">Not valid yet:</p><ul class="error">${check.errors.map((e) => html`<li>${e}</li>`)}</ul></div>`}</div>
    ${data.design ? html`<div class="actions">
        <a class="button primary" id="plan-open" href=${`#/new/plan/${run.id}`}>Open in New run</a>
        ${!data.live ? html`<a class="button" id="plan-revise" href=${`#/plan/${run.id}`}>Revise…</a>` : null}
      </div>
      <pre class="plan-yaml" id="plan-yaml">${data.design}</pre>` : null}
    ${data.notes ? html`<h3>The planner's notes</h3><${Markdown} class="plan-notes" text=${data.notes} />` : null}
  </${Card}>`;
}
