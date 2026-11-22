// New experiment: a form (groups of agents, communication, evaluation, world) or the same
// experiment as YAML. Clone & edit opens the form filled in from an experiment.
import { html, useEffect, useRef, useState } from "../../lib/html.js";
import { api, invalidate, post, useApi } from "../../lib/api.js";
import { duration as fmtDuration, plural, usd } from "../../lib/format.js";
import { SERIES_MODES } from "../../lib/series.js";
import { Card, ErrorBox, Icon, Loading, PageHead, toast } from "../../components/ui.js";
import {
  agentsOf, blankForm, buildDesign, channelProblems, currentChannels, durationS, EVENT_KINDS, formFromDesign,
  formFromExperiment, presetChannels, problems,
} from "./model.js";

const Field = ({ label, hint, id, children, class: cls = "" }) => html`<div class=${`field ${cls}`}>
  <label for=${id}>${label}${hint ? html` <span class="hint">${hint}</span>` : null}</label>${children}</div>`;

const Check = ({ id, checked, onChange, children, hint }) => html`<label class="check">
  <input type="checkbox" id=${id} checked=${checked} onChange=${(e) => onChange(e.currentTarget.checked)} />
  <span>${children}${hint ? html` <span class="hint">${hint}</span>` : null}</span></label>`;

function nextGroupName(groups) {
  const taken = new Set(groups.map((g) => g.name));
  for (let i = 0; i < 26; i += 1) {
    const name = `Group ${String.fromCharCode(65 + i)}`;
    if (!taken.has(name)) return name;
  }
  return `Group ${groups.length + 1}`;
}

function GroupCard({ f, g, gi, models, update }) {
  const id = (name) => `g${gi}-${name}`;
  const agents = agentsOf(f.groups).filter((a) => a.group === gi).map((a) => a.id);
  const bind = (name, cast = (x) => x) => ({
    id: id(name), value: g[name], onInput: (e) => update(() => { g[name] = cast(e.currentTarget.value); }),
  });
  return html`<fieldset class="group card">
    <div class="group-head">
      <input class="group-name" maxlength="80" aria-label="Group name" ...${bind("name")} />
      <span class="muted small group-agents" id=${id("agents")}>${agents.length > 1 ? `${agents[0]} … ${agents[agents.length - 1]}` : agents[0] || ""}</span>
      <span class="spacer"></span>
      <button type="button" class="small" title="Add a group with the same settings"
        onClick=${() => update(() => { f.groups.splice(gi + 1, 0, { ...g, ids: undefined, prefilled: undefined, base: undefined, name: nextGroupName(f.groups) }); })}>
        <${Icon} name="copy" size=${13} /> Duplicate</button>
      ${f.groups.length > 1 ? html`<button type="button" class="small danger" onClick=${() => update(() => { f.groups.splice(gi, 1); })}>
        <${Icon} name="trash" size=${13} /> Remove</button>` : null}
    </div>
    <div class="form-grid">
      <${Field} label="Agents in this group" hint="identical copies" id=${id("count")}>
        <input type="number" min="1" ...${bind("count", (x) => Math.max(1, Math.round(Number(x) || 1)))} /></${Field}>
      <${Field} label="Budget per agent (USD)" hint="empty: up to the run's budget" id=${id("agent_budget")}>
        <input type="number" min="0.01" step="0.01" placeholder="run budget" ...${bind("agent_budget")} /></${Field}>
      <${Field} label="Model" id=${id("model")} class="wide">
        <select id=${id("model")} value=${g.model} onChange=${(e) => update(() => { g.model = e.currentTarget.value; })}>
          ${!models.some((m) => m.name === g.model) ? html`<option value=${g.model}>${g.model} (not available)</option>` : null}
          ${models.map((m) => html`<option value=${m.name}>${m.mock ? `${m.name} (fake, free)`
            : `${m.name} ($${m.price_in_per_m} in / $${m.price_out_per_m} out per M tokens)`}</option>`)}
        </select></${Field}>
      <${Field} label="Goal" hint="the first message each agent gets" id=${id("goal")} class="wide">
        <textarea placeholder="What should the agents do? (may be empty if the world is described below)" ...${bind("goal")}></textarea></${Field}>
      <${Field} label="System prompt" hint="optional; empty uses the agent's default" id=${id("system_prompt")} class="wide">
        <textarea ...${bind("system_prompt")}></textarea></${Field}>
    </div>
    <div class="checks">
      <${Check} id=${id("show_time_left")} checked=${g.show_time_left} onChange=${(v) => update(() => { g.show_time_left = v; })}
        hint="(added to every tool result; an experimental condition)">Tell the agent how much time is left</${Check}>
      <${Check} id=${id("allow_finish")} checked=${g.allow_finish} onChange=${(v) => update(() => { g.allow_finish = v; })}
        hint="(the finish tool; unchecked, it runs until time or budget runs out)">Let the agent end its session</${Check}>
    </div>
    <details class="advanced"><summary>Advanced</summary>
      <div class="form-grid">
        <${Field} label="Model calls per agent" hint="enforced by the gateway; empty: no limit" id=${id("max_calls")}>
          <input type="number" min="1" placeholder="no limit" ...${bind("max_calls")} /></${Field}>
        <${Field} label="Max steps" id=${id("max_steps")}><input type="number" min="1" ...${bind("max_steps")} /></${Field}>
        <${Field} label="Max tokens per call" hint="reasoning + answer" id=${id("max_tokens")}><input type="number" min="16" ...${bind("max_tokens")} /></${Field}>
        <${Field} label="Model calls per minute" id=${id("rate_per_min")}><input type="number" min="1" ...${bind("rate_per_min")} /></${Field}>
        <${Field} label="History kept (characters)" id=${id("max_history_chars")}><input type="number" min="2000" ...${bind("max_history_chars")} /></${Field}>
        <${Field} label="Temperature" hint="empty: the model's default" id=${id("temperature")}>
          <input type="number" min="0" max="2" step="0.1" placeholder="default" ...${bind("temperature")} /></${Field}>
      </div>
    </details>
  </fieldset>`;
}

function Communication({ f, update }) {
  const agents = agentsOf(f.groups);
  const options = [["none", "None: every agent alone"], ["all", "One channel for all agents"],
    ...(f.groups.length > 1 ? [["groups", "One channel per group"]] : []), ["custom", "Custom"]];
  if (!options.some(([v]) => v === f.comm)) f.comm = "none";
  const shown = currentChannels(f);
  const choose = (value) => update(() => {
    if (value === "custom" && f.comm !== "custom") {
      // Start from what was chosen before, so custom is an edit, not a blank page.
      f.channels = presetChannels(f.comm, f.groups);
      if (!f.channels.length && agents.length > 1) f.channels = [{ name: "pair", members: agents.slice(0, 2).map((a) => a.id) }];
    }
    f.comm = value;
  });
  const groupLabel = (a) => (f.groups.length > 1 ? f.groups[a.group].name : "");
  const issues = f.comm === "custom" ? channelProblems(shown, agents) : [];
  const reached = new Set(shown.flatMap((c) => c.members));
  const isolated = agents.filter((a) => !reached.has(a.id)).map((a) => a.id);
  return html`<${Card} title="Communication">
    <div id="comm-box" class="stack">
      <select id="f-comm" aria-label="Communication" value=${f.comm} onChange=${(e) => choose(e.currentTarget.value)}>
        ${options.map(([value, label]) => html`<option value=${value}>${label}</option>`)}</select>
      ${f.comm === "custom" ? html`<div class="channels">
        ${f.channels.map((c, ci) => html`<div class="channel">
          <span class="hash">#</span>
          <input class="channel-name" id=${`ch${ci}-name`} value=${c.name} maxlength="40" aria-label="Channel name" placeholder="name"
            onInput=${(e) => { const clean = e.currentTarget.value.toLowerCase().replace(/\s+/g, "-").replace(/^#/, ""); e.currentTarget.value = clean; update(() => { c.name = clean; }); }} />
          <div class="chips">${agents.map((a) => {
            const on = c.members.includes(a.id);
            return html`<button type="button" class=${`chip${on ? " active" : ""}`} id=${`ch${ci}-${a.id}`} aria-pressed=${String(on)}
              title=${on ? "In this channel: click to remove" : "Click to add"}
              onClick=${() => update(() => { c.members = on ? c.members.filter((m) => m !== a.id) : agents.map((x) => x.id).filter((m) => m === a.id || c.members.includes(m)); })}>
              ${a.id}${groupLabel(a) ? html`<span class="chip-group"> ${groupLabel(a)}</span>` : null}</button>`;
          })}</div>
          <button type="button" class="ghost icon small danger" title="Remove channel" aria-label=${`Remove channel ${ci + 1}`}
            onClick=${() => update(() => { f.channels.splice(ci, 1); })}><${Icon} name="x" /></button>
        </div>`)}
        <div><button type="button" class="small" id="add-channel" onClick=${() => update(() => {
          const taken = new Set(f.channels.map((c) => c.name));
          let n = f.channels.length + 1;
          while (taken.has(`channel-${n}`)) n += 1;
          f.channels.push({ name: `channel-${n}`, members: [] });
        })}><${Icon} name="plus" size=${13} /> Add channel</button></div>
      </div>` : null}
      <div class="comm-summary" id="comm-summary">
        ${agents.length > 1 ? html`<div class="muted small">${!shown.length ? "Every agent is isolated."
          : isolated.length ? `Isolated (no channel): ${isolated.join(", ")}` : "Every agent is in at least one channel."}</div>` : null}
        ${issues.map((p) => html`<div class="error">${p}</div>`)}
      </div>
      <${Check} id="f-dm" checked=${f.dm} onChange=${(v) => update(() => { f.dm = v; })}>Allow direct messages between agents that share a channel</${Check}>
    </div>
  </${Card}>`;
}

function Evaluation({ f, suites, update }) {
  const ev = f.evaluation;
  const suite = suites.find((x) => x.name === ev.suite);
  const canSplit = !!(suite && suite.facts);
  if (!canSplit && ev.split) ev.split = false;
  return html`<${Card} title="Evaluation">
    <div class="inline-form">
      <select id="f-suite" aria-label="Evaluation suite" value=${ev.suite} onChange=${(e) => update(() => { ev.suite = e.currentTarget.value; })}>
        <option value="">None</option>${suites.map((x) => html`<option value=${x.name}>${x.name}</option>`)}</select>
      <select id="f-aggregate" aria-label="Run result" value=${ev.aggregate} disabled=${!suite}
        onChange=${(e) => update(() => { ev.aggregate = e.currentTarget.value; })}>
        <option value="any">the run succeeds if any agent passes</option>
        <option value="all">…if every agent passes</option>
        <option value="mean">score: the agents' mean</option>
      </select>
    </div>
    <p class="muted" id="suite-about">${suite ? `${suite.description} The tests are hidden from the agents.` : "No evaluation: nothing is tested after the run."}</p>
    ${canSplit ? html`<${Check} id="f-split" checked=${ev.split} onChange=${(v) => update(() => { ev.split = v; })}
      hint="(each agent gets only its share, in place of the goal; nobody can finish alone)">Split the task's facts between the agents</${Check}>` : null}
    ${suite ? html`<div class="top-gap"><button type="button" id="use-suite-task" onClick=${() => {
      update(() => { for (const g of f.groups) g.goal = suite.task; });
      toast("Every group's goal is now the suite's task");
    }}>Use its task as every group's goal</button></div>` : null}
  </${Card}>`;
}

function WorldEvent({ e, i, agents, channels, update, remove }) {
  const id = (k) => `ev${i}-${k}`;
  const set = (k) => (ev) => update(() => { e[k] = ev.currentTarget.value; });
  const sel = (k, list, label) => {
    if ((e[k] === undefined || e[k] === null) && list.length) e[k] = list[0][0];
    return html`<select id=${id(k)} aria-label=${label} value=${e[k] ?? ""} onChange=${set(k)}>
      ${list.map(([v, l]) => html`<option value=${v}>${l}</option>`)}</select>`;
  };
  const inp = (k, attrs) => html`<input id=${id(k)} value=${e[k] ?? ""} onInput=${set(k)} ...${attrs} />`;
  let parts = null;
  if (e.kind === "message") {
    parts = html`${inp("text", { placeholder: "What everyone (or a channel) is told", class: "grow" })}
      ${sel("channel", [["", "to everyone"], ...channels.map((c) => [c, `to #${c}`])], "To")}`;
  } else if (e.kind === "budget_cut") {
    if (!e.scope) e.scope = "run";
    if (!e.cut) e.cut = "fraction";
    parts = html`${sel("scope", [["run", "the run's budget"], ["pool", "a shared budget"], ["agent", "one agent's budget"]], "Whose budget")}
      ${e.scope === "agent" ? sel("target", agents.map((a) => [a, a]), "Agent") : null}
      ${e.scope === "pool" ? inp("target", { placeholder: "shared budget name", class: "narrow-wide" }) : null}
      ${sel("cut", [["fraction", "keep this % of what is left"], ["by", "take away this many USD"]], "How")}
      ${inp("amount", { type: "number", min: 0, step: "any", class: "narrow", "aria-label": "Amount" })}`;
  } else if (e.kind === "channel_close") {
    parts = sel("channel", channels.map((c) => [c, `#${c}`]), "Channel");
  } else if (e.kind === "agent_join") {
    parts = sel("agent", agents.map((a) => [a, `${a} starts only then`]), "Agent");
  } else if (e.kind === "postmortem") {
    parts = inp("text", { placeholder: "Optional words before the results", class: "grow" });
  }
  return html`<div class="world-event">
    <span>At minute</span>${inp("at", { type: "number", min: 0, step: "any", class: "narrow", "aria-label": "At minute", value: e.at_min,
      onInput: (ev) => update(() => { e.at_min = ev.currentTarget.value; }) })}
    <select id=${id("kind")} aria-label="What happens" value=${e.kind}
      onChange=${(ev) => update(() => { e.kind = ev.currentTarget.value; e.channel = undefined; e.agent = undefined; e.target = undefined; })}>
      ${EVENT_KINDS.map(([v, l]) => html`<option value=${v}>${l}</option>`)}</select>
    ${parts}
    <button type="button" class="ghost icon small danger" aria-label=${`Remove event ${i + 1}`} onClick=${remove}><${Icon} name="x" /></button>
  </div>`;
}

function World({ f, update }) {
  const w = f.world;
  const agents = agentsOf(f.groups).map((a) => a.id);
  const channels = [...currentChannels(f).map((c) => c.name), ...(w.board ? ["board"] : [])];
  const sharedOptions = (kind) => [["none", "None"], ["all", "One for everyone"], ["groups", "One per group"],
    ...(w.original[kind].length ? [["original", `As in the original (${w.original[kind].map((x) => x.name).join(", ")})`]] : [])];
  const set = (k) => (e) => update(() => { w[k] = e.currentTarget.value; });
  return html`<${Card} title="World">
    <div class="form-grid">
      <${Field} label="The world" hint="optional: what every agent is told about where it is, before its own goal; with it, a goal may be empty" id="f-brief" class="wide">
        <textarea id="f-brief" value=${w.brief} onInput=${set("brief")} placeholder="e.g. You are one of three settlers on an island…"></textarea></${Field}>
    </div>
    <div class="checks"><${Check} id="f-board" checked=${w.board} onChange=${(v) => update(() => { w.board = v; })}>
      A bulletin board (#board) everyone reads and writes, including agents who join later</${Check}></div>
    <div class="form-grid top-gap">
      <${Field} label="Shared files" hint="spaces agents read and write together" id="f-spaces">
        <select id="f-spaces" value=${w.spaces} onChange=${set("spaces")}>${sharedOptions("spaces").map(([v, l]) => html`<option value=${v}>${l}</option>`)}</select></${Field}>
      <${Field} label="Shared budget" hint="on top of each agent's own" id="f-pools">
        <select id="f-pools" value=${w.pools} onChange=${set("pools")}>${sharedOptions("pools").map(([v, l]) => html`<option value=${v}>${l}</option>`)}</select></${Field}>
      ${w.pools !== "none" && w.pools !== "original" ? html`<${Field} label="Shared budget (USD each)" id="f-pool-usd">
        <input id="f-pool-usd" type="number" min="0.01" step="0.01" value=${w.poolUsd} onInput=${set("poolUsd")} /></${Field}>` : null}
      <${Field} label="Messages per agent" hint="empty: no limit" id="f-msg-max">
        <input id="f-msg-max" type="number" min="0" placeholder="no limit" value=${w.msgMax} onInput=${set("msgMax")} /></${Field}>
      <${Field} label="Message characters per agent" hint="empty: no limit" id="f-chars-max">
        <input id="f-chars-max" type="number" min="0" placeholder="no limit" value=${w.charsMax} onInput=${set("charsMax")} /></${Field}>
    </div>
    <h3 class="top-gap">World events</h3>
    <p class="muted small">Things that happen at a set time in every run of this experiment: a crisis, news, a newcomer.</p>
    <div class="world-events" id="world-events">
      ${w.events.map((e, i) => html`<${WorldEvent} e=${e} i=${i} agents=${agents} channels=${channels} update=${update}
        remove=${() => update(() => { w.events.splice(i, 1); })} />`)}
      <div><button type="button" class="small" id="add-world-event" onClick=${() => update(() => { w.events.push({ kind: "message", at_min: "" }); })}>
        <${Icon} name="plus" size=${13} /> Add event</button></div>
    </div>
  </${Card}>`;
}

// Where the agents run: this server, or a cloud worker made for each run (stage 11).
function WhereToRun({ f, update }) {
  const fleet = useApi("/api/fleet", { maxAge: 30000 });
  const sizes = useApi(fleet.data && fleet.data.enabled && fleet.data.token && fleet.data.token.set ? "/api/fleet/sizes" : null,
    { maxAge: 600000 });
  if (!fleet.data || !fleet.data.enabled) return null;
  const w = f.worker;
  if (!fleet.data.local_agents && w.mode !== "cloud") w.mode = "cloud";
  const allowed = (sizes.data || []).filter((s) => s.allowed);
  const size = (sizes.data || []).find((s) => s.slug === (w.size || fleet.data.limits.default_size));
  const hours = w.hours !== "" ? Number(w.hours) : durationS(f) / 3600 + 0.75;
  const set = (k) => (e) => update(() => { w[k] = e.currentTarget.value; });
  return html`<${Card} title="Where to run" id="where-to-run">
    <div class="checks">
      <label class="check"><input type="radio" name="where" id="where-local" checked=${w.mode === "local"}
        disabled=${!fleet.data.local_agents} onChange=${() => update(() => { w.mode = "local"; })} />
        <span>This server${fleet.data.local_agents ? "" : html` <span class="hint">(not allowed here: FISHBOWL_LOCAL_AGENTS=0)</span>`}</span></label>
      <label class="check"><input type="radio" name="where" id="where-cloud" checked=${w.mode === "cloud"}
        onChange=${() => update(() => { w.mode = "cloud"; })} />
        <span>A cloud worker <span class="hint">made for each run, checked before any agent starts, deleted after it</span></span></label>
    </div>
    ${w.mode === "cloud" ? html`<div class="form-grid top-gap">
      <${Field} label="Size" hint="within Settings → Workers limits" id="f-worker-size">
        <select id="f-worker-size" value=${w.size} onChange=${set("size")}>
          <option value="">the default (${fleet.data.limits.default_size})</option>
          ${allowed.map((s) => html`<option value=${s.slug}>${s.slug}: ${s.vcpus} vCPU, ${Math.round(s.memory_mb / 1024)} GB, ${usd(s.price_hourly, 3)}/h</option>`)}
        </select></${Field}>
      <${Field} label="Hours" hint="the worker's lifetime; empty: the run's time + 45 min" id="f-worker-hours">
        <input id="f-worker-hours" type="number" min="0.25" step="0.25" placeholder="auto" value=${w.hours} onInput=${set("hours")} /></${Field}>
    </div>
    ${hours > fleet.data.limits.max_hours ? html`<p class="error small top-gap" id="worker-too-long">This run needs a worker for
      ${hours.toFixed(2)} h, over the limit of ${fleet.data.limits.max_hours} h (Settings → Workers): it would be refused.</p>` : null}
    <p class="muted small top-gap" id="worker-estimate">${size
      ? `At most about ${usd(size.price_hourly * hours, 2)} of machine time per run (${usd(size.price_hourly, 3)}/h × ${hours.toFixed(2)} h); usually less: it is deleted when the run and its evaluation end.`
      : fleet.data.token && fleet.data.token.set ? "" : "No cloud token yet: set one in Settings → Workers."}</p>` : null}
  </${Card}>`;
}

// An analysis agent for every run, once it has ended (and been evaluated).
function AutoAnalysis({ f, update }) {
  const a = f.auto;
  return html`<${Card} title="Analysis" id="auto-analysis">
    <${Check} id="f-auto-analysis" checked=${a.on} onChange=${(v) => update(() => { a.on = v; })}
      hint="(a run of its own, with the agents' model: about $0.05-0.20 each; its report is on the run's page)">
      Analyse each run when it ends</${Check}>
    ${a.on ? html`<div class="form-grid top-gap"><${Field} label="Question" hint="optional: answered first" id="f-auto-question" class="wide">
      <textarea id="f-auto-question" value=${a.question} onInput=${(e) => update(() => { a.question = e.currentTarget.value; })}
        placeholder="e.g. how did the facts travel between the neighbourhoods?"></textarea></${Field}></div>` : null}
  </${Card}>`;
}

async function startDesign(body) {
  const r = await post("/api/designs/run", body);
  toast(`Created ${r.experiment.name}`, "ok");
  invalidate("/api/runs", "/api/experiments");
  location.hash = r.runs.length === 1 ? `#/runs/${r.runs[0].id}` : "#/";
}

function NewForm({ f, update, models, suites, limits, source, onYaml }) {
  const [status, setStatus] = useState(null);  // {tone, text}
  const [busy, setBusy] = useState(false);
  const agents = agentsOf(f.groups);
  const maxAgents = limits.max_concurrent_agents || Infinity;
  const need = agents.length * (limits.agent_memory_mb || 0);
  const available = (limits.memory || {}).available_mb;
  const tight = available && need > available;
  const over = agents.length > maxAgents;
  const set = (k) => (e) => update(() => { f[k] = e.currentTarget.value; });
  const submit = async (event) => {
    event.preventDefault();
    const issues = problems(f, maxAgents);
    if (issues.length) { setStatus({ tone: "error", text: issues.join("; ") }); return; }
    setBusy(true);
    setStatus({ tone: "muted", text: "Creating…" });
    try { await startDesign({ design: buildDesign(f) }); } catch (err) {
      setStatus({ tone: "error", text: `Could not start: ${err.message}` });
      setBusy(false);
    }
  };
  const asYaml = async () => {
    try { onYaml((await post("/api/designs/render", { design: buildDesign(f) })).yaml); } catch (err) { toast(`Cannot show as YAML: ${err.message}`, "bad"); }
  };
  return html`<form class="new-run stack" onSubmit=${submit} novalidate>
    ${source ? html`<p class="clone-note">A copy of <a href=${`#/experiments/${f.cloned_from}`}>${source}</a>. Change what you want to vary;
      each run's page can compare it with the original (Compare).</p>` : null}
    <${Card} title="Experiment">
      <div class="form-grid">
        <${Field} label="Experiment name" id="f-name" class="wide"><input id="f-name" name="name" required maxlength="200" value=${f.name} onInput=${set("name")} /></${Field}>
        <${Field} label="Budget (USD)" hint="whole run, all agents" id="f-budget">
          <input id="f-budget" type="number" min="0.01" step="0.01" value=${f.budget} onInput=${set("budget")} /></${Field}>
        <${Field} label="Duration" id="f-duration"><div class="with-unit">
          <input id="f-duration" type="number" min="1" step="any" value=${f.duration} onInput=${set("duration")} />
          <select id="f-duration_unit" aria-label="Duration unit" value=${f.duration_unit} onChange=${set("duration_unit")}>
            <option value="1">seconds</option><option value="60">minutes</option><option value="3600">hours</option></select></div></${Field}>
        <${Field} label="Repetitions" hint="runs of the same experiment" id="f-repetitions">
          <input id="f-repetitions" type="number" min="1" max="100" value=${f.repetitions} onInput=${set("repetitions")} /></${Field}>
        <${Field} label="Repeat" id="f-mode"><select id="f-mode" value=${f.mode} onChange=${set("mode")}>
          ${SERIES_MODES.map(([v, l]) => html`<option value=${v}>${l}</option>`)}</select></${Field}>
        <${Field} label="Seed" hint="empty: random; repetition i uses seed + i" id="f-seed">
          <input id="f-seed" type="number" min="0" step="1" placeholder="random" value=${f.seed} onInput=${set("seed")} /></${Field}>
      </div>
    </${Card}>
    <div class="section-title"><h2>Agents</h2><span class="muted small">Each group is a set of identical agents with its own goal and
      settings. Agents are numbered across groups and are not told their group.</span></div>
    <div id="groups" class="stack">${f.groups.map((g, gi) => html`<${GroupCard} key=${gi} f=${f} g=${g} gi=${gi} models=${models} update=${update} />`)}</div>
    <div class="group-actions">
      <button type="button" id="add-group" onClick=${() => update(() => {
        const last = f.groups[f.groups.length - 1];
        f.groups.push({ ...last, ids: undefined, prefilled: undefined, base: undefined, name: nextGroupName(f.groups), count: 1 });
      })}><${Icon} name="plus" /> Add group</button>
      <span class=${over || tight ? "error" : "muted"} id="agents-line">${plural(agents.length, "agent")} in total${over ? ` — at most ${maxAgents} can run at once` : ""}${need ? ` · up to ${need} MB of memory` : ""}${available ? ` (the VM has ${available} MB free now${tight ? ": agents may be killed for lack of memory" : ""})` : ""}</span>
    </div>
    <${WhereToRun} f=${f} update=${update} />
    <${Communication} f=${f} update=${update} />
    <${Evaluation} f=${f} suites=${suites} update=${update} />
    <${World} f=${f} update=${update} />
    <${AutoAnalysis} f=${f} update=${update} />
    <div class="form-actions">
      <button type="submit" class="primary" disabled=${busy}><${Icon} name="play" size=${12} /> Start run</button>
      <button type="button" id="form-to-yaml" onClick=${asYaml}>Show as YAML</button>
      ${status ? html`<span class=${status.tone}>${status.text}</span>` : null}
    </div>
  </form>`;
}

function YamlPanel({ text, setText, onForm }) {
  const examples = useApi("/api/designs/examples", { maxAge: 60000 });
  const [result, setResult] = useState(null);  // {ok, text} | {errors}
  const exampleRef = useRef(null);
  // Only the latest check may show: an earlier one answered late (the check of the text
  // the panel opened with, say) must not overwrite the check of what is there now.
  const latest = useRef(0);
  const check = async (yaml = text) => {
    const n = ++latest.current;
    const r = await post("/api/designs/check", { yaml });
    if (n !== latest.current) return r;
    if (r.ok) {
      const n = r.design.groups.reduce((k, g) => k + g.count, 0);
      setResult({ ok: `Valid: ${plural(n, "agent")}, ${fmtDuration(r.design.duration_s)}, $${r.design.budget_usd}, ${plural(r.design.repetitions, "run")}.` });
    } else setResult({ errors: r.errors });
    return r;
  };
  useEffect(() => { if (text) check(); }, []);
  const [dragging, setDragging] = useState(false);
  // A YAML file from this computer, read here in the browser: into the editor, then checked
  // by the Admin API like anything typed (the server's limit is 200 kB).
  const upload = (file) => {
    if (!file) return;
    if (file.size > 200_000) { setResult({ errors: [`${file.name} is ${Math.round(file.size / 1000)} kB; a design is at most 200 kB`] }); return; }
    file.text().then((content) => { setText(content); check(content); toast(`Loaded ${file.name}`); },
      (err) => setResult({ errors: [`Cannot read ${file.name}: ${err.message}`] }));
  };
  const download = () => {
    const url = URL.createObjectURL(new Blob([text], { type: "application/yaml" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = "experiment.yaml";
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  return html`<div class="yaml-panel new-run stack">
    <p class="muted">The experiment as YAML: every setting in one document you can save, share and edit. Start from an example,
      from the form (Show as YAML), or a file of yours (Upload, or drop it on the editor).</p>
    <div class="filters">
      <select id="design-example" ref=${exampleRef} aria-label="Load an example" value=""
        onChange=${(e) => { const v = e.currentTarget.value; if (v) { setText(v); check(v); } e.currentTarget.value = ""; }}>
        <option value="">Load an example…</option>
        ${(examples.data || []).map((x) => html`<option value=${x.yaml}>${x.name}</option>`)}
      </select>
      <button type="button" id="design-check" onClick=${() => check()}>Check</button>
      <button type="button" id="design-to-form" onClick=${async () => { const r = await check(); if (r.ok) onForm(r.design); }}>Open in form</button>
      <label class="button" for="design-upload" title="Open a .yaml file from this computer">
        <${Icon} name="upload" /> Upload</label>
      <input type="file" id="design-upload" class="sr-only" accept=".yaml,.yml,text/yaml,application/yaml"
        onChange=${(e) => { upload(e.currentTarget.files[0]); e.currentTarget.value = ""; }} />
      <button type="button" onClick=${download}><${Icon} name="download" /> Download</button>
      <button type="button" class="primary" id="design-start" onClick=${async () => {
        const r = await check();
        if (!r.ok) return;
        try { await startDesign({ yaml: text }); } catch (err) { setResult({ errors: [err.message] }); }
      }}><${Icon} name="play" size=${12} /> Start</button>
    </div>
    <textarea id="design-yaml" class=${`yaml${dragging ? " dragging" : ""}`} spellcheck="false" value=${text}
      onInput=${(e) => setText(e.currentTarget.value)}
      onDragOver=${(e) => { e.preventDefault(); setDragging(true); }} onDragLeave=${() => setDragging(false)}
      onDrop=${(e) => { e.preventDefault(); setDragging(false); upload(e.dataTransfer.files[0]); }}
      placeholder=${"name: my experiment\nduration: 10m\nbudget_usd: 0.3\ngroups:\n  - count: 1\n    goal: ..."}></textarea>
    <div id="design-errors">${result ? (result.ok ? html`<div class="eval-ok">${result.ok}</div>`
      : html`<ul class="error">${result.errors.map((e) => html`<li>${e}</li>`)}</ul>`) : null}</div>
  </div>`;
}

export function NewView({ route }) {
  const models = useApi("/api/models", { maxAge: 30000 });
  const limits = useApi("/api/limits", { maxAge: 10000 });
  const suites = useApi("/api/eval-suites", { maxAge: 60000 });
  const [f, setF] = useState(null);
  const [mode, setMode] = useState(route.yamlOf || route.planOf ? "yaml" : "form");
  const [yaml, setYaml] = useState("");
  const [error, setError] = useState(null);
  const [, rerender] = useState(0);
  const update = (fn) => { fn(); rerender((n) => n + 1); };

  useEffect(() => {
    (async () => {
      try {
        if (route.cloneOf) {
          setF(await formFromExperiment(await api(`/api/experiments/${route.cloneOf}`)));
        } else {
          setF(blankForm());
          if (route.yamlOf) {
            // Edit an experiment as YAML: a new experiment, recorded as cloned from it.
            const got = await api(`/api/experiments/${route.yamlOf}/design`);
            const design = { ...got.design, name: `${got.design.name} (clone)`, cloned_from: route.yamlOf };
            setYaml((await post("/api/designs/render", { design })).yaml);
          }
          if (route.planOf) {
            // A planner's design, exactly as it wrote it (its comments included).
            const got = await api(`/api/runs/${route.planOf}/plan`);
            if (!got.design) throw new Error("The planner has not written a design yet.");
            setYaml(got.design);
          }
        }
      } catch (err) { setError(err); }
    })();
  }, []);

  const title = route.cloneOf ? "Clone & edit" : "New experiment";
  const head = html`<${PageHead} title=${title} back=${["#/", "Experiments"]}
    actions=${html`<div class="segmented" role="tablist">
      <button type="button" id="mode-form" class=${mode === "form" ? "active" : ""} onClick=${() => setMode("form")}>Form</button>
      <button type="button" id="mode-yaml" class=${mode === "yaml" ? "active" : ""} onClick=${() => setMode("yaml")}>YAML</button>
    </div>`} />`;
  const err = error || models.error || limits.error || suites.error;
  if (err) return html`${head}<${ErrorBox} error=${`Cannot load: ${err.message}`} />`;
  if (!f || !models.data || !limits.data || !suites.data || ((route.yamlOf || route.planOf) && !yaml)) return html`${head}<${Loading} />`;
  return html`${head}
    <div hidden=${mode !== "form"}>
      <${NewForm} f=${f} update=${update} models=${models.data} suites=${suites.data} limits=${limits.data}
        source=${f.sourceName} onYaml=${(text) => { setYaml(text); setMode("yaml"); }} /></div>
    ${mode === "yaml" ? html`<${YamlPanel} text=${yaml} setText=${setYaml}
      onForm=${(design) => { setF(formFromDesign(design)); setMode("form"); }} />` : null}`;
}
