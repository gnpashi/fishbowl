// A table of runs (an experiment's, in the list and on its page), and the actions on them.
import { html } from "../lib/html.js";
import { del, invalidate, post } from "../lib/api.js";
import { ago, duration, ended, runDuration, seriesLabel } from "../lib/format.js";
import { seriesBody } from "../lib/series.js";
import { attempt, EvalBadge, Icon, Mono, SpentBar, StateBadge } from "./ui.js";

export async function deleteRun(run, after) {
  if (!confirm(`Delete run ${run.id}? It disappears from the lists and Compare. The recorded events are kept.`)) return;
  if (await attempt(() => del(`/api/runs/${run.id}`), `Deleted ${run.id}`, "Not deleted")) {
    invalidate("/api/runs", "/api/experiments");
    if (after) after();
  }
}

export async function deleteExperiment(id, name, after) {
  if (!confirm(`Delete experiment "${name}" and all its runs? It disappears from the lists and Compare. The recorded events are kept.`)) return;
  if (await attempt(() => del(`/api/experiments/${id}`), `Deleted ${name}`, "Not deleted")) {
    invalidate("/api/runs", "/api/experiments");
    if (after) after();
  }
}

// N more runs of an experiment, in it (their seeds continue from its earlier runs).
export async function addRuns(experimentId, count = 1, modeValue = "parallel") {
  const done = await attempt(() => post(`/api/experiments/${experimentId}/series`, seriesBody(count, modeValue)),
    count === 1 ? "Run added" : `${count} runs added`, "Not added");
  if (done) invalidate("/api/runs");
  return done;
}

export const exportLink = (href, label) => html`<a class="button ghost icon small icon-button" href=${href} download
  title=${label} aria-label=${label} onClick=${(e) => e.stopPropagation()}><${Icon} name="download" /></a>`;

export function RunsTable({ runs, picked, onPick, selectable = false }) {
  return html`<div class="scroll"><table class="runs">
    <thead><tr>
      ${selectable ? html`<th class="pick"><span class="sr-only">Select</span></th>` : null}
      <th>Run</th><th>State</th><th class="opt num">Agents</th><th>Result</th>
      <th class="opt">Started</th><th class="opt num">Time</th><th>Spent</th><th class="pick"><span class="sr-only">Actions</span></th>
    </tr></thead>
    <tbody>${runs.map((run, i) => html`<tr key=${run.id} class=${`clickable in-experiment${picked && picked.has(run.id) ? " picked" : ""}`}
        onClick=${() => { location.hash = `#/runs/${run.id}`; }}>
      ${selectable ? html`<td class="pick"><input type="checkbox" class="pick-run" data-run=${run.id}
        aria-label=${`Select ${run.id} for export`} checked=${picked.has(run.id)}
        onClick=${(e) => e.stopPropagation()} onChange=${(e) => onPick(run.id, e.currentTarget.checked)} /></td>` : null}
      <td class="run-cell"><a href=${`#/runs/${run.id}`} onClick=${(e) => e.stopPropagation()}>#${i + 1}</a>
        ${" "}<${Mono}>${run.id}</${Mono}>${run.series ? html` <span class="muted small">${seriesLabel(run.series)}</span>` : null}</td>
      <td><${StateBadge} state=${run.state} />${run.end_reason ? html` <span class="muted small">${run.end_reason}</span>` : null}</td>
      <td class="opt num">${typeof run.agents === "number" ? run.agents : run.agents.length}</td>
      <td><${EvalBadge} evaluation=${run.evaluation} /></td>
      <td class="opt muted" title=${run.started_at || run.created_at}>${ago(run.started_at || run.created_at)}</td>
      <td class="opt num">${duration(runDuration(run))}</td>
      <td><${SpentBar} budget=${run.budget} /></td>
      <td class="pick nowrap">${exportLink(`/api/runs/${run.id}/export`, `Export ${run.id}`)}
        ${ended(run) ? html`<button type="button" class="ghost icon small danger delete-run" title=${`Delete ${run.id}`}
          aria-label=${`Delete ${run.id}`} onClick=${(e) => { e.stopPropagation(); deleteRun(run); }}><${Icon} name="trash" /></button>` : null}</td>
    </tr>`)}</tbody>
  </table></div>`;
}

// An experiment's runs in one line: count, how many passed, what they cost.
export function runsSummary(runs) {
  const evaluated = runs.filter((r) => r.evaluation && r.evaluation.status === "done");
  const passed = evaluated.filter((r) => r.evaluation.success).length;
  const spent = runs.reduce((t, r) => t + ((r.budget && r.budget.spent_usd) || 0), 0);
  return { count: runs.length, evaluated: evaluated.length, passed, spent,
    live: runs.filter((r) => ["starting", "running", "paused", "stopping"].includes(r.state)).length,
    queued: runs.filter((r) => r.state === "queued").length };
}
