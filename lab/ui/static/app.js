// Fishbowl web UI: a client of the Admin API, nothing more.
//
// Security: everything shown here may have been written by an agent (its output,
// its reasoning, files it made), so it is untrusted. Text is only ever inserted as
// text (textContent / text nodes) and never parsed as HTML; there is no innerHTML
// in this file. The server's CSP allows no inline scripts as a second line of defence.
"use strict";

const app = document.getElementById("app");
const toastBox = document.getElementById("toast");
let cleanup = () => {};

// --- helpers ---------------------------------------------------------------------

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child === undefined || child === null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

async function api(path, options = {}) {
  const opts = { ...options, headers: { ...(options.headers || {}) } };
  if (opts.method && opts.method !== "GET") opts.headers["X-Fishbowl-Request"] = "1";
  const response = await fetch(path, opts);
  const isJson = (response.headers.get("content-type") || "").includes("json");
  const body = isJson ? await response.json() : await response.text();
  if (!response.ok) throw new Error((body && body.detail) || `HTTP ${response.status}`);
  return body;
}

function toast(message) {
  toastBox.textContent = message;
  toastBox.classList.add("show");
  setTimeout(() => toastBox.classList.remove("show"), 2500);
}

const usd = (x) => (x === null || x === undefined ? "–" : `$${Number(x).toFixed(4)}`);
const badge = (state) => el("span", { class: `badge state-${state}` }, state);
const time = (iso) => (iso ? new Date(iso).toLocaleString() : "–");
const clock = (iso) => (iso ? new Date(iso).toLocaleTimeString() : "");

function duration(seconds) {
  if (seconds === null || seconds === undefined) return "–";
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return h ? `${h}h ${m}m` : m ? `${m}m ${r}s` : `${r}s`;
}

function runDuration(run) {
  if (run.elapsed_s !== null && run.elapsed_s !== undefined) return run.elapsed_s;
  if (run.started_at && run.ended_at) return (new Date(run.ended_at) - new Date(run.started_at)) / 1000;
  return null;
}

function spentBar(budget) {
  if (!budget) return el("span", { class: "muted" }, "–");
  const used = budget.spent_usd + budget.reserved_usd;
  const pct = budget.budget_usd > 0 ? Math.min(100, (used / budget.budget_usd) * 100) : 0;
  const bar = el("div", { class: "bar" }, el("div"));
  bar.firstChild.style.width = `${pct}%`;
  return el("div", {}, `${usd(budget.spent_usd)} / ${usd(budget.budget_usd)}`, bar);
}

// --- router -----------------------------------------------------------------------

function route() {
  cleanup();
  cleanup = () => {};
  const match = location.hash.match(/^#\/runs\/([a-z0-9-]+)$/);
  if (match) runView(match[1]);
  else runsView();
}
window.addEventListener("hashchange", route);

document.getElementById("kill-all").addEventListener("click", async () => {
  if (!confirm("Kill every active run now? Agents are killed immediately.")) return;
  try {
    const result = await api("/api/kill-all", { method: "POST" });
    toast(`Killed ${result.killed.length} run(s)`);
  } catch (err) {
    toast(`Kill all failed: ${err.message}`);
  }
});

// --- runs list ----------------------------------------------------------------------

async function runsView() {
  let timer;
  const render = async () => {
    try {
      const [runs, experiments] = await Promise.all([api("/api/runs"), api("/api/experiments")]);
      const names = Object.fromEntries(experiments.map((e) => [e.id, e.name]));
      const rows = runs.slice().reverse().map((run) =>
        el("tr", { class: "clickable", onclick: () => (location.hash = `#/runs/${run.id}`) },
          el("td", {}, el("a", { href: `#/runs/${run.id}` }, run.id)),
          el("td", {}, names[run.experiment_id] || run.experiment_id),
          el("td", {}, badge(run.state), run.end_reason ? el("span", { class: "muted" }, ` ${run.end_reason}`) : null),
          el("td", {}, run.agents.map((a) => el("div", {}, `${a.agent_id} `, badge(a.state)))),
          el("td", {}, time(run.started_at || run.created_at)),
          el("td", {}, duration(runDuration(run))),
          el("td", {}, spentBar(run.budget))));
      app.replaceChildren(
        el("h1", {}, "Runs"),
        runs.length
          ? el("table", {},
              el("thead", {}, el("tr", {}, ["Run", "Experiment", "State", "Agents", "Started", "Time", "Spent"].map((h) => el("th", {}, h)))),
              el("tbody", {}, rows))
          : el("div", { class: "empty" }, "No runs yet. Create agent specs, an experiment and a run through the Admin API."));
    } catch (err) {
      app.replaceChildren(el("div", { class: "empty" }, `Cannot load runs: ${err.message}`));
    }
  };
  await render();
  timer = setInterval(render, 3000);
  cleanup = () => clearInterval(timer);
}

// --- one run --------------------------------------------------------------------------

async function runView(runId) {
  const state = { run: null, experiment: null, events: [], tab: "conversation", agent: null,
                  filters: { agent: "", source: "", type: "" }, open: new Set() };
  const header = el("div");
  const body = el("div");
  app.replaceChildren(el("p", {}, el("a", { href: "#/" }, "← All runs")), header, body);

  let renderQueued = false;
  const scheduleRender = () => {
    if (renderQueued) return;
    renderQueued = true;
    setTimeout(() => { renderQueued = false; renderBody(); }, 250);
  };

  async function loadRun() {
    try {
      state.run = await api(`/api/runs/${runId}`);
      if (!state.experiment) state.experiment = await api(`/api/experiments/${state.run.experiment_id}`);
      if (!state.agent && state.run.agents.length) state.agent = state.run.agents[0].agent_id;
      renderHeader();
    } catch (err) {
      header.replaceChildren(el("div", { class: "empty" }, `Cannot load run: ${err.message}`));
    }
  }

  async function control(action) {
    const risky = { stop: "Stop this run? Agents get a few seconds, then are killed.",
                    kill: "Kill this run now?" }[action];
    if (risky && !confirm(risky)) return;
    try {
      state.run = await api(`/api/runs/${runId}/${action}`, { method: "POST" });
      toast(`Run ${state.run.state}`);
      renderHeader();
    } catch (err) {
      toast(`${action} failed: ${err.message}`);
    }
  }

  function renderHeader() {
    const run = state.run;
    const duration_s = state.experiment ? state.experiment.config.duration_s : null;
    const calls = state.events.filter((e) => e.type === "llm.response").length;
    const buttons = {
      queued: ["stop"], starting: ["stop", "kill"], running: ["pause", "stop", "kill"],
      paused: ["resume", "stop", "kill"],
    }[run.state] || [];
    header.replaceChildren(
      el("h1", {}, run.id, " ", badge(run.state)),
      el("div", { class: "muted" },
        state.experiment ? state.experiment.name : run.experiment_id,
        run.end_reason ? ` · ended: ${run.end_reason}` : ""),
      el("div", { class: "cards" },
        el("div", { class: "card" }, el("div", { class: "label" }, "Time"),
          el("div", { class: "value" }, duration(runDuration(run))),
          el("div", { class: "muted" }, duration_s ? `of ${duration(duration_s)}` : "")),
        el("div", { class: "card" }, el("div", { class: "label" }, "Budget"),
          el("div", { class: "value" }, spentBar(run.budget))),
        el("div", { class: "card" }, el("div", { class: "label" }, "Model calls"),
          el("div", { class: "value" }, calls)),
        el("div", { class: "card" }, el("div", { class: "label" }, "Started"),
          el("div", {}, time(run.started_at)))),
      el("div", { class: "controls" },
        buttons.map((action) => el("button", {
          type: "button", "data-action": action,
          class: action === "kill" || action === "stop" ? "danger" : "primary",
          onclick: () => control(action),
        }, action[0].toUpperCase() + action.slice(1)))),
      el("h2", {}, "Agents"),
      el("table", {},
        el("thead", {}, el("tr", {}, ["Agent", "State", "Restarts", "Exit", "Spent"].map((h) => el("th", {}, h)))),
        el("tbody", {}, run.agents.map((a) => el("tr", {},
          el("td", {}, a.agent_id), el("td", {}, badge(a.state)), el("td", {}, a.restarts),
          el("td", {}, a.exit_code ?? "–"), el("td", {}, spentBar(a.budget)))))));
  }

  function renderBody() {
    const tabs = el("div", { class: "tabs" },
      [["conversation", "Conversation"], ["events", `Events (${state.events.length})`]].map(([key, label]) =>
        el("button", { type: "button", class: state.tab === key ? "active" : "",
                       onclick: () => { state.tab = key; renderBody(); } }, label)));
    body.replaceChildren(tabs, state.tab === "conversation" ? conversation() : eventsTable());
  }

  // Conversation: each model step of one agent, with its reasoning, its tool calls and
  // their results. Results come from the next request's tool messages, as the
  // gateway observed them.
  function conversation() {
    const agents = state.run ? state.run.agents.map((a) => a.agent_id) : [];
    const picker = el("select", { onchange: (e) => { state.agent = e.target.value; renderBody(); } },
      agents.map((a) => el("option", { value: a, selected: a === state.agent }, a)));
    const mine = state.events.filter((e) => e.agent_id === state.agent);
    const results = {};
    let goal = null;
    for (const e of mine) {
      if (e.type !== "llm.request") continue;
      const messages = e.payload.messages || [];
      if (goal === null) goal = messages.find((m) => m.role === "user");
      for (const m of messages) if (m.role === "tool") results[m.tool_call_id] = m.content;
    }
    const items = [];
    let step = 0;
    for (const e of mine) {
      if (e.type === "llm.response") items.push(responseStep(e, ++step, results));
      else if (e.type === "agent.report") items.push(el("div", { class: "step report" },
        el("div", { class: "head" }, el("span", {}, `report · ${e.payload.kind}`), el("span", {}, clock(e.ts))),
        el("pre", {}, JSON.stringify(e.payload.data, null, 2))));
      else if (e.type === "llm.error" || e.type === "llm.rejected") items.push(el("div", { class: "step report" },
        el("div", { class: "head" }, el("span", {}, e.type), el("span", {}, clock(e.ts))),
        el("pre", {}, JSON.stringify(e.payload, null, 2))));
    }
    return el("div", {},
      el("div", { class: "filters" }, "Agent ", picker),
      goal ? el("div", { class: "step" }, el("div", { class: "head" }, "goal"),
               el("div", { class: "content" }, typeof goal.content === "string" ? goal.content : JSON.stringify(goal.content)))
           : null,
      items.length ? items : el("div", { class: "empty" }, "No model calls yet."));
  }

  function responseStep(e, number, results) {
    const choice = (e.payload.choices || [])[0] || {};
    const message = choice.message || {};
    const usage = e.payload.usage || {};
    const calls = message.tool_calls || [];
    return el("div", { class: "step" },
      el("div", { class: "head" },
        el("span", {}, `step ${number}`), el("span", {}, clock(e.ts)),
        el("span", {}, usd(e.payload.actual_usd)),
        el("span", {}, `${usage.prompt_tokens ?? "?"} in / ${usage.completion_tokens ?? "?"} out`),
        choice.finish_reason ? el("span", {}, choice.finish_reason) : null),
      message.reasoning_content
        ? el("details", {}, el("summary", {}, `reasoning (${message.reasoning_content.length} chars)`),
            el("pre", {}, message.reasoning_content))
        : null,
      message.content ? el("div", { class: "content" }, message.content) : null,
      calls.map((call) => toolCall(call, results[call.id])));
  }

  function toolCall(call, result) {
    const fn = call.function || {};
    let args = fn.arguments;
    try { args = JSON.parse(fn.arguments); } catch (_) { /* show as text */ }
    const shown = fn.name === "bash" && args && args.command !== undefined ? args.command : JSON.stringify(args, null, 2);
    let output = result;
    if (result !== undefined) {
      try {
        const r = JSON.parse(result);
        if (r && typeof r === "object" && ("stdout" in r || "exit_code" in r)) {
          output = [`exit ${r.exit_code ?? "–"}${r.error ? ` (${r.error})` : ""}`,
                    r.stdout ? r.stdout : null, r.stderr ? `[stderr]\n${r.stderr}` : null]
            .filter(Boolean).join("\n");
        }
      } catch (_) { /* plain text */ }
    }
    return el("div", { class: "tool" },
      el("div", { class: "name" }, fn.name || "tool"),
      el("pre", {}, shown),
      result === undefined ? el("div", { class: "muted" }, "…no result yet")
                           : el("pre", {}, output));
  }

  function summary(e) {
    const p = e.payload;
    switch (e.type) {
      case "run.state_changed": return `${p.from ?? "∅"} → ${p.to} (${p.reason})`;
      case "llm.request": return `${p.model}, max ${p.max_tokens} tokens, ${(p.messages || []).length} messages, reserved ${usd(p.reserved_usd)}`;
      case "llm.response": {
        const m = ((p.choices || [])[0] || {}).message || {};
        const calls = (m.tool_calls || []).map((c) => (c.function || {}).name).join(", ");
        return `${usd(p.actual_usd)} · ${calls ? `calls ${calls}` : (m.content || "").slice(0, 120)}`;
      }
      case "budget.reserved": return `reserved ${usd(p.reserved_usd)}, agent left ${usd(p.agent_remaining_usd)}`;
      case "budget.settled": return `actual ${usd(p.actual_usd)} of ${usd(p.reserved_usd)}${p.overrun ? " OVERRUN" : ""}`;
      case "agent.report": return `${p.kind}: ${JSON.stringify(p.data).slice(0, 160)}`;
      default: return JSON.stringify(p).slice(0, 160);
    }
  }

  function eventsTable() {
    const f = state.filters;
    const agents = state.run ? state.run.agents.map((a) => a.agent_id) : [];
    const setFilter = (key) => (e) => { f[key] = e.target.value; renderBody(); };
    const matching = state.events.filter((e) =>
      (!f.agent || e.agent_id === f.agent) && (!f.source || e.source === f.source) &&
      (!f.type || e.type.includes(f.type)));
    const shown = matching.slice(-500).reverse();
    const rows = [];
    for (const e of shown) {
      rows.push(el("tr", { class: "clickable", "data-event-id": e.id,
        onclick: () => { state.open.has(e.id) ? state.open.delete(e.id) : state.open.add(e.id); renderBody(); } },
        el("td", { class: "ts" }, clock(e.ts)),
        el("td", { class: `src-${e.source}` }, e.source),
        el("td", {}, e.agent_id || ""),
        el("td", { class: "type" }, e.type),
        el("td", { class: "summary" }, summary(e))));
      if (state.open.has(e.id)) rows.push(el("tr", {}, el("td", { colspan: 5 }, el("pre", {}, JSON.stringify(e, null, 2)))));
    }
    return el("div", {},
      el("div", { class: "filters" },
        el("select", { onchange: setFilter("agent") }, el("option", { value: "" }, "all agents"),
          agents.map((a) => el("option", { value: a, selected: f.agent === a }, a))),
        el("select", { onchange: setFilter("source") }, el("option", { value: "" }, "all sources"),
          ["system", "gateway", "runner", "agent"].map((s) => el("option", { value: s, selected: f.source === s }, s))),
        el("input", { type: "search", placeholder: "type contains…", value: f.type, onchange: setFilter("type") }),
        el("span", { class: "muted" }, `${matching.length} events${matching.length > 500 ? " (newest 500 shown)" : ""}`)),
      el("table", { class: "events" },
        el("thead", {}, el("tr", {}, ["Time", "Source", "Agent", "Type", "Summary"].map((h) => el("th", {}, h)))),
        el("tbody", {}, rows)));
  }

  await loadRun();
  renderBody();
  const stream = new EventSource(`/api/events/stream?run_id=${encodeURIComponent(runId)}`);
  stream.onmessage = (message) => {
    const event = JSON.parse(message.data);
    state.events.push(event);
    if (/^(run|agent|budget)\./.test(event.type)) loadRun();
    scheduleRender();
  };
  const timer = setInterval(loadRun, 5000);
  cleanup = () => { stream.close(); clearInterval(timer); };
}

route();
