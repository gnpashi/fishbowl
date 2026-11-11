// One experiment: its conditions in brief, its runs, more runs, analyses of all of them.
import { html, useState } from "../lib/html.js";
import { useApi } from "../lib/api.js";
import { duration, ended, plural, usd } from "../lib/format.js";
import { SERIES_MODES } from "../lib/series.js";
import { AnalysisPanel } from "../components/analysis.js";
import { addRuns, deleteExperiment, RunsTable, runsSummary } from "../components/runs.js";
import { Card, Empty, ErrorBox, Icon, Loading, Mono, PageHead } from "../components/ui.js";

function AddRuns({ experimentId }) {
  const [count, setCount] = useState(3);
  const [mode, setMode] = useState("parallel");
  return html`<${Card} title="Add runs">
    <div class="inline-form">
      <span>Add</span>
      <input id="add-count" type="number" min="1" max="100" value=${count} onInput=${(e) => setCount(e.currentTarget.value)}
        aria-label="Number of runs" class="narrow" />
      <span>run(s),</span>
      <select id="add-mode" value=${mode} onChange=${(e) => setMode(e.currentTarget.value)} aria-label="How to run them">
        ${SERIES_MODES.map(([value, label]) => html`<option value=${value}>${label}</option>`)}
      </select>
      <button type="button" class="primary" id="add-go" onClick=${() => addRuns(experimentId, Number(count), mode)}>Add</button>
    </div>
    <p class="muted small">Same conditions, new seeds (the experiment's seed plus the number of its earlier runs, plus 0, 1, …).
      Generations run one after another and start from the files of the one before.</p>
  </${Card}>`;
}

export function ExperimentView({ route }) {
  const id = route.id;
  const experiment = useApi(`/api/experiments/${id}`);
  const runs = useApi("/api/runs?view=list", { interval: 3000 });
  if (experiment.error) return html`<${PageHead} title="Experiment" back=${["#/", "Experiments"]} /><${ErrorBox} error=${experiment.error} />`;
  if (!experiment.data || !runs.data) return html`<${PageHead} title="Experiment" back=${["#/", "Experiments"]} /><${Loading} />`;
  const exp = experiment.data;
  const config = exp.config;
  const mine = runs.data.filter((r) => r.experiment_id === id);
  const sum = runsSummary(mine);
  const anyEnded = mine.some(ended);
  return html`
    <${PageHead} back=${["#/", "Experiments"]} title=${exp.name}
      subtitle=${html`<${Mono}>${exp.id}</${Mono}><span>${plural(config.agents.length, "agent")}</span>
        <span>${duration(config.duration_s)}</span><span>budget ${usd(config.budget_usd, 2)}</span>
        ${config.seed !== undefined ? html`<span>seed ${config.seed}</span>` : null}
        ${config.evaluation ? html`<span>evaluated by <${Mono}>${config.evaluation.suite}</${Mono}></span>` : null}`}
      actions=${html`
        <a class="button" id="clone" href=${`#/new/${id}`}><${Icon} name="copy" /> Clone & edit</a>
        <a class="button" href=${`#/new/yaml/${id}`} title="This experiment as YAML">YAML</a>
        ${mine.length ? html`<a class="button" id="export-experiment" download
          href=${`/api/export?runs=${encodeURIComponent(mine.map((r) => r.id).join(","))}`}><${Icon} name="download" /> Export all</a>` : null}
        <button type="button" class="danger" id="delete-experiment"
          onClick=${() => deleteExperiment(id, exp.name, () => { location.hash = "#/"; })}><${Icon} name="trash" /> Delete</button>`} />
    <div class="grid stats">
      <div class="stat"><div class="stat-label">Runs</div><div class="stat-value" id="experiment-summary">${plural(sum.count, "run")}</div>
        <div class="stat-note">${sum.live ? `${sum.live} active` : sum.queued ? `${sum.queued} queued` : "none active"}</div></div>
      <div class="stat"><div class="stat-label">Passed</div><div class="stat-value">${sum.evaluated ? `${sum.passed}/${sum.evaluated}` : "–"}</div>
        <div class="stat-note">${config.evaluation ? "of the evaluated runs" : "no evaluation"}</div></div>
      <div class="stat"><div class="stat-label">Spent</div><div class="stat-value">${usd(sum.spent)}</div>
        <div class="stat-note">all runs</div></div>
    </div>
    <${Card} title="Runs" class="flush">${mine.length ? html`<${RunsTable} runs=${mine} />` : html`<${Empty}>No runs yet: add some below.</${Empty}>`}</${Card}>
    <${AddRuns} experimentId=${id} />
    <div class="section-title"><h2>Analysis</h2><span class="muted small">of every ended run, together</span></div>
    <${AnalysisPanel} id="experiment-analysis" listPath=${`/api/experiments/${id}/analyses`}
      startPath=${`/api/experiments/${id}/analyses`} canStart=${anyEnded && !config.analysis}
      notReady=${config.analysis ? "This experiment is itself an analysis." : "Once a run has ended."}
      defaults=${{ budget: "0.20", minutes: "20" }} scope="these runs"
      intro="An analysis agent gets a copy of every ended run's export (one folder per run, with what the agents were told and how success is judged) in a sandbox of its own, and studies them together: what is the same, where and why the runs differ. It must check its claims with code and cite events; the lab checks that each cited event exists, not that the claim is right. Its cost is a run of its own."
      linkFor=${(eventId, runId) => html`<a class="cite" href=${runId ? `#/runs/${runId}` : "#"}
        title=${runId ? `Event ${eventId} of ${runId}` : ""}>[event ${eventId}]</a>`} />`;
}
