// Experiments: each one a row that opens to its runs (closed by default); runs can be
// picked for one export file, added and deleted.
import { html, useMemo, useState } from "../lib/html.js";
import { useApi } from "../lib/api.js";
import { duration, plural, usd } from "../lib/format.js";
import { addRuns, deleteExperiment, RunsTable, runsSummary } from "../components/runs.js";
import { Badge, Empty, ErrorBox, Icon, Loading, PageHead } from "../components/ui.js";

// Kept across pages and refreshes: which experiments are open, which runs are picked.
const opened = new Set();
const picked = new Set();

function ExperimentRow({ group, rerender }) {
  const { id, name, runs, isAnalysis, isPlan } = group;
  const open = opened.has(id);
  const sum = runsSummary(runs);
  const toggle = () => { open ? opened.delete(id) : opened.add(id); rerender(); };
  const allPicked = runs.length > 0 && runs.every((r) => picked.has(r.id));
  const stop = (e) => e.stopPropagation();
  return html`<div class="exp" data-experiment=${id}>
    <div class="exp-row" onClick=${(e) => { if (!e.target.closest("a, button, input")) toggle(); }}>
      <input type="checkbox" class="pick-experiment" aria-label=${`Select the runs of ${name}`} checked=${allPicked}
        disabled=${!runs.length} onClick=${stop}
        onChange=${(e) => { runs.forEach((r) => (e.currentTarget.checked ? picked.add(r.id) : picked.delete(r.id))); rerender(); }} />
      <button type="button" class="exp-toggle" aria-expanded=${String(open)} title=${open ? "Hide the runs" : "Show the runs"}
        onClick=${toggle}><${Icon} name="chevron" /></button>
      <div class="exp-main">
        <a class="exp-name" href=${`#/experiments/${id}`}>${name}</a>
        <div class="exp-meta">
          ${isAnalysis ? html`<${Badge} tone="accent">analysis</${Badge}>` : null}
          ${isPlan ? html`<${Badge} tone="accent">plan</${Badge}>` : null}
          <span>${plural(sum.count, "run")}</span>
          ${group.agents ? html`<span>${plural(group.agents, "agent")} · ${duration(group.duration)}</span>` : null}
          ${group.suite ? html`<span>suite ${group.suite}</span>` : null}
          ${sum.live ? html`<${Badge} tone="blue"><span class="pulse"></span>${sum.live} active</${Badge}>` : null}
          ${sum.queued ? html`<span>${sum.queued} queued</span>` : null}
          ${sum.evaluated ? html`<span class=${sum.passed === sum.evaluated ? "eval-ok" : ""}>${sum.passed}/${sum.evaluated} passed</span>` : null}
          <span>${usd(sum.spent)}</span>
        </div>
      </div>
      <div class="exp-actions">
        ${isAnalysis || isPlan ? null : html`<button type="button" class="small add-run" title="Add one more run to this experiment"
          onClick=${() => addRuns(id)}><${Icon} name="plus" size=${13} /> Run</button>`}
        <button type="button" class="ghost icon small danger delete-experiment" title=${`Delete ${name}`}
          aria-label=${`Delete experiment ${name}`} onClick=${() => deleteExperiment(id, name)}><${Icon} name="trash" /></button>
      </div>
    </div>
    ${open ? html`<div class="exp-runs">${runs.length
      ? html`<${RunsTable} runs=${runs} selectable picked=${picked}
          onPick=${(runId, on) => { on ? picked.add(runId) : picked.delete(runId); rerender(); }} />`
      : html`<${Empty}>No runs yet.</${Empty}>`}</div>` : null}
  </div>`;
}

export function ExperimentsView() {
  const runs = useApi("/api/runs?view=list", { interval: 3000 });
  const experiments = useApi("/api/experiments", { interval: 15000 });
  const [query, setQuery] = useState("");
  const [, setTick] = useState(0);
  const rerender = () => setTick((n) => n + 1);

  const groups = useMemo(() => {
    if (!Array.isArray(runs.data) || !Array.isArray(experiments.data)) return null;
    const byId = new Map(experiments.data.map((e) => [e.id, { id: e.id, name: e.name, created: e.created_at,
      isAnalysis: !!e.config.analysis, isPlan: !!e.config.planning, agents: e.config.agents.length, duration: e.config.duration_s,
      suite: e.config.evaluation && e.config.evaluation.suite, runs: [] }]));
    for (const run of runs.data) {
      if (!byId.has(run.experiment_id)) {
        byId.set(run.experiment_id, { id: run.experiment_id, name: run.experiment_name, created: run.created_at, runs: [] });
      }
      byId.get(run.experiment_id).runs.push(run);
    }
    for (const id of [...picked]) if (!runs.data.some((r) => r.id === id)) picked.delete(id);
    const newest = (g) => (g.runs.length ? g.runs[g.runs.length - 1].created_at : g.created) || "";
    return [...byId.values()].sort((a, b) => newest(b).localeCompare(newest(a)));
  }, [runs.data, experiments.data]);

  if (runs.error || experiments.error) return html`<${ErrorBox} error=${runs.error || experiments.error} />`;
  if (!groups) return html`<${PageHead} title="Experiments" /><${Loading} />`;
  const shown = query ? groups.filter((g) => g.name.toLowerCase().includes(query.toLowerCase())) : groups;
  const live = runs.data.filter((r) => ["starting", "running", "paused", "stopping"].includes(r.state)).length;
  return html`
    <${PageHead} title="Experiments"
      subtitle=${html`<span>${plural(groups.length, "experiment")}</span><span>${plural(runs.data.length, "run")}</span>
        ${live ? html`<span class="badge tone-blue"><span class="pulse"></span>${live} running now</span>` : null}`}
      actions=${html`<input type="search" class="search-input" placeholder="Find an experiment" value=${query}
          onInput=${(e) => setQuery(e.currentTarget.value)} aria-label="Find an experiment" />
        <a class="button primary" href="#/new" id="new-run"><${Icon} name="plus" /> New experiment</a>`} />
    ${shown.length
      ? html`<div class="exp-list">${shown.map((g) => html`<${ExperimentRow} key=${g.id} group=${g} rerender=${rerender} />`)}</div>`
      : html`<div class="card"><${Empty} action=${html`<a class="button primary" href="#/new">New experiment</a>`}>
          ${groups.length ? "No experiment matches." : "No experiments yet."}</${Empty}></div>`}
    ${picked.size ? html`<div class="selection-bar">
      <span>${plural(picked.size, "run")} selected</span>
      <a class="button primary" id="export-selected" download href=${`/api/export?runs=${encodeURIComponent([...picked].join(","))}`}>
        <${Icon} name="download" /> Export ${plural(picked.size, "run")} (one file)</a>
      <button type="button" class="ghost" onClick=${() => { picked.clear(); rerender(); }}>Clear</button>
    </div>` : null}`;
}
