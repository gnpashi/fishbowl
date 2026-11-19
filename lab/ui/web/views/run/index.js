// One run: its state and controls, what it cost, its agents, and tabs for everything that
// happened in it. Events (big) load only when a tab that shows them is opened.
import { html, useEffect, useRef, useState } from "../../lib/html.js";
import { api, invalidate, load, post, useApi } from "../../lib/api.js";
import { duration, ended, runDuration, time, usd } from "../../lib/format.js";
import { SERIES_MODES, seriesBody } from "../../lib/series.js";
import { deleteRun } from "../../components/runs.js";
import { attempt, Card, ErrorBox, Icon, Loading, Mono, PageHead, SpentBar, StateBadge } from "../../components/ui.js";
import { closeRunEvents, useRunEvents } from "./events-store.js";
import { groupName } from "./common.js";
// (Summary, Timeline, Conversation, Messages, Files and Notes are no longer on the page,
// by the user's choice, Nov 19, 2026: the export holds the whole record. Their components
// are kept in this folder, to bring back if missed.)
import { Evaluation } from "./summary.js";
import { EventsTab, SearchTab } from "./tabs.js";
import { RunAnalysisTab, ReportTab } from "./report.js";
import { PlanResult } from "../plan.js";

const CONTROLS = {
  queued: ["stop"], starting: ["stop", "kill"], running: ["pause", "stop", "kill"], paused: ["resume", "stop", "kill"],
};
const CONTROL_ICONS = { pause: "pause", resume: "play", stop: "stop", kill: "x" };
const RISKY = { stop: "Stop this run? Agents get a few seconds, then are killed.", kill: "Kill this run now?" };

async function control(run, action) {
  if (RISKY[action] && !confirm(RISKY[action])) return;
  const next = await attempt(() => post(`/api/runs/${run.id}/${action}`), null, `${action} failed`);
  if (next) {
    attempt(async () => next, `Run ${next.state}`);
    invalidate(`/api/runs/${run.id}`, "/api/runs?");
  }
}

async function runAgain(run) {
  const next = await attempt(() => post(`/api/experiments/${run.experiment_id}/runs`), null, "Run again failed");
  if (next) {
    invalidate("/api/runs");
    location.hash = `#/runs/${next.id}`;
  }
}

function RepeatPanel({ run }) {
  const [count, setCount] = useState(3);
  const [mode, setMode] = useState("parallel");
  const go = async () => {
    const done = await attempt(() => post(`/api/experiments/${run.experiment_id}/series`, seriesBody(Number(count), mode)),
      "Runs added", "Repeat failed");
    if (done) { invalidate("/api/runs"); location.hash = "#/"; }
  };
  return html`<${Card} class="panel">
    <div class="inline-form">
      <span>Run this experiment</span>
      <input type="number" id="repeat-count" class="narrow" min="1" max="100" value=${count}
        onInput=${(e) => setCount(e.currentTarget.value)} aria-label="Repetitions" />
      <span>more times,</span>
      <select id="repeat-mode" value=${mode} onChange=${(e) => setMode(e.currentTarget.value)} aria-label="How to run them">
        ${SERIES_MODES.map(([value, label]) => html`<option value=${value}>${label}</option>`)}
      </select>
      <button type="button" class="primary" id="repeat-go" onClick=${go}>Start</button>
    </div>
    <p class="muted small">Repetition i runs with the experiment's seed + i. Generations run one after another; each agent
      starts with the files left by the generation before (its own predecessor's, or the best scorer's when the experiment
      has an evaluation), plus the shared files.</p>
  </${Card}>`;
}

const showValue = (v) => (v === "(none)" ? "—" : typeof v === "string" ? v : JSON.stringify(v));

function ComparePanel({ run }) {
  const runs = useApi("/api/runs?view=list", { maxAge: 10000 });
  const [other, setOther] = useState("");
  const [result, setResult] = useState(null);
  const pick = async (id) => {
    setOther(id);
    setResult(null);
    if (!id) return;
    const r = await attempt(() => api(`/api/compare?a=${run.id}&b=${id}`), null, "Compare failed");
    if (r) setResult(r);
  };
  const others = (runs.data || []).filter((r) => r.id !== run.id).slice().reverse();
  return html`<${Card} class="panel">
    <div class="inline-form">
      <span>Compare this run's conditions with</span>
      <select id="compare-with" value=${other} onChange=${(e) => pick(e.currentTarget.value)} aria-label="Run to compare with">
        <option value="">choose a run…</option>
        ${others.map((r) => html`<option value=${r.id}>${r.experiment_name || r.experiment_id} · ${r.id}${r.series ? ` · ${r.series.index + 1}/${r.series.of}` : ""}</option>`)}
      </select>
    </div>
    ${result ? (result.differences.length
      ? html`<div class="scroll"><table class="diff" id="compare-result">
          <thead><tr><th>Condition</th><th>This run</th><th>${result.b}</th></tr></thead>
          <tbody>${result.differences.map((d) => html`<tr><td class="path"><${Mono}>${d.path}</${Mono}></td>
            <td><pre>${showValue(d.a)}</pre></td><td><pre>${showValue(d.b)}</pre></td></tr>`)}</tbody>
        </table></div>`
      : html`<p id="compare-result">Same conditions: no difference in agents, time, budget, channels, seed or lab version.</p>`) : null}
  </${Card}>`;
}

function PaceStat({ burn }) {
  if (!burn) {
    return html`<div class="stat" data-burn=""><div class="stat-label">Pace</div><div class="stat-value muted">–</div>
      <div class="stat-note">after the first minute</div></div>`;
  }
  const lasts = burn.budget_lasts_s;
  const note = burn.final ? "average over the run"
    : lasts === null ? "no spending yet"
    : burn.budget_runs_out_first ? `budget runs out in ${duration(lasts)}, before the time limit`
    : `budget lasts ${duration(lasts)} at this pace`;
  return html`<div class=${`stat${!burn.final && burn.budget_runs_out_first ? " warn" : ""}`} data-burn="">
    <div class="stat-label">Pace</div><div class="stat-value">${usd(burn.usd_per_hour)}/h</div>
    <div class="stat-note">${note}</div></div>`;
}

function Subtitle({ run, experiment }) {
  const s = run.series;
  const cloned = experiment && experiment.config.cloned_from;
  return html`<${Mono}>${run.id}</${Mono}>
    <a href=${`#/experiments/${run.experiment_id}`} id="experiment-link">experiment</a>
    ${run.end_reason ? html`<span>ended: ${run.end_reason}</span>` : null}
    ${s ? (s.mode === "generations"
      ? html`<span>generation ${s.index + 1} of ${s.of}${s.parent ? html` (from <a href=${`#/runs/${s.parent}`}>${s.parent}</a>)` : null}</span>`
      : html`<span>repetition ${s.index + 1} of ${s.of}</span>`) : null}
    ${run.seed !== null && run.seed !== undefined ? html`<span>seed ${run.seed}</span>` : null}
    ${cloned ? html`<span>cloned from <a href=${`#/experiments/${cloned}`}>${cloned}</a></span>` : null}`;
}

function AgentsTable({ run }) {
  return html`<${Card} title="Agents" class="flush"><div class="scroll"><table class="agents">
    <thead><tr><th>Agent</th><th class="opt">Group</th><th>State</th><th class="opt num">Restarts</th><th class="opt num">Exit</th><th>Spent</th></tr></thead>
    <tbody>${run.agents.map((a) => html`<tr key=${a.agent_id}>
      <td class="nowrap"><${Mono}>${a.agent_id}</${Mono}></td><td class="muted opt">${groupName(run, a)}</td>
      <td><${StateBadge} state=${a.state} /></td><td class="opt num">${a.restarts}</td>
      <td class="opt num">${a.exit_code ?? "–"}</td><td><${SpentBar} budget=${a.budget} /></td>
    </tr>`)}</tbody>
  </table></div></${Card}>`;
}

export function RunView({ route }) {
  const id = route.id;
  const runPath = `/api/runs/${id}`;
  const runApi = useApi(runPath, { interval: 5000 });
  const run = runApi.data;
  const experiment = useApi(run ? `/api/experiments/${run.experiment_id}` : null);
  const live = run && !ended(run);
  const summary = useApi(run ? `/api/runs/${id}/summary` : null, { interval: live ? 10000 : 0 });
  const notes = useApi(`/api/runs/${id}/annotations`);
  const analyses = useApi(run && !run.analysis_of && !run.analysis_of_experiment && !run.plan ? `/api/runs/${id}/analyses` : null, { interval: 10000 });

  const isAnalysis = !!(run && (run.analysis_of || run.analysis_of_experiment));
  const [panel, setPanel] = useState(null);
  const [focus, setFocus] = useState(null);  // an event to show in Details: {id, n}
  // Details (every event, search) loads the events only once opened: they can be many MB.
  const [details, setDetails] = useState(false);
  // (once opened, they stay loaded and streaming while you are on the page)
  const [everOpened, setEverOpened] = useState(false);
  if (details && !everOpened) setEverOpened(true);
  const events = useRunEvents(id, details || everOpened);
  const detailsRef = useRef(null);

  // The live stream tells when the run or its agents changed: refresh the run.
  const seen = useRef(0);
  const runTimer = useRef(null);
  useEffect(() => {
    const list = events.events;
    if (seen.current > list.length) seen.current = 0;
    let runChanged = false;
    for (let i = seen.current; i < list.length; i += 1) {
      if (/^(run|agent|budget)\./.test(list[i].type)) runChanged = true;
    }
    const wasLoaded = seen.current > 0;
    seen.current = list.length;
    if (!wasLoaded || events.status !== "ready") return;
    if (runChanged && !runTimer.current) {
      runTimer.current = setTimeout(() => { runTimer.current = null; load(runPath); }, 1000);
    }
  }, [events.version]);
  useEffect(() => () => { closeRunEvents(id); clearTimeout(runTimer.current); }, [id]);

  if (runApi.error) return html`<${PageHead} title="Run" back=${["#/", "Experiments"]} /><${ErrorBox} error=${runApi.error} />`;
  if (!run) return html`<${PageHead} title="Run" back=${["#/", "Experiments"]} /><${Loading} />`;

  const exp = experiment.data;
  // A cited [event N] opens Details on that event.
  const showEvent = (eventId) => {
    setDetails(true);
    setFocus({ id: eventId, n: Date.now() });
    if (detailsRef.current) detailsRef.current.scrollIntoView({ block: "start" });
  };
  const ready = events.status === "ready";
  const calls = ready ? events.events.filter((e) => e.type === "llm.response").length
    : summary.data ? summary.data.totals.calls : "…";
  const noteList = notes.data || [];
  const ctx = { run, exp, events, notes: noteList, showEvent, focus, summary, analyses };
  const detailsBody = !details && !everOpened ? null
    : events.status === "error" ? html`<${ErrorBox} error=${`Cannot load the events: ${events.error && events.error.message}`} />`
    : !ready ? html`<div id="events-loading"><${Loading} label=${`Loading events…${events.events.length ? ` (${events.events.length} so far)` : ""}`} /></div>`
    : html`<${SearchTab} ...${ctx} /><${EventsTab} ...${ctx} />`;

  const buttons = CONTROLS[run.state] || [];
  const togglePanel = (name) => setPanel(panel === name ? null : name);
  return html`
    <${PageHead} back=${[`#/experiments/${run.experiment_id}`, run.experiment_name || "Experiment"]}
      title=${html`${run.experiment_name || (exp && exp.name) || run.id} <${StateBadge} state=${run.state} />`}
      subtitle=${html`<${Subtitle} run=${run} experiment=${exp} />`}
      actions=${html`
        ${buttons.map((action) => html`<button type="button" data-action=${action}
          class=${action === "stop" || action === "kill" ? "danger" : "primary"} onClick=${() => control(run, action)}>
          <${Icon} name=${CONTROL_ICONS[action]} size=${13} /> ${action[0].toUpperCase() + action.slice(1)}</button>`)}
        <button type="button" data-action="again" onClick=${() => runAgain(run)}><${Icon} name="play" size=${12} /> Run again</button>
        <button type="button" data-action="repeat" aria-expanded=${String(panel === "repeat")}
          onClick=${() => togglePanel("repeat")}><${Icon} name="repeat" /> Repeat…</button>
        <button type="button" data-action="compare" aria-expanded=${String(panel === "compare")}
          onClick=${() => togglePanel("compare")}><${Icon} name="compare" /> Compare…</button>
        <a class="button" id="clone" href=${`#/new/${run.experiment_id}`}><${Icon} name="copy" /> Clone & edit</a>
        <a class="button" id="edit-yaml" href=${`#/new/yaml/${run.experiment_id}`} title="This experiment as YAML">YAML</a>
        <a class="button icon" href=${`/api/runs/${id}/export`} download title="Export this run" aria-label="Export"><${Icon} name="download" /></a>
        ${ended(run) ? html`<button type="button" class="danger" id="delete-run"
          onClick=${() => deleteRun(run, () => { location.hash = `#/experiments/${run.experiment_id}`; })}><${Icon} name="trash" /> Delete</button>` : null}`} />
    ${panel === "repeat" ? html`<${RepeatPanel} run=${run} />` : null}
    ${panel === "compare" ? html`<${ComparePanel} run=${run} />` : null}
    <div class="grid stats run-stats">
      <div class="stat"><div class="stat-label">Time</div><div class="stat-value">${duration(runDuration(run))}</div>
        <div class="stat-note">${exp ? `of ${duration(exp.config.duration_s)}` : ""}</div></div>
      <div class="stat"><div class="stat-label">Budget</div><div class="stat-value stat-bar"><${SpentBar} budget=${run.budget} /></div></div>
      <div class="stat"><div class="stat-label">Model calls</div><div class="stat-value">${calls}</div></div>
      <${PaceStat} burn=${run.burn} />
      <div class="stat"><div class="stat-label">Started</div><div class="stat-value small-value">${time(run.started_at)}</div></div>
      ${run.worker ? html`<div class="stat" id="run-worker"><div class="stat-label">Machine</div>
        <div class="stat-value small-value"><a href="#/workers">${run.worker.size || run.worker.id}</a> · ${run.worker.state}</div>
        <div class="stat-note">${usd(run.worker.cost_usd)} of machine time</div></div>` : null}
    </div>
    ${run.evaluation ? html`<${Evaluation} run=${run} />` : null}
    <${AgentsTable} run=${run} />
    ${run.plan ? html`<div class="section-title"><h2>Design</h2>
      <span class="muted small">what the planner wrote, and the lab's check of it</span></div>
      <${PlanResult} run=${run} />` : html`<div class="section-title"><h2>${isAnalysis ? "Report" : "Analysis"}</h2>
      <span class="muted small">${isAnalysis ? "what the analysis agent wrote" : "an analysis agent studies the run and writes a report citing its events"}</span></div>
    ${isAnalysis ? html`<${ReportTab} ...${ctx} />` : html`<${RunAnalysisTab} ...${ctx} />`}`}
    <details class="run-details card" id="run-details" ref=${detailsRef} open=${details}>
      <summary onClick=${(e) => { e.preventDefault(); setDetails(!details); }}><strong>Details</strong> <span class="muted small">every
        event of the run, and search · the whole record is also in the export (the download button above)</span></summary>
      <div class="stack top-gap">${detailsBody}</div>
    </details>`;
}
