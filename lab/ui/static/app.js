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
  else if (location.hash === "#/new") newRunView();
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

// --- new run ----------------------------------------------------------------------------

// Defaults suit a long open-ended run: slow pace, short history, no practical step limit.
const NEW_RUN_DEFAULTS = {
  name: "free agent", agents: 1, budget: 5, duration: 24, duration_unit: "3600", max_steps: 100000,
  max_tokens: 4096, rate_per_min: 2, max_history_chars: 60000,
};

async function newRunView() {
  let models = [];
  try {
    models = await api("/api/models");
  } catch (err) {
    app.replaceChildren(el("div", { class: "empty" }, `Cannot load models: ${err.message}`));
    return;
  }
  const d = NEW_RUN_DEFAULTS;
  const input = (name, attrs) => el("input", { name, id: `f-${name}`, ...attrs });
  const field = (label, hint, control) =>
    el("div", {}, el("label", { for: control.id }, label, hint ? el("span", { class: "hint" }, ` ${hint}`) : null), control);
  const modelSelect = el("select", { name: "model", id: "f-model" },
    models.map((m) => el("option", { value: m.name, selected: m.name === "deepseek-flash" },
      m.mock ? `${m.name} (fake, free)`
             : `${m.name} ($${m.price_in_per_m} in / $${m.price_out_per_m} out per M tokens)`)));
  const status = el("span", { class: "muted" });
  const form = el("form", { class: "new-run" },
    field("Experiment name", null, input("name", { value: d.name, required: true, maxlength: 200 })),
    field("Goal", "(the first message the agent gets)",
      el("textarea", { name: "goal", id: "f-goal", required: true, placeholder: "What should the agent do?" })),
    field("System prompt", "(optional; empty uses the agent's default)",
      el("textarea", { name: "system_prompt", id: "f-system_prompt" })),
    el("div", { class: "row" },
      field("Model", null, modelSelect),
      field("Agents", "(1-3, identical)", input("agents", { type: "number", min: 1, max: 3, value: d.agents }))),
    el("div", { class: "row" },
      field("Budget (USD)", "(whole run)", input("budget", { type: "number", min: 0.01, step: 0.01, value: d.budget })),
      field("Duration", null, el("div", { class: "with-unit" },
        input("duration", { type: "number", min: 1, step: "any", value: d.duration }),
        el("select", { name: "duration_unit", id: "f-duration_unit", "aria-label": "Duration unit" },
          [["1", "seconds"], ["60", "minutes"], ["3600", "hours"]].map(([value, label]) =>
            el("option", { value, selected: value === d.duration_unit }, label)))))),
    el("div", { class: "row" },
      field("Communication", null, el("select", { name: "comm", id: "f-comm" },
        [["none", "None: every agent alone"], ["all", "One channel for all agents"],
         ["custom", "Custom channels (below)"]].map(([value, label]) => el("option", { value }, label))))),
    field("Custom channels", "(one per line: name: agent-1, agent-2)",
      el("textarea", { name: "channels", id: "f-channels", placeholder: "pair: agent-1, agent-2" })),
    el("label", { class: "check" },
      el("input", { type: "checkbox", name: "dm", id: "f-dm", checked: true }),
      " Allow direct messages between agents that share a channel"),
    el("label", { class: "check" },
      el("input", { type: "checkbox", name: "show_time_left", id: "f-show_time_left" }),
      " Tell the agent how much time is left",
      el("span", { class: "hint" }, " (added to every tool result; an experimental condition)")),
    el("label", { class: "check" },
      el("input", { type: "checkbox", name: "allow_finish", id: "f-allow_finish", checked: true }),
      " Let the agent end its session",
      el("span", { class: "hint" }, " (the finish tool; unchecked, the run lasts until its time or budget runs out)")),
    el("details", {}, el("summary", {}, "Advanced"),
      el("div", { class: "row" },
        field("Max steps", null, input("max_steps", { type: "number", min: 1, value: d.max_steps })),
        field("Max tokens per call", "(reasoning + answer)", input("max_tokens", { type: "number", min: 16, value: d.max_tokens }))),
      el("div", { class: "row" },
        field("Model calls per minute", null, input("rate_per_min", { type: "number", min: 1, value: d.rate_per_min })),
        field("History kept (characters)", null, input("max_history_chars", { type: "number", min: 2000, value: d.max_history_chars })))),
    el("div", { class: "actions" }, el("button", { type: "submit", class: "primary" }, "Start run"), status));

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const v = Object.fromEntries(new FormData(form).entries());
    const num = (key) => Number(v[key]);
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    status.className = "muted";
    status.textContent = "Creating...";
    try {
      const config = {
        goal: v.goal, model: v.model, budget_usd: num("budget"), max_steps: num("max_steps"),
        max_tokens: num("max_tokens"), rate_per_min: num("rate_per_min"),
        max_history_chars: num("max_history_chars"),
        show_time_left: v.show_time_left === "on",
        allow_finish: v.allow_finish === "on",
      };
      if (v.system_prompt.trim()) config.system_prompt = v.system_prompt;
      const json = (body) => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const spec = await api("/api/agent-specs", json({ name: v.name, config }));
      const agents = Array.from({ length: num("agents") }, (_, i) => ({ agent_id: `agent-${i + 1}`, spec_id: spec.id }));
      let channels = [];
      if (v.comm === "all" && agents.length > 1) channels = [{ name: "all", members: agents.map((a) => a.agent_id) }];
      if (v.comm === "custom") {
        channels = v.channels.split("\n").map((line) => line.trim()).filter(Boolean).map((line) => {
          const [name, members = ""] = line.split(":");
          return { name: name.trim().replace(/^#/, ""), members: members.split(",").map((m) => m.trim()).filter(Boolean) };
        });
      }
      const experiment = await api("/api/experiments", json({
        name: v.name, agents, duration_s: Math.max(1, Math.round(num("duration") * num("duration_unit"))),
        budget_usd: num("budget"), channels, dm_policy: v.dm === "on" ? "shared_channel" : "none" }));
      const run = await api(`/api/experiments/${experiment.id}/runs`, { method: "POST" });
      location.hash = `#/runs/${run.id}`;
    } catch (err) {
      status.className = "error";
      status.textContent = `Could not start: ${err.message}`;
      button.disabled = false;
    }
  });
  app.replaceChildren(el("p", {}, el("a", { href: "#/" }, "← All runs")), el("h1", {}, "New run"), form);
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
      if (action === "again") {
        const next = await api(`/api/experiments/${state.run.experiment_id}/runs`, { method: "POST" });
        location.hash = `#/runs/${next.id}`;
        return;
      }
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
        burnCard(run.burn),
        el("div", { class: "card" }, el("div", { class: "label" }, "Started"),
          el("div", {}, time(run.started_at)))),
      el("div", { class: "controls" },
        buttons.map((action) => el("button", {
          type: "button", "data-action": action,
          class: action === "kill" || action === "stop" ? "danger" : "primary",
          onclick: () => control(action),
        }, action[0].toUpperCase() + action.slice(1))),
        el("button", { type: "button", "data-action": "again", onclick: () => control("again") }, "Run again"),
        el("a", { class: "button", href: `/api/runs/${runId}/export`, download: `fishbowl-${runId}.tar.gz` }, "Export")),
      el("h2", {}, "Agents"),
      el("table", {},
        el("thead", {}, el("tr", {}, ["Agent", "State", "Restarts", "Exit", "Spent"].map((h) => el("th", {}, h)))),
        el("tbody", {}, run.agents.map((a) => el("tr", {},
          el("td", {}, a.agent_id), el("td", {}, badge(a.state)), el("td", {}, a.restarts),
          el("td", {}, a.exit_code ?? "–"), el("td", {}, spentBar(a.budget)))))));
  }

  function burnCard(burn) {
    if (!burn) return el("div", { class: "card" }, el("div", { class: "label" }, "Pace"),
      el("div", { class: "muted" }, "after the first minute"));
    if (burn.final) return el("div", { class: "card", "data-burn": "" },
      el("div", { class: "label" }, "Pace"),
      el("div", { class: "value" }, `${usd(burn.usd_per_hour)}/h`),
      el("div", { class: "muted" }, "average over the run"));
    const lasts = burn.budget_lasts_s;
    return el("div", { class: `card${burn.budget_runs_out_first ? " warn" : ""}`, "data-burn": "" },
      el("div", { class: "label" }, "Pace"),
      el("div", { class: "value" }, `${usd(burn.usd_per_hour)}/h`),
      el("div", {}, lasts === null ? "no spending yet"
        : burn.budget_runs_out_first ? `budget runs out in ${duration(lasts)}, before the time limit`
        : `budget lasts ${duration(lasts)} at this pace`));
  }

  function renderBody() {
    const tabs = el("div", { class: "tabs" },
      [["conversation", "Conversation"],
       ["messages", `Messages (${state.events.filter((e) => e.type.startsWith("message.") && e.type !== "message.read").length})`],
       ["events", `Events (${state.events.length})`]].map(([key, label]) =>
        el("button", { type: "button", class: state.tab === key ? "active" : "",
                       onclick: () => { state.tab = key; renderBody(); } }, label)));
    const view = { conversation, messages: messagesView, events: eventsTable }[state.tab] || conversation;
    body.replaceChildren(tabs, view());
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
      // Each request logs only its new messages (older events: the full list).
      const messages = e.payload.new_messages || e.payload.messages || [];
      if (goal === null) goal = messages.find((m) => m.role === "user");
      for (const m of messages) if (m.role === "tool") results[m.tool_call_id] = m.content;
    }
    const items = [];
    let step = 0;
    for (const e of mine) {
      if (e.type === "llm.response") items.push(responseStep(e, ++step, results));
      else if (e.type === "message.sent" && e.agent_id === state.agent) items.push(el("div", { class: "step report" },
        el("div", { class: "head" }, el("span", {}, `sent to ${e.payload.channel ? "#" + e.payload.channel : e.payload.to}`), el("span", {}, clock(e.ts))),
        el("div", { class: "content" }, e.payload.text)))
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

  // Messages between agents, as the gateway recorded them: sent and refused.
  function messagesView() {
    const config = state.experiment ? state.experiment.config : {};
    const channels = config.channels || [];
    const rows = state.events.filter((e) => e.type === "message.sent" || e.type === "message.rejected")
      .map((e) => {
        const p = e.payload;
        const target = p.channel ? `#${p.channel}` : p.to ? `→ ${p.to}` : "?";
        const rejected = e.type === "message.rejected";
        return el("tr", { class: rejected ? "rejected" : "" },
          el("td", { class: "ts" }, clock(e.ts)),
          el("td", {}, p.from || e.agent_id),
          el("td", {}, target),
          el("td", { class: "summary" }, rejected ? `refused: ${p.reason}` : p.text));
      });
    return el("div", {},
      el("div", { class: "filters" },
        channels.length
          ? channels.map((c) => el("span", { class: "badge" }, `#${c.name}: ${c.members.join(", ")}`))
          : el("span", { class: "muted" }, "No channels: every agent is isolated."),
        el("span", { class: "muted" }, ` direct messages: ${config.dm_policy === "none" ? "off" : "between agents sharing a channel"}`)),
      rows.length
        ? el("table", { class: "events messages" },
            el("thead", {}, el("tr", {}, ["Time", "From", "To", "Message"].map((h) => el("th", {}, h)))),
            el("tbody", {}, rows))
        : el("div", { class: "empty" }, "No messages."));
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
      case "llm.request": return `${p.model}, max ${p.max_tokens} tokens, ${p.message_count ?? (p.messages || []).length} messages (${(p.new_messages || p.messages || []).length} new), reserved ${usd(p.reserved_usd)}`;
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
