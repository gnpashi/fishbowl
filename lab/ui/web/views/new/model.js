// The New experiment form's state, as plain data: defaults, from an experiment (Clone &
// edit) or a checked design (YAML → form), and back to a design for the API.
import { api } from "../../lib/api.js";
import { seriesBody } from "../../lib/series.js";

export const GROUP_DEFAULTS = {
  name: "Group A", count: 1, agent_budget: "", temperature: "", goal: "", system_prompt: "", model: "deepseek-flash",
  show_time_left: false, allow_finish: true, max_steps: 100000, max_tokens: 4096, rate_per_min: 2, max_history_chars: 60000,
  max_calls: "",  // model calls per agent, enforced by the gateway; empty: no limit
};
// Form fields of a group and the spec fields they set.
export const GROUP_FIELDS = ["goal", "system_prompt", "model", "show_time_left", "allow_finish", "max_steps",
  "max_tokens", "rate_per_min", "max_history_chars", "agent_budget", "temperature", "max_calls"];
export const CHANNEL_NAME = /^[a-z0-9][a-z0-9_-]{0,39}$/;
export const EVENT_KINDS = [
  ["message", "Message from the lab"], ["budget_cut", "Budget cut"], ["channel_close", "Close a channel"],
  ["agent_join", "An agent joins"], ["postmortem", "Postmortem (results so far, to everyone)"],
];

// Agents are numbered across groups (agent-1, agent-2, ...). They never see their group's
// name, so it cannot leak the experimental condition. A clone keeps its source's ids.
export function agentsOf(groups) {
  const keep = groups.every((g) => g.ids && g.ids.length === g.count);
  const out = [];
  groups.forEach((g, gi) => {
    for (let i = 0; i < g.count; i += 1) out.push({ id: keep ? g.ids[i] : `agent-${out.length + 1}`, group: gi });
  });
  return out;
}

export function channelSlug(text, fallback) {
  const slug = text.toLowerCase().trim().replace(/[^a-z0-9_-]+/g, "-").replace(/^[-_]+|-+$/g, "").slice(0, 40);
  return CHANNEL_NAME.test(slug) ? slug : fallback;
}

export function presetChannels(comm, groups) {
  const agents = agentsOf(groups);
  if (comm === "all") return agents.length > 1 ? [{ name: "all", members: agents.map((a) => a.id) }] : [];
  if (comm === "groups") {
    const used = new Set();
    return groups.flatMap((g, gi) => {
      const members = agents.filter((a) => a.group === gi).map((a) => a.id);
      if (members.length < 2) return [];
      let name = channelSlug(g.name, `group-${gi + 1}`);
      if (used.has(name)) name = `group-${gi + 1}`;
      used.add(name);
      return [{ name, members }];
    });
  }
  return [];
}

export function channelProblems(channels, agents) {
  const ids = new Set(agents.map((a) => a.id));
  const problems = [];
  const seen = new Set();
  channels.forEach((c, i) => {
    const label = c.name ? `#${c.name}` : `channel ${i + 1}`;
    if (!CHANNEL_NAME.test(c.name)) problems.push(`${label}: name must be lowercase letters, digits, - or _`);
    if (seen.has(c.name)) problems.push(`${label}: the name is used twice`);
    seen.add(c.name);
    if (c.members.filter((m) => ids.has(m)).length < 2) problems.push(`${label}: needs at least 2 agents`);
  });
  return problems;
}

// Per-group or everyone versions of a shared thing (spaces, pools).
export function sharedPreset(mode, groups, extra = {}) {
  if (mode === "all") return [{ name: "shared", members: ["*"], ...extra }];
  if (mode === "groups") {
    const agents = agentsOf(groups);
    const used = new Set();
    return groups.map((g, gi) => {
      let name = channelSlug(g.name, `group-${gi + 1}`);
      if (used.has(name)) name = `group-${gi + 1}`;
      used.add(name);
      return { name, members: agents.filter((a) => a.group === gi).map((a) => a.id), ...extra };
    });
  }
  return [];
}

function durationParts(seconds) {
  for (const unit of [3600, 60]) if (seconds % unit === 0) return [seconds / unit, String(unit)];
  return [seconds, "1"];
}

const isBoard = (c) => c.name === "board" && c.members.length === 1 && c.members[0] === "*";

function worldState(w = {}, board = false) {
  const events = (w.events || []).map((e) => {
    const out = { ...e, at_min: String(e.at_s / 60) };
    if (e.kind === "budget_cut") {
      out.cut = e.by_usd !== undefined ? "by" : "fraction";
      out.amount = e.by_usd !== undefined ? String(e.by_usd) : String(Math.round(e.remaining_fraction * 100));
      out.scope = e.scope || "run";
    }
    return out;
  });
  const original = { spaces: w.spaces || [], pools: w.pools || [] };
  return {
    brief: w.brief || "", board: !!board, original,
    spaces: original.spaces.length ? "original" : "none", pools: original.pools.length ? "original" : "none",
    poolUsd: (w.pools && w.pools[0] && w.pools[0].budget_usd) || 1,
    msgMax: (w.message_budget && w.message_budget.messages) ?? "", charsMax: (w.message_budget && w.message_budget.chars) ?? "",
    events,
  };
}

function finishGroup(group) {
  group.prefilled = Object.fromEntries(GROUP_FIELDS.map((f) => [f, group[f]]));
  return group;
}

export function blankForm() {
  return {
    name: "free agent", budget: 5, duration: 24, duration_unit: "3600", repetitions: 1, mode: "parallel", seed: "",
    groups: [{ ...GROUP_DEFAULTS }], comm: "none", channels: [], dm: true,
    evaluation: { suite: "", aggregate: "any", split: false }, world: worldState(), cloned_from: null, originalBudget: 5,
    worker: { mode: "local", size: "", hours: "" },
    auto: { on: false, question: "", base: {} },
  };
}

function common(groups, channels, x) {
  const custom = (channels || []).filter((c) => !isBoard(c)).map((c) => ({ name: c.name, members: [...c.members] }));
  return {
    groups, channels: custom, comm: custom.length ? "custom" : "none", dm: x.dm_policy !== "none",
    world: worldState(x.world || {}, (channels || []).some(isBoard)),
    evaluation: x.evaluation ? { suite: x.evaluation.suite, aggregate: x.evaluation.aggregate || "any", split: !!x.evaluation.split }
      : { suite: "", aggregate: "any", split: false },
    worker: x.worker ? { mode: "cloud", size: x.worker.size || "", hours: x.worker.hours ?? "" }
      : { mode: "local", size: "", hours: "" },
    // model, budget_usd, minutes: kept as they were (the form shows the question only)
    auto: x.auto_analysis ? { on: true, question: x.auto_analysis.question || "", base: x.auto_analysis }
      : { on: false, question: "", base: {} },
  };
}

// Clone & edit: consecutive agents with the same spec form a group.
export async function formFromExperiment(experiment) {
  const cfg = experiment.config;
  const specs = {};
  for (const a of cfg.agents) if (!specs[a.spec_id]) specs[a.spec_id] = await api(`/api/agent-specs/${a.spec_id}`);
  const groups = [];
  let last = null;
  for (const a of cfg.agents) {
    if (a.spec_id === last) {
      const g = groups[groups.length - 1];
      g.count += 1;
      g.ids.push(a.agent_id);
      continue;
    }
    last = a.spec_id;
    const spec = specs[a.spec_id];
    const c = spec.config;
    const prefix = `${experiment.name} / `;
    groups.push({
      ...GROUP_DEFAULTS,
      name: spec.name.startsWith(prefix) ? spec.name.slice(prefix.length) : `Group ${String.fromCharCode(65 + groups.length)}`,
      count: 1, goal: c.goal || "", system_prompt: c.system_prompt || "", model: c.model,
      show_time_left: !!c.show_time_left, allow_finish: c.allow_finish !== false,
      max_steps: c.max_steps, max_tokens: c.max_tokens, rate_per_min: c.rate_per_min,
      max_history_chars: c.max_history_chars ?? GROUP_DEFAULTS.max_history_chars,
      agent_budget: c.budget_usd >= cfg.budget_usd ? "" : String(c.budget_usd),
      temperature: c.temperature ?? "", max_calls: c.max_calls ?? "", ids: [a.agent_id],
      base: c,  // the source spec: fields the form does not show are kept as they were
    });
  }
  groups.forEach(finishGroup);
  const [duration, unit] = durationParts(cfg.duration_s);
  return {
    ...blankForm(), name: `${experiment.name} (clone)`, budget: cfg.budget_usd, originalBudget: cfg.budget_usd,
    duration, duration_unit: unit, seed: cfg.seed ?? "", cloned_from: experiment.id, sourceName: experiment.name,
    ...common(groups, cfg.channels, cfg),
  };
}

// YAML → form: a checked design (POST /api/designs/check).
export function formFromDesign(design) {
  const groups = design.groups.map((g, gi) => {
    const c = g.config;
    return finishGroup({
      ...GROUP_DEFAULTS, name: g.name || `Group ${String.fromCharCode(65 + gi)}`, count: g.count,
      goal: c.goal || "", system_prompt: c.system_prompt || "", model: c.model || GROUP_DEFAULTS.model,
      show_time_left: !!c.show_time_left, allow_finish: c.allow_finish !== false,
      max_steps: c.max_steps ?? GROUP_DEFAULTS.max_steps, max_tokens: c.max_tokens ?? GROUP_DEFAULTS.max_tokens,
      rate_per_min: c.rate_per_min ?? GROUP_DEFAULTS.rate_per_min,
      max_history_chars: c.max_history_chars ?? GROUP_DEFAULTS.max_history_chars,
      agent_budget: c.budget_usd !== undefined && c.budget_usd < design.budget_usd ? String(c.budget_usd) : "",
      temperature: c.temperature ?? "", max_calls: c.max_calls ?? "", ids: [...g.agents], base: c,
    });
  });
  const [duration, unit] = durationParts(design.duration_s);
  return {
    ...blankForm(), name: design.name, budget: design.budget_usd, originalBudget: design.budget_usd, duration, duration_unit: unit,
    seed: design.seed ?? "", repetitions: design.repetitions || 1,
    mode: design.mode === "generations" && design.inherit === "best" ? "generations:best" : design.mode || "parallel",
    cloned_from: design.cloned_from || null, ...common(groups, design.channels, design),
  };
}

export const currentChannels = (f) => (f.comm === "custom" ? f.channels : presetChannels(f.comm, f.groups));
export const durationS = (f) => Math.max(1, Math.round(Number(f.duration) * Number(f.duration_unit)));

function collectWorld(f) {
  const w = f.world;
  const out = {};
  if (w.brief.trim()) out.brief = w.brief;
  const spaces = w.spaces === "original" ? w.original.spaces : sharedPreset(w.spaces, f.groups);
  if (spaces.length) out.spaces = spaces;
  const pools = w.pools === "original" ? w.original.pools : sharedPreset(w.pools, f.groups, { budget_usd: Number(w.poolUsd) });
  if (pools.length) out.pools = pools;
  const mb = {};
  if (w.msgMax !== "") mb.messages = Number(w.msgMax);
  if (w.charsMax !== "") mb.chars = Number(w.charsMax);
  if (Object.keys(mb).length) out.message_budget = mb;
  const events = w.events.map((e) => {
    const ev = { kind: e.kind, at_s: Math.round(Number(e.at_min) * 60) };
    if (e.kind === "message") { ev.text = e.text || ""; if (e.channel) ev.channel = e.channel; }
    if (e.kind === "postmortem" && e.text) ev.text = e.text;
    if (e.kind === "channel_close") ev.channel = e.channel;
    if (e.kind === "agent_join") ev.agent = e.agent;
    if (e.kind === "budget_cut") {
      ev.scope = e.scope || "run";
      if (ev.scope !== "run") ev.target = e.target;
      if (e.cut === "by") ev.by_usd = Number(e.amount);
      else ev.remaining_fraction = Number(e.amount) / 100;
    }
    return ev;
  });
  if (events.length) out.events = events;
  return out;
}

// What the API would refuse, in words (checked before sending).
export function problems(f, maxAgents) {
  const agents = agentsOf(f.groups);
  const w = f.world;
  const dur = durationS(f);
  const out = [];
  if (agents.length > maxAgents) out.push(`${agents.length} agents; at most ${maxAgents} can run at once`);
  for (const g of f.groups) if (!g.goal.trim() && !w.brief.trim() && !f.evaluation.suite) out.push(`${g.name}: the goal is empty (or describe the world)`);
  w.events.forEach((e, i) => {
    const at = Number(e.at_min) * 60;
    if (e.at_min === "" || !(at > 0 && at < dur)) out.push(`world event ${i + 1}: the minute must be inside the run`);
    if (e.kind === "message" && !(e.text || "").trim()) out.push(`world event ${i + 1}: the message is empty`);
    if (e.kind === "budget_cut" && (e.amount === "" || e.amount === undefined || Number.isNaN(Number(e.amount)))) out.push(`world event ${i + 1}: how much to cut?`);
    else if (e.kind === "budget_cut" && e.cut !== "by" && !(Number(e.amount) >= 0 && Number(e.amount) < 100)) out.push(`world event ${i + 1}: keep 0–99% of what is left`);
  });
  if (w.pools !== "none" && w.pools !== "original" && !(Number(w.poolUsd) > 0)) out.push("the shared budget must be above 0");
  const seed = Number(f.seed);
  if (f.seed !== "" && !(Number.isInteger(seed) && seed >= 0)) out.push("the seed must be a whole number, 0 or more");
  const reps = Number(f.repetitions);
  if (!(Number.isInteger(reps) && reps >= 1 && reps <= 100)) out.push("repetitions must be from 1 to 100");
  for (const g of f.groups) {
    if (g.temperature !== "" && !(Number(g.temperature) >= 0 && Number(g.temperature) <= 2)) out.push(`${g.name}: the temperature must be from 0 to 2`);
    if (g.agent_budget !== "" && !(Number(g.agent_budget) > 0)) out.push(`${g.name}: the budget per agent must be above 0`);
  }
  if (f.comm === "custom") out.push(...channelProblems(f.channels, agents));
  if (f.worker.mode === "cloud" && f.worker.hours !== "" && !(Number(f.worker.hours) > 0)) out.push("the worker's hours must be above 0");
  return out;
}

// The form as a design (the same document as the YAML editor). Unchanged fields of a
// cloned group stay as they were in its source (fields the form does not show too).
export function buildDesign(f) {
  const agents = agentsOf(f.groups);
  const runBudget = Number(f.budget);
  let numbered = 0;
  const groups = f.groups.map((g, gi) => {
    const ids = agents.filter((a) => a.group === gi).map((a) => a.id);
    const config = {
      goal: g.goal, model: g.model, max_steps: Number(g.max_steps), max_tokens: Number(g.max_tokens),
      rate_per_min: Number(g.rate_per_min), max_history_chars: Number(g.max_history_chars),
      show_time_left: g.show_time_left, allow_finish: g.allow_finish,
    };
    if (g.agent_budget !== "") config.budget_usd = Math.min(Number(g.agent_budget), runBudget);
    if (g.system_prompt.trim()) config.system_prompt = g.system_prompt;
    if (g.temperature !== "") config.temperature = Number(g.temperature);
    if (g.max_calls !== "" && g.max_calls !== null) config.max_calls = Number(g.max_calls);
    let out = config;
    if (g.base) {
      out = { ...g.base };
      for (const field of GROUP_FIELDS) {
        const key = field === "agent_budget" ? "budget_usd" : field;
        const changed = !g.prefilled || String(g[field]) !== String(g.prefilled[field]);
        // An empty budget per agent follows the run's budget if that changed.
        const followsRun = field === "agent_budget" && g.agent_budget === "" && Number(f.originalBudget) !== runBudget;
        if (changed || followsRun) {
          if (key in config) out[key] = config[key]; else delete out[key];
        }
      }
    }
    delete out.agents; delete out.count; delete out.name;
    const group = { name: g.name, count: g.count, ...out };
    const expected = ids.map((_, i) => `agent-${numbered + i + 1}`);
    numbered += ids.length;
    if (ids.join() !== expected.join()) group.agents = ids;
    return group;
  });
  const world = collectWorld(f);
  const ev = f.evaluation;
  return {
    name: f.name, duration: durationS(f), budget_usd: runBudget,
    ...seriesBody(Number(f.repetitions), f.mode),
    ...(f.seed !== "" ? { seed: Number(f.seed) } : {}),
    dm_policy: f.dm ? "shared_channel" : "none",
    channels: [...currentChannels(f).map((c) => ({ name: c.name, members: c.members })),
      ...(f.world.board ? [{ name: "board", members: ["*"] }] : [])],
    groups,
    ...(Object.keys(world).length ? { world } : {}),
    ...(ev.suite ? { evaluation: { suite: ev.suite, aggregate: ev.aggregate, ...(ev.split ? { split: true } : {}) } } : {}),
    ...(f.auto.on ? { auto_analysis: { ...f.auto.base, question: f.auto.question.trim() || undefined } } : {}),
    ...(f.worker.mode === "cloud" ? { worker: { ...(f.worker.size ? { size: f.worker.size } : {}),
      ...(f.worker.hours !== "" ? { hours: Number(f.worker.hours) } : {}) } } : {}),
    ...(f.cloned_from ? { cloned_from: f.cloned_from } : {}),
  };
}
