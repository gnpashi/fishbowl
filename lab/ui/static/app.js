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

// SVG elements, built like el(): attributes only, text as text nodes.
const SVG_NS = "http://www.w3.org/2000/svg";
function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child === undefined || child === null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}
const svgIcon = (cls) => svg("svg", { width: 12, height: 12, viewBox: "0 0 12 12", class: "icon" },
  cls === "tl-note" ? svg("path", { d: "M1,2 h10 l-5,8 z", class: cls }) : svg("circle", { cx: 6, cy: 6, r: 5, class: cls }));

async function api(path, options = {}) {
  const opts = { ...options, headers: { ...(options.headers || {}) } };
  if (opts.method && opts.method !== "GET") opts.headers["X-Fishbowl-Request"] = "1";
  const response = await fetch(path, opts);
  const isJson = (response.headers.get("content-type") || "").includes("json");
  const body = isJson ? await response.json() : await response.text();
  if (!response.ok) throw new Error((body && body.detail) || `HTTP ${response.status}`);
  return body;
}

// Redrawing replaces elements, and a new element starts scrolled to its start: a table or a
// code block the reader had scrolled sideways, or a long report, would jump back every few
// seconds. swap(root, ...children) = root.replaceChildren(...children), then every scroller
// inside (tables, code blocks) and the window go back where they were. (When the number of
// scrollers changed, the page's structure did: only the window is put back.)
function swap(root, ...children) {
  const scrollers = () => [...root.querySelectorAll(".scroll, pre, [data-keep-scroll]")];
  const before = scrollers().map((n) => [n.scrollLeft, n.scrollTop]);
  const x = window.scrollX, y = window.scrollY;
  root.replaceChildren(...children);
  const after = scrollers();
  if (after.length === before.length) after.forEach((n, i) => { n.scrollLeft = before[i][0]; n.scrollTop = before[i][1]; });
  window.scrollTo(x, y);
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
  else if (/^#\/experiments\/exp-[a-z0-9]+$/.test(location.hash)) experimentView(location.hash.split("/").pop());
  else if (location.hash === "#/new") newRunView();
  else if (location.hash === "#/compare") compareView();
  else if (location.hash === "#/settings") settingsView();
  else if (/^#\/new\/exp-[a-z0-9]+$/.test(location.hash)) newRunView({ experimentId: location.hash.split("/").pop() });
  else if (/^#\/new\/yaml\/exp-[a-z0-9]+$/.test(location.hash)) newRunView({ yamlOf: location.hash.split("/").pop() });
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

const SERIES_MODES = [["parallel", "all at once"], ["sequential", "one after another"],
  ["generations", "as generations: each starts from the previous one's files"],
  ["generations:best", "as generations: everyone starts from the best scorer's files"]];
const seriesLabel = (series) => (series ? `${series.mode === "generations" ? "gen " : ""}${series.index + 1}/${series.of}` : "");
const seriesBody = (repetitions, modeValue) => {
  const [mode, inherit] = modeValue.split(":");
  return { repetitions, mode, ...(inherit ? { inherit } : {}) };
};

// An evaluation's outcome in a few characters: ✓ / ✗ with the score, or its status.
function evalBadge(evaluation) {
  if (!evaluation) return el("span", { class: "muted" }, "–");
  if (evaluation.status !== "done") return el("span", { class: "muted" }, evaluation.status === "running" ? "evaluating…" : "to evaluate");
  return el("span", { class: evaluation.success ? "eval-ok" : "eval-bad", title: `${evaluation.suite}: score ${evaluation.score}` },
    `${evaluation.success ? "✓" : "✗"} ${Math.round(evaluation.score * 100)}%`);
}

// --- runs list ----------------------------------------------------------------------

// A download icon (SVG, so it needs no font or image file).
const downloadIcon = () => svg("svg", { width: 16, height: 16, viewBox: "0 0 16 16", class: "icon-download", "aria-hidden": "true" },
  svg("path", { d: "M8 1.5v8.5M4.5 6.5 8 10l3.5-3.5M2 12.5v1.5h12v-1.5", fill: "none", stroke: "currentColor",
    "stroke-width": 1.6, "stroke-linecap": "round", "stroke-linejoin": "round" }));

const exportLink = (href, label) => el("a", { href, download: true, class: "icon-button", title: label, "aria-label": label,
  onclick: (e) => e.stopPropagation() }, downloadIcon());

// Runs picked for a batch export; kept across the list's refreshes.
const selectedRuns = new Set();

// Delete (hide) an ended run or an experiment with its runs; the events are kept.
async function deleteItem(kind, id, label, after) {
  const what = kind === "run" ? `run ${id}` : `experiment "${label}" and all its runs`;
  if (!confirm(`Delete ${what}? It disappears from the lists and Compare. The recorded events are kept.`)) return;
  try {
    await api(`/api/${kind === "run" ? "runs" : "experiments"}/${id}`, { method: "DELETE" });
    toast(`Deleted ${kind === "run" ? id : label}`);
    after();
  } catch (err) { toast(`Not deleted: ${err.message}`); }
}

const ended = (run) => run.state === "finished" || run.state === "failed";

// Experiments opened in the list (an accordion: closed by default); kept across refreshes.
const openExperiments = new Set();

// One run's row; `render` redraws the table after a change. `indent`: under its experiment.
function runRow(run, number, { picked, pick, render, indent = false }) {
  return el("tr", { class: `clickable${picked ? " picked" : ""}${indent ? " in-experiment" : ""}`, onclick: () => (location.hash = `#/runs/${run.id}`) },
    el("td", { class: "pick" }, pick),
    el("td", { class: "run-cell" }, el("a", { href: `#/runs/${run.id}` }, `#${number}`), " ",
      el("span", { class: "muted opt" }, run.id, run.series ? ` · ${seriesLabel(run.series)}` : "")),
    el("td", {}, badge(run.state), run.end_reason ? el("span", { class: "muted" }, ` ${run.end_reason}`) : null),
    el("td", { class: "opt" }, run.agents.length),
    el("td", {}, evalBadge(run.evaluation)),
    el("td", { class: "opt" }, time(run.started_at || run.created_at)),
    el("td", { class: "opt" }, duration(runDuration(run))),
    el("td", {}, spentBar(run.budget)),
    el("td", { class: "pick nowrap" }, exportLink(`/api/runs/${run.id}/export`, `Export ${run.id}`),
      ended(run) ? el("button", { type: "button", class: "icon-button danger delete-run", title: `Delete ${run.id}`,
        "aria-label": `Delete ${run.id}`, onclick: (e) => { e.stopPropagation(); deleteItem("run", run.id, run.id, render); } }, "×") : null));
}

const RUN_COLUMNS = ["Run", "State", "Agents", "Result", "Started", "Time", "Spent"];

// An experiment's result in one line: how many of its ended runs passed the evaluation.
function experimentSummary(runs) {
  const done = runs.filter((r) => r.evaluation && r.evaluation.status === "done");
  const passed = done.filter((r) => r.evaluation.success).length;
  const spent = runs.reduce((t, r) => t + ((r.budget && r.budget.spent_usd) || 0), 0);
  return [`${runs.length} run${runs.length === 1 ? "" : "s"}`,
    done.length ? ` · ${passed}/${done.length} passed` : "", ` · ${usd(spent)}`].join("");
}

// Add runs to an experiment, in the experiment (seeds continue from its earlier runs).
async function addRuns(experimentId, count = 1, modeValue = "parallel") {
  await api(`/api/experiments/${experimentId}/series`, { method: "POST",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(seriesBody(count, modeValue)) });
}

async function runsView() {
  let timer;
  let lastSignature = "";
  const render = async () => {
    try {
      const [runs, experiments] = await Promise.all([api("/api/runs"), api("/api/experiments")]);
      for (const id of [...selectedRuns]) if (!runs.some((r) => r.id === id)) selectedRuns.delete(id);
      const signature = JSON.stringify([runs, experiments, [...selectedRuns].sort(), [...openExperiments].sort()]);
      if (signature === lastSignature) return;  // nothing changed: leave the page (and its scroll) alone
      lastSignature = signature;
      const pick = (run) => {
        const box = el("input", { type: "checkbox", class: "pick-run", "data-run": run.id, checked: selectedRuns.has(run.id),
          "aria-label": `Select ${run.id} for export`, onclick: (e) => e.stopPropagation() });
        box.addEventListener("change", () => { box.checked ? selectedRuns.add(run.id) : selectedRuns.delete(run.id); render(); });
        return box;
      };
      const all = el("input", { type: "checkbox", id: "pick-all", "aria-label": "Select all runs",
        checked: runs.length > 0 && runs.every((r) => selectedRuns.has(r.id)) });
      all.addEventListener("change", () => {
        for (const r of runs) all.checked ? selectedRuns.add(r.id) : selectedRuns.delete(r.id);
        render();
      });
      const n = selectedRuns.size;
      const toolbar = el("div", { class: "toolbar" },
        n ? el("a", { class: "button primary", id: "export-selected", download: true,
              href: `/api/export?runs=${encodeURIComponent([...selectedRuns].join(","))}` },
            downloadIcon(), ` Export ${n} run${n === 1 ? "" : "s"} (one file)`)
          : el("span", { class: "muted" }, "Click an experiment to see its runs. Tick runs (or a whole experiment) to export several in one file."),
        n ? el("button", { type: "button", onclick: () => { selectedRuns.clear(); render(); } }, "Clear") : null);
      // Every run belongs to an experiment: runs are grouped under theirs, newest group first.
      const byExperiment = new Map(experiments.map((e) => [e.id, []]));
      for (const run of runs) (byExperiment.get(run.experiment_id) || byExperiment.set(run.experiment_id, []).get(run.experiment_id)).push(run);
      const newest = (list, exp) => (list.length ? list[list.length - 1].created_at : exp ? exp.created_at : "");
      const groups = [...byExperiment.entries()].map(([id, list]) => {
        const exp = experiments.find((e) => e.id === id);
        return { id, exp, list, name: exp ? exp.name : (list[0] && list[0].experiment_name) || id };
      }).sort((a, b) => newest(b.list, b.exp).localeCompare(newest(a.list, a.exp)));
      const rows = groups.flatMap((g) => {
        const boxes = g.list.length > 0 && g.list.every((r) => selectedRuns.has(r.id));
        const groupBox = el("input", { type: "checkbox", class: "pick-experiment", "aria-label": `Select the runs of ${g.name}`,
          checked: boxes, disabled: g.list.length === 0 });
        groupBox.addEventListener("change", () => {
          for (const r of g.list) groupBox.checked ? selectedRuns.add(r.id) : selectedRuns.delete(r.id);
          render();
        });
        const open = openExperiments.has(g.id);
        const toggle = () => { open ? openExperiments.delete(g.id) : openExperiments.add(g.id); render(); };
        const head = el("tr", { class: "exp-row clickable", "data-experiment": g.id, onclick: (e) => { if (!e.target.closest("a, button, input")) toggle(); } },
          el("td", { class: "pick" }, groupBox),
          el("td", { colspan: 7 },
            el("button", { type: "button", class: "exp-toggle", "aria-expanded": String(open),
              title: open ? "Hide the runs" : "Show the runs", onclick: toggle }, open ? "▾" : "▸"), " ",
            el("a", { href: `#/experiments/${g.id}`, class: "exp-name" }, g.name),
            el("span", { class: "muted" }, ` · ${experimentSummary(g.list)}`)),
          el("td", { class: "pick nowrap" },
            el("button", { type: "button", class: "add-run", title: "Add one more run to this experiment",
              onclick: async () => { try { await addRuns(g.id); toast("Run added"); render(); } catch (err) { toast(`Not added: ${err.message}`); } } }, "+ Run"),
            el("button", { type: "button", class: "icon-button danger delete-experiment", title: `Delete ${g.name}`,
              "aria-label": `Delete experiment ${g.name}`, onclick: () => deleteItem("experiment", g.id, g.name, render) }, "×")));
        return [head, ...(open ? g.list.map((run, i) => runRow(run, i + 1, { picked: selectedRuns.has(run.id), pick: pick(run), render, indent: true })) : [])];
      });
      swap(app,
        el("h1", {}, "Experiments"),
        groups.length ? toolbar : null,
        groups.length
          ? el("table", { class: "runs" },
              el("thead", {}, el("tr", {}, el("th", { class: "pick" }, all),
                RUN_COLUMNS.map((h) => el("th", { class: ["Agents", "Started", "Time"].includes(h) ? "opt" : "" }, h)),
                el("th", { class: "pick" }, el("span", { class: "sr-only" }, "Export")))),
              el("tbody", {}, rows))
          : el("div", { class: "empty" }, "No experiments yet. Press New run."));
    } catch (err) {
      app.replaceChildren(el("div", { class: "empty" }, `Cannot load runs: ${err.message}`));
    }
  };
  await render();
  timer = setInterval(render, 3000);
  cleanup = () => clearInterval(timer);
}

// Markdown as DOM nodes (a model wrote it: never HTML). Headings, paragraphs, lists, tables,
// fenced code, quotes, rules; inline `code`, **bold**, *italic*, links as plain text, and
// each [event N] becomes whatever opts.cite(id) returns.
function renderMarkdown(text, opts = {}) {
  const cite = opts.cite || ((id) => document.createTextNode(`[event ${id}]`));
  const LIST = "#?\\d+(?:\\s*(?:,|and|&)\\s*#?\\d+)*";  // 12 or 12, 15 and 20
  const INLINE = new RegExp("(`[^`\\n]+`)|(\\*\\*[^*\\n]+\\*\\*)|(\\[events?\\s+" + LIST + "[^\\]\\n]*\\])|(\\[[^\\]\\n]+\\]\\([^)\\n]+\\))|(\\*[^*\\s][^*\\n]*\\*)", "gi");
  const inline = (line) => {
    const out = [];
    let last = 0;
    for (const m of line.matchAll(INLINE)) {
      if (m.index > last) out.push(document.createTextNode(line.slice(last, m.index)));
      const t = m[0];
      if (m[1]) out.push(el("code", {}, t.slice(1, -1)));
      else if (m[2]) out.push(el("strong", {}, ...inline(t.slice(2, -2))));
      else if (m[3]) {  // [event 12] or [event 12, 15 in every run]: each id is a citation of its own
        const parts = t.match(new RegExp("^\\[events?\\s+(" + LIST + ")([^\\]]*)\\]$", "i"));
        parts[1].match(/\d+/g).forEach((id, k) => { if (k) out.push(document.createTextNode(" ")); out.push(cite(Number(id))); });
        if (parts[2].trim()) out.push(document.createTextNode(parts[2]));
      }
      else if (m[4]) {
        const label = t.slice(1, t.indexOf("]("));
        out.push(document.createTextNode(label), el("span", { class: "muted" }, ` (${t.slice(t.indexOf("](") + 2, -1)})`));
      } else out.push(el("em", {}, ...inline(t.slice(1, -1))));
      last = m.index + t.length;
    }
    if (last < line.length) out.push(document.createTextNode(line.slice(last)));
    return out;
  };
  const cells = (line) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
  const isRule = (l) => /^\s*([-*_])(\s*\1){2,}\s*$/.test(l);
  const isTableSep = (l) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(l);
  const lines = String(text).replace(/\r\n?/g, "\n").split("\n");
  const root = el("div", { class: "md" });
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i += 1; continue; }
    const fence = line.match(/^\s*(```|~~~)/);
    if (fence) {
      const body = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith(fence[1])) { body.push(lines[i]); i += 1; }
      i += 1;
      root.append(el("pre", {}, el("code", {}, body.join("\n"))));
      continue;
    }
    const heading = line.match(/^(#{1,6})\s+(.*?)\s*#*\s*$/);
    if (heading) {
      const level = Math.min(5, heading[1].length + 1);  // the page has its own h1
      root.append(el(`h${level}`, {}, ...inline(heading[2])));
      i += 1;
      continue;
    }
    if (isRule(line)) { root.append(el("hr")); i += 1; continue; }
    if (line.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const head = cells(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) { rows.push(cells(lines[i])); i += 1; }
      root.append(el("div", { class: "scroll" }, el("table", { class: "md-table" },
        el("thead", {}, el("tr", {}, head.map((h) => el("th", {}, ...inline(h))))),
        el("tbody", {}, rows.map((r) => el("tr", {}, head.map((_, k) => el("td", {}, ...inline(r[k] || "")))))))));
      continue;
    }
    if (/^\s*>/.test(line)) {
      const body = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) { body.push(lines[i].replace(/^\s*>\s?/, "")); i += 1; }
      root.append(el("blockquote", {}, ...inline(body.join(" "))));
      continue;
    }
    const item = line.match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
    if (item) {
      const ordered = /\d/.test(item[2]);
      const list = el(ordered ? "ol" : "ul", {});
      while (i < lines.length) {
        const m = lines[i].match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
        if (!m) break;
        const depth = Math.min(3, Math.floor(m[1].replace(/\t/g, "  ").length / 2));
        list.append(el("li", { class: depth ? `md-depth-${depth}` : "" }, ...inline(m[3])));
        i += 1;
        // a wrapped line of the same item
        while (i < lines.length && lines[i].trim() && /^\s{2,}\S/.test(lines[i]) && !/^\s*([-*+]|\d+[.)])\s+/.test(lines[i])) {
          list.lastChild.append(document.createTextNode(` ${lines[i].trim()}`));
          i += 1;
        }
      }
      root.append(list);
      continue;
    }
    const para = [];
    while (i < lines.length && lines[i].trim() && !/^\s*(```|~~~|#{1,6}\s|>|([-*+]|\d+[.)])\s)/.test(lines[i]) && !isRule(lines[i])
      && !(lines[i].includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1]))) {
      para.push(lines[i].trim());
      i += 1;
    }
    if (!para.length) { para.push(line.trim()); i += 1; }
    root.append(el("p", {}, ...inline(para.join(" "))));
  }
  return root;
}

// An analysis report; each [event N] becomes whatever `linkFor(id, runId)` returns, or a mark
// when the event does not exist in the runs it studied.
function renderReport(text, citations, linkFor) {
  const unknown = new Set((citations && citations.unknown) || []);
  const runs = (citations && citations.runs) || {};
  const node = renderMarkdown(text, { cite: (id) => unknown.has(id)
    ? el("span", { class: "eval-bad", title: "No such event here" }, `[event ${id}] (no such event)`)
    : linkFor(id, runs[String(id)]) });
  node.classList.add("analysis-report");
  return node;
}

// Analysis of a whole experiment: an agent that studies every ended run together.
function experimentAnalysis(experimentId) {
  const question = el("textarea", { id: "analysis-question", placeholder: "Optional: a question to answer first, e.g. what did the runs that succeeded do differently?" });
  const model = el("select", { id: "analysis-model" });
  api("/api/models").then((models) => model.replaceChildren(...models.map((m) =>
    el("option", { value: m.name, ...(m.name === "deepseek-flash" ? { selected: true } : {}) },
      `${m.name} ($${m.price_in_per_m}/$${m.price_out_per_m} per M)`)))).catch(() => {});
  const budget = el("input", { id: "analysis-budget", type: "number", min: "0.01", max: "5", step: "0.01", value: "0.20" });
  const minutes = el("input", { id: "analysis-minutes", type: "number", min: "1", max: "120", step: "1", value: "20" });
  const list = el("div");
  const start = el("button", { type: "button", class: "primary", id: "analysis-start", onclick: async () => {
    start.disabled = true;
    try {
      await api(`/api/experiments/${experimentId}/analyses`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: question.value.trim() || null, model: model.value || null,
          budget_usd: Number(budget.value), duration_s: Math.round(Number(minutes.value) * 60) }) });
      toast("Analysis queued");
      await load();
    } catch (err) { toast(`Not started: ${err.message}`); }
    start.disabled = false;
  } }, "Analyse all runs");
  let lastSignature = "";
  const load = async () => {
    let analyses;
    try { analyses = await api(`/api/experiments/${experimentId}/analyses`); } catch { return; }
    const signature = JSON.stringify(analyses);
    if (signature === lastSignature) return;
    lastSignature = signature;
    swap(list, ...(analyses.length ? analyses.map((a) => {
      const spent = a.budget ? ` · ${usd(a.budget.spent_usd)} of ${usd(a.budget.budget_usd)}` : "";
      const cited = a.citations ? (a.citations.unknown.length
        ? el("span", { class: "eval-bad" }, `${a.citations.unknown.length} of ${a.citations.cited.length} cited events do not exist in these runs`)
        : el("span", { class: "eval-ok" }, `all ${a.citations.cited.length} cited events exist`)) : null;
      const over = a.state === "finished" || a.state === "failed";
      return el("div", { class: "card analysis" },
        el("div", { class: "head" }, el("a", { href: `#/runs/${a.run_id}` }, a.run_id),
          el("span", { class: "muted" }, ` ${a.state}${a.end_reason ? ` (${a.end_reason})` : ""} · ${a.model}${spent}`)),
        a.question ? el("div", { class: "muted" }, `Question: ${a.question}`) : null,
        cited,
        a.report !== null
          ? renderReport(a.report, a.citations, (id, runId) => el("a", { href: runId ? `#/runs/${runId}` : "#", class: "cite",
              title: runId ? `Event ${id} of ${runId}: open the run, then Events` : "" }, `[event ${id}]`))
          : el("div", { class: "muted" }, over ? "No report: the agent did not write report.md." : "Working… the report appears when its run ends."));
    }) : [el("div", { class: "muted" }, "No analyses of this experiment yet.")]));
  };
  load();
  const timer = setInterval(load, 5000);
  return {
    timer,
    node: el("div", { class: "analyses", id: "experiment-analysis" },
      el("h2", {}, "Analysis"),
      el("p", { class: "muted" }, "An analysis agent gets a copy of the export of every ended run of this experiment (one folder per run) in a sandbox of its own, and studies them together: what is the same, where and why the runs differ. It must check its claims with code and cite events as [event N]; the lab checks that each cited event exists in these runs, not that the claim is right. Its cost is a run of its own, not the experiment's."),
      el("div", { class: "analysis-form" },
        el("label", {}, "Question ", question), el("label", {}, "Model ", model),
        el("label", {}, "Budget (USD) ", budget), el("label", {}, "Minutes ", minutes), start),
      list),
  };
}

// An experiment: its runs, and adding more runs to it.
async function experimentView(experimentId) {
  let experiment;
  try { experiment = await api(`/api/experiments/${experimentId}`); }
  catch (err) { app.replaceChildren(el("p", {}, el("a", { href: "#/" }, "← All runs")), el("div", { class: "empty" }, `Cannot load experiment: ${err.message}`)); return; }
  const config = experiment.config;
  const count = el("input", { type: "number", id: "add-count", min: 1, max: 100, value: 3, "aria-label": "Number of runs" });
  const mode = el("select", { id: "add-mode", "aria-label": "How to run them" }, SERIES_MODES.map(([value, label]) => el("option", { value }, label)));
  const list = el("div");
  const heading = el("div");
  const analysis = experimentAnalysis(experimentId);
  let lastSignature = "";
  const render = async () => {
    try {
      const runs = (await api("/api/runs")).filter((r) => r.experiment_id === experimentId);
      const signature = JSON.stringify(runs);
      if (signature === lastSignature) return;
      lastSignature = signature;
      const pick = () => el("span");
      swap(heading, el("div", { class: "muted", id: "experiment-summary" }, experimentSummary(runs)),
        runs.length > 0 ? el("a", { class: "button", id: "export-experiment", download: true,
          href: `/api/export?runs=${encodeURIComponent(runs.map((r) => r.id).join(","))}` }, downloadIcon(), " Export all runs") : null);
      swap(list, runs.length
        ? el("table", { class: "runs" },
            el("thead", {}, el("tr", {}, el("th", { class: "pick" }),
              RUN_COLUMNS.map((h) => el("th", { class: ["Agents", "Started", "Time"].includes(h) ? "opt" : "" }, h)),
              el("th", { class: "pick" }))),
            el("tbody", {}, runs.map((run, i) => runRow(run, i + 1, { picked: false, pick: pick(), render }))))
        : el("div", { class: "empty" }, "No runs yet. Add some below."));
    } catch (err) { list.replaceChildren(el("div", { class: "empty" }, `Cannot load runs: ${err.message}`)); }
  };
  app.replaceChildren(el("p", {}, el("a", { href: "#/" }, "← All runs")),
    el("h1", {}, experiment.name),
    el("div", { class: "muted" }, experiment.id, ` · ${config.agents.length} agent${config.agents.length === 1 ? "" : "s"} · ${duration(config.duration_s)} · budget ${usd(config.budget_usd)}`,
      config.seed !== undefined ? ` · seed ${config.seed}` : ""),
    heading, list,
    el("h2", {}, "Add runs"),
    el("div", { class: "panel" }, "Add ", count, " run(s) to this experiment, ", mode, " ",
      el("button", { type: "button", class: "primary", id: "add-go", onclick: async () => {
        try { await addRuns(experimentId, Number(count.value), mode.value); toast("Runs added"); render(); }
        catch (err) { toast(`Not added: ${err.message}`); }
      } }, "Add"),
      el("div", { class: "muted" }, "They are runs of this experiment, with the same conditions and new seeds (the experiment's seed + the number of its earlier runs, + 0, 1, ...). Generations run one after another and start from the files of the one before.")),
    analysis.node,
    el("div", { class: "controls" },
      el("a", { class: "button", id: "clone", href: `#/new/${experiment.id}` }, "Clone & edit"),
      el("a", { class: "button", href: `#/new/yaml/${experiment.id}`, title: "This experiment as YAML" }, "YAML"),
      el("button", { type: "button", class: "danger", id: "delete-experiment",
        onclick: () => deleteItem("experiment", experiment.id, experiment.name, () => (location.hash = "#/")) }, "Delete experiment")));
  await render();
  const timer = setInterval(render, 3000);
  cleanup = () => { clearInterval(timer); clearInterval(analysis.timer); };
}

// --- providers: balance in the header, keys and checks in Settings ------------------

const ago = (t) => {
  if (!t) return "never";
  const s = Math.max(0, Math.round(Date.now() / 1000 - t));
  return s < 90 ? `${s}s ago` : s < 5400 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`;
};
const money = (v, currency) => `${currency === "USD" || !currency ? "$" : currency + " "}${Number(v).toFixed(2)}`;

// The account balance as the gateway last read it, in the header (refreshed every minute).
async function refreshBalance() {
  const chip = document.getElementById("balance");
  if (!chip) return;
  try {
    const providers = await api("/api/providers");
    const p = providers.find((x) => x.status && x.status.balance);
    const bad = providers.find((x) => x.status && x.status.ok === false && x.kind === "openai");
    chip.className = `balance${bad ? " bad" : ""}`;
    chip.textContent = p ? `${p.name} ${money(p.status.balance.total, p.status.balance.currency)}` : bad ? `${bad.name}: key problem` : "";
  } catch { chip.textContent = ""; }
}
refreshBalance();
setInterval(refreshBalance, 60000);

async function settingsView() {
  let providers;
  try {
    providers = await api("/api/providers");
  } catch (err) {
    app.replaceChildren(el("div", { class: "empty" }, `Cannot load providers: ${err.message}`));
    return;
  }
  const card = (p) => {
    const s = p.status;
    const source = p.ui_key ? `set here (${p.ui_key.hint}, ${ago(p.ui_key.set_at)})`
      : s && s.key_source === "env" ? "from .env in the VM" : p.kind === "mock" ? "none needed" : "none";
    const keyInput = el("input", { type: "password", id: `key-${p.name}`, placeholder: "paste a new API key", autocomplete: "off", spellcheck: "false" });
    const busy = el("span", { class: "muted" });
    const waitForCheck = async (requestedAt) => {
      busy.textContent = "Checking…";
      for (let i = 0; i < 20; i++) {
        await new Promise((r) => setTimeout(r, 1500));
        const now = (await api("/api/providers")).find((x) => x.name === p.name);
        if (now.status && now.status.checked_at >= requestedAt - 1) { settingsView(); refreshBalance(); return; }
      }
      busy.textContent = "No answer from the gateway yet (is it running?).";
    };
    const json = (body) => ({ method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const spend = (x, label) => x ? el("div", {}, `${label}: the provider's balance fell by ${money(x.provider_spent, x.currency)}; the lab recorded ${money(x.lab_recorded, "USD")}`,
      x.topped_up ? el("span", { class: "muted" }, " (the balance was topped up in between: not comparable)") : null) : null;
    return el("div", { class: "provider card" },
      el("div", { class: "head" }, el("strong", {}, p.name), el("span", { class: "muted" }, ` ${p.kind}`)),
      p.kind === "openai" ? [
        el("div", {}, "Key: ", source),
        el("div", {}, "Status: ", !s ? el("span", { class: "muted" }, "not checked yet")
          : s.ok ? el("span", { class: "eval-ok" }, `works (checked ${ago(s.checked_at)})`)
          : el("span", { class: "eval-bad" }, `${s.error || "failed"} (checked ${ago(s.checked_at)})`)),
        s && s.balance ? el("div", {}, "Balance: ", el("strong", {}, money(s.balance.total, s.balance.currency))) : null,
        spend(p.spending_24h, "Last 24 h"), spend(p.spending_all, "Since the first reading"),
        el("div", { class: "key-row" }, keyInput,
          el("button", { type: "button", class: "primary", id: `save-${p.name}`, onclick: async () => {
            if (!keyInput.value.trim()) return;
            try {
              const r = await api(`/api/providers/${p.name}/key`, json({ key: keyInput.value.trim() }));
              keyInput.value = "";
              toast("Key saved");
              waitForCheck(r.check_requested_at);
            } catch (err) { toast(`Not saved: ${err.message}`); }
          } }, "Save key"),
          el("button", { type: "button", id: `check-${p.name}`, onclick: async () => {
            const r = await api(`/api/providers/${p.name}/check`, { method: "POST" });
            waitForCheck(r.check_requested_at);
          } }, "Test"),
          p.ui_key ? el("button", { type: "button", class: "danger", onclick: async () => {
            if (!confirm(`Remove the key set here for ${p.name}? The gateway falls back to .env, if it has one.`)) return;
            const r = await api(`/api/providers/${p.name}/key`, { method: "DELETE" });
            toast(r.removed ? "Key removed" : "No key to remove");
            settingsView();
          } }, "Remove") : null),
        busy,
      ] : el("div", { class: "muted" }, "Runs in the gateway itself; no key, no cost."));
  };
  const models = el("div", { id: "models-section" }, el("p", { class: "muted" }, "Loading models…"));
  app.replaceChildren(el("p", {}, el("a", { href: "#/" }, "← All runs")), el("h1", {}, "Settings"),
    el("h2", {}, "Model providers"),
    el("p", { class: "muted" }, "A key saved here is stored on the lab's data disk for the gateway only. It is never shown again, sent to agents, logged or exported. The gateway checks keys and reads the balance every 10 minutes, or when you press Test."),
    el("div", { class: "providers" }, providers.map(card)),
    models);
  modelsSection(providers).then((section) => models.replaceChildren(section))
    .catch((err) => models.replaceChildren(el("div", { class: "error" }, `Cannot load models: ${err.message}`)));
}

// Models: the ones agents can be given, and a provider's catalog to add more from.
async function modelsSection(providers) {
  let models = [];
  try { models = await api("/api/models"); } catch { /* shown empty */ }
  const perM = (v) => `$${Number(v).toFixed(v < 1 ? 3 : 2)}`;
  const list = el("div", { class: "scroll" }, el("table", { class: "comparison", id: "models" },
    el("thead", {}, el("tr", {}, ["", "Model", "Provider", "In / M", "Cached / M", "Out / M"].map((h) => el("th", {}, h)))),
    el("tbody", {}, models.map((m) => el("tr", {},
      el("td", {}, m.added ? el("button", { type: "button", class: "danger", onclick: async () => {
        if (!confirm(`Remove ${m.name}? Runs that used it keep its prices.`)) return;
        try { await api(`/api/models/${m.name}`, { method: "DELETE" }); toast("Model removed"); settingsView(); }
        catch (err) { toast(`Not removed: ${err.message}`); }
      } }, "Remove") : el("span", { class: "muted small" }, m.mock ? "test" : "providers.yaml")),
      el("td", {}, m.name), el("td", {}, m.provider),
      el("td", {}, perM(m.price_in_per_m)), el("td", {}, perM(m.price_in_cached_per_m)), el("td", {}, perM(m.price_out_per_m)))))));
  const catalogs = providers.filter((p) => p.has_catalog).map((p) => {
    const q = el("input", { type: "search", id: `catalog-q-${p.name}`, placeholder: "search, e.g. qwen, llama, gemini", spellcheck: "false" });
    const out = el("div", { class: "catalog", id: `catalog-${p.name}` });
    const load = async () => {
      let r;
      try { r = await api(`/api/providers/${p.name}/catalog?limit=40&q=${encodeURIComponent(q.value)}`); }
      catch (err) { out.replaceChildren(el("div", { class: "error" }, err.message)); return; }
      if (!r.fetched_at) { out.replaceChildren(el("div", { class: "muted" }, "Not fetched yet: press Refresh catalog.")); return; }
      out.replaceChildren(
        el("div", { class: "muted small" }, `${r.matches} of ${r.total} models that can call tools, cheapest first (fetched ${ago(r.fetched_at)}). Prices are the catalog's, per million tokens.`),
        el("div", { class: "scroll" }, el("table", { class: "comparison" },
          el("thead", {}, el("tr", {}, ["", "Model", "In / M", "Out / M", "Context"].map((h) => el("th", {}, h)))),
          el("tbody", {}, r.models.map((m) => el("tr", {},
            el("td", {}, m.added_as ? el("span", { class: "muted small" }, `added as ${m.added_as}`)
              : el("button", { type: "button", class: "add-model", onclick: async () => {
                try {
                  const added = await api("/api/models", { method: "POST", headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ provider: p.name, upstream: m.id }) });
                  toast(`Added ${added.name}`); settingsView();
                } catch (err) { toast(`Not added: ${err.message}`); }
              } }, "Add")),
            el("td", {}, m.name, el("div", { class: "muted small" }, m.id, m.reasoning ? " · reasoning" : "")),
            el("td", {}, perM(m.price_in_per_m)), el("td", {}, perM(m.price_out_per_m)),
            el("td", {}, m.context_length ? `${Math.round(m.context_length / 1000)}k` : "–")))))));
    };
    let timer;
    q.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(load, 300); });
    load();
    return el("div", { class: "card" }, el("h3", {}, `${p.name} catalog`),
      el("div", { class: "key-row" }, q, el("button", { type: "button", onclick: async () => {
        const r = await api(`/api/providers/${p.name}/catalog/refresh`, { method: "POST" });
        out.replaceChildren(el("div", { class: "muted" }, "Fetching…"));
        for (let i = 0; i < 20; i++) {
          await new Promise((res) => setTimeout(res, 1500));
          const c = await api(`/api/providers/${p.name}/catalog?limit=1`);
          if (c.fetched_at && c.fetched_at >= r.requested_at - 1) { load(); return; }
        }
        out.replaceChildren(el("div", { class: "muted" }, "No answer from the gateway yet (is it running?)."));
      } }, "Refresh catalog")), out);
  });
  return el("div", {}, el("h2", {}, "Models"),
    el("p", { class: "muted" }, "What agents can be given. Models added from a catalog are kept on the lab's data disk with the catalog's prices; the lab prices every call with them, and each run records them in its snapshot. Check a model's prices on the provider's site before a long experiment."),
    list, catalogs);
}

// --- compare experiments (stage 10) -------------------------------------------------

async function compareView() {
  app.replaceChildren(el("p", {}, el("a", { href: "#/" }, "← All runs")), el("h1", {}, "Compare experiments"),
    el("div", { class: "empty" }, "Loading…"));
  let rows;
  try {
    rows = await api("/api/comparison");
  } catch (err) {
    app.replaceChildren(el("div", { class: "empty" }, `Cannot load: ${err.message}`));
    return;
  }
  const chosen = new Set(rows.map((r) => r.experiment_id));
  const fmt = {
    success: (v) => `${Math.round(v * 100)}%`, score: (v) => `${Math.round(v * 100)}%`,
    cost_usd: (v) => `$${v.toFixed(4)}`, elapsed_s: (v) => duration(v),
    llm_calls: (v) => v.toFixed(1), messages_sent: (v) => v.toFixed(1),
  };
  const cell = (m, stat) => {
    if (!stat || stat.n === 0 || stat.mean === null) return el("td", { class: "muted" }, "–");
    return el("td", {}, fmt[m](stat.mean), stat.sd !== null ? el("span", { class: "muted" }, ` ± ${fmt[m](stat.sd)}`) : null,
      el("div", { class: "muted small" }, `N = ${stat.n}`,
        stat.ci ? ` · 95% CI ${fmt[m](stat.ci[0])}–${fmt[m](stat.ci[1])}` : ""));
  };
  const LABELS = { success: "success rate", score: "score", cost_usd: "cost", elapsed_s: "time" };
  const diffBox = el("div", { id: "differences" });
  // Every pair of the experiments shown: is the difference more than chance?
  const loadDiffs = async () => {
    const ids = rows.filter((r) => chosen.has(r.experiment_id)).map((r) => r.experiment_id);
    if (ids.length < 2) { diffBox.replaceChildren(); return; }
    diffBox.replaceChildren(el("div", { class: "muted" }, "Testing the differences…"));
    try {
      const r = await api(`/api/comparison?tests=true&experiments=${ids.join(",")}`);
      const tests = r.differences;
      if (!tests.length) { diffBox.replaceChildren(); return; }
      const verdict = (t) => t.p_adjusted < 0.05 ? el("span", { class: "eval-ok" }, "unlikely to be chance")
        : el("span", { class: "muted" }, t.n_a < 5 || t.n_b < 5 ? "could be chance (few runs)" : "could be chance");
      diffBox.replaceChildren(el("h2", {}, "Differences"),
        el("p", { class: "muted" }, `Each pair, each measure: the difference of means and a permutation test (p: how often random relabelling of the runs gives a difference at least this big). p is adjusted for the ${tests.length} tests shown (Holm), so a few small p-values do not appear by luck alone.`),
        el("div", { class: "scroll" }, el("table", { class: "comparison" },
          el("thead", {}, el("tr", {}, ["Experiments", "Measure", "Difference (second − first)", "p", "p adjusted", ""].map((h) => el("th", {}, h)))),
          el("tbody", {}, tests.map((t) => el("tr", {},
            el("td", {}, `${t.a_name} → ${t.b_name}`, el("div", { class: "muted small" }, `N = ${t.n_a} vs ${t.n_b}`)),
            el("td", {}, LABELS[t.metric] || t.metric),
            el("td", {}, `${t.difference > 0 ? "+" : ""}${fmt[t.metric](t.difference)}`),
            el("td", {}, t.p.toFixed(3)), el("td", {}, t.p_adjusted.toFixed(3)), el("td", {}, verdict(t))))))));
    } catch (err) { diffBox.replaceChildren(el("div", { class: "error" }, `Cannot test: ${err.message}`)); }
  };
  const table = el("div");
  const draw = () => {
    loadDiffs();
    const shown = rows.filter((r) => chosen.has(r.experiment_id));
    table.replaceChildren(shown.length ? el("div", { class: "scroll" }, el("table", { class: "comparison", id: "comparison" },
      el("thead", {}, el("tr", {}, ["Experiment", "Conditions", "Runs", "Success", "Score", "Cost", "Time", "Model calls", "Messages"]
        .map((h) => el("th", {}, h)))),
      el("tbody", {}, shown.flatMap((r) => [
        el("tr", { class: "clickable", onclick: () => { r.open = !r.open; draw(); } },
          el("td", {}, r.name), el("td", { class: "muted" }, `${r.agents} agent${r.agents === 1 ? "" : "s"}, ${r.channels} channel${r.channels === 1 ? "" : "s"}, $${r.budget_usd}, ${duration(r.duration_s)}${r.suite ? `, ${r.suite}` : ""}`),
          el("td", {}, r.runs.length),
          ...["success", "score", "cost_usd", "elapsed_s", "llm_calls", "messages_sent"].map((m) => cell(m, r.metrics[m]))),
        ...(r.open ? r.runs.map((run) => el("tr", { class: "sub" },
          el("td", {}, el("a", { href: `#/runs/${run.run_id}` }, run.run_id)),
          el("td", { class: "muted" }, [seriesLabel(run.series), run.end_reason].filter(Boolean).join(" · ")), el("td", {}, ""),
          el("td", {}, run.success === null ? "–" : run.success ? "✓" : "✗"), el("td", {}, run.score === null ? "–" : `${Math.round(run.score * 100)}%`),
          el("td", {}, `$${run.cost_usd.toFixed(4)}`), el("td", {}, duration(run.elapsed_s)), el("td", {}, run.llm_calls), el("td", {}, run.messages_sent))) : []),
      ])))) : el("div", { class: "empty" }, "Pick experiments above."));
  };
  app.replaceChildren(el("p", {}, el("a", { href: "#/" }, "← All runs")), el("h1", {}, "Compare experiments"),
    el("p", { class: "muted" }, "Finished runs of each experiment: mean ± standard deviation, N and a 95% confidence interval (where the true mean probably lies; wide with few runs). Click a row for its runs. A difference is a starting point: check the test below, the conditions, and what the agents actually did."),
    rows.length ? el("div", { class: "filters" }, rows.map((r) => {
      const box = el("input", { type: "checkbox", checked: true, "data-exp": r.experiment_id });
      box.addEventListener("change", () => { if (box.checked) chosen.add(r.experiment_id); else chosen.delete(r.experiment_id); draw(); });
      return el("label", { class: "pick" }, box, ` ${r.name}`);
    })) : el("div", { class: "empty" }, "No finished runs yet."),
    table, diffBox);
  draw();
}

// --- new run ----------------------------------------------------------------------------

// Defaults suit a long open-ended run: slow pace, short history, no practical step limit.
const NEW_RUN_DEFAULTS = {
  name: "free agent", budget: 5, duration: 24, duration_unit: "3600",
};
const GROUP_DEFAULTS = {
  name: "Group A", count: 1, agent_budget: "", temperature: "", goal: "", system_prompt: "", model: "deepseek-flash",
  show_time_left: false, allow_finish: true,
  max_steps: 100000, max_tokens: 4096, rate_per_min: 2, max_history_chars: 60000,
};
const CHANNEL_NAME = /^[a-z0-9][a-z0-9_-]{0,39}$/;

// Agents are numbered across groups (agent-1, agent-2, ...). They never see their
// group's name, so it cannot leak the experimental condition.
function agentsOf(groups) {
  // A clone keeps its source's agent ids while the groups keep their sizes.
  const keep = groups.every((g) => g.ids && g.ids.length === g.count);
  const out = [];
  groups.forEach((g, gi) => {
    for (let i = 0; i < g.count; i++)
      out.push({ id: keep ? g.ids[i] : `agent-${out.length + 1}`, group: gi });
  });
  return out;
}

// Form fields of a group and the spec fields they set.
const GROUP_FIELDS = ["goal", "system_prompt", "model", "show_time_left", "allow_finish", "max_steps",
  "max_tokens", "rate_per_min", "max_history_chars", "agent_budget", "temperature"];

function channelSlug(text, fallback) {
  const slug = text.toLowerCase().trim().replace(/[^a-z0-9_-]+/g, "-").replace(/^[-_]+|-+$/g, "").slice(0, 40);
  return CHANNEL_NAME.test(slug) ? slug : fallback;
}

// The channels a communication preset stands for.
function presetChannels(comm, groups) {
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

// Problems that would make the API refuse the experiment, in words.
function channelProblems(channels, agents) {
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

// Seconds as the largest whole unit, for prefilling the form.
function durationParts(seconds) {
  for (const unit of [3600, 60]) if (seconds % unit === 0) return [seconds / unit, String(unit)];
  return [seconds, "1"];
}

// The form's state from an existing experiment (for "Clone & edit"): consecutive agents
// with the same spec form a group.
const isBoard = (c) => c.name === "board" && c.members.length === 1 && c.members[0] === "*";

async function formFromExperiment(experiment) {
  const specs = {};
  for (const a of experiment.config.agents)
    if (!specs[a.spec_id]) specs[a.spec_id] = await api(`/api/agent-specs/${a.spec_id}`);
  const groups = [];
  let last = null;
  for (const a of experiment.config.agents) {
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
    const group = {
      ...GROUP_DEFAULTS,
      name: spec.name.startsWith(prefix) ? spec.name.slice(prefix.length) : `Group ${String.fromCharCode(65 + groups.length)}`,
      count: 1, goal: c.goal || "", system_prompt: c.system_prompt || "", model: c.model,
      show_time_left: !!c.show_time_left, allow_finish: c.allow_finish !== false,
      max_steps: c.max_steps, max_tokens: c.max_tokens, rate_per_min: c.rate_per_min,
      max_history_chars: c.max_history_chars ?? GROUP_DEFAULTS.max_history_chars,
      agent_budget: c.budget_usd >= experiment.config.budget_usd ? "" : String(c.budget_usd),
      temperature: c.temperature ?? "",
      ids: [a.agent_id],
      base: c,  // the source spec: fields the form does not show are kept as they were
    };
    group.prefilled = Object.fromEntries(GROUP_FIELDS.map((f) => [f, group[f]]));
    groups.push(group);
  }
  const [duration, unit] = durationParts(experiment.config.duration_s);
  return {
    name: `${experiment.name} (clone)`, budget: experiment.config.budget_usd, duration, duration_unit: unit,
    seed: experiment.config.seed ?? "", groups,
    // A board (members ["*"]) is the World section's checkbox, not a custom channel.
    channels: (experiment.config.channels || []).filter((c) => !isBoard(c))
      .map((c) => ({ name: c.name, members: [...c.members] })),
    board: (experiment.config.channels || []).some(isBoard),
    world: experiment.config.world || {},
    evaluation: experiment.config.evaluation || null,
    cloned_from: experiment.id,
    dm: experiment.config.dm_policy !== "none",
  };
}

// The form's state from a checked design (POST /api/designs/check), for "Open in form".
function formFromDesign(design) {
  const groups = design.groups.map((g, gi) => {
    const c = g.config;
    const group = {
      ...GROUP_DEFAULTS, name: g.name || `Group ${String.fromCharCode(65 + gi)}`, count: g.count,
      goal: c.goal || "", system_prompt: c.system_prompt || "", model: c.model || GROUP_DEFAULTS.model,
      show_time_left: !!c.show_time_left, allow_finish: c.allow_finish !== false,
      max_steps: c.max_steps ?? GROUP_DEFAULTS.max_steps, max_tokens: c.max_tokens ?? GROUP_DEFAULTS.max_tokens,
      rate_per_min: c.rate_per_min ?? GROUP_DEFAULTS.rate_per_min,
      max_history_chars: c.max_history_chars ?? GROUP_DEFAULTS.max_history_chars,
      agent_budget: c.budget_usd !== undefined && c.budget_usd < design.budget_usd ? String(c.budget_usd) : "",
      temperature: c.temperature ?? "", ids: [...g.agents], base: c,
    };
    group.prefilled = Object.fromEntries(GROUP_FIELDS.map((f) => [f, group[f]]));
    return group;
  });
  const [duration, unit] = durationParts(design.duration_s);
  return {
    name: design.name, budget: design.budget_usd, duration, duration_unit: unit, seed: design.seed ?? "",
    repetitions: design.repetitions, mode: design.mode, inherit: design.inherit, groups,
    channels: (design.channels || []).filter((c) => !isBoard(c)).map((c) => ({ name: c.name, members: [...c.members] })),
    board: (design.channels || []).some(isBoard), world: design.world || {}, evaluation: design.evaluation || null,
    dm: design.dm_policy !== "none", cloned_from: design.cloned_from || null,
  };
}

// --- the world (stage 9): what agents share and what happens to them --------------

const EVENT_KINDS = [
  ["message", "Message from the lab"], ["budget_cut", "Budget cut"],
  ["channel_close", "Close a channel"], ["agent_join", "An agent joins"],
  ["postmortem", "Postmortem (results so far, to everyone)"],
];

// Per-group or everyone versions of a shared thing (spaces, pools).
function sharedPreset(mode, groups, extra = {}) {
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

function worldSection(initial, board, getGroups, getChannels) {
  const w = initial || {};
  const original = { spaces: w.spaces || [], pools: w.pools || [] };
  const state = {
    brief: w.brief || "",
    board: !!board,
    spaces: original.spaces.length ? "original" : "none",
    pools: original.pools.length ? "original" : "none",
    poolUsd: (w.pools && w.pools[0] && w.pools[0].budget_usd) || 1,
    msgMax: (w.message_budget && w.message_budget.messages) ?? "",
    charsMax: (w.message_budget && w.message_budget.chars) ?? "",
    events: (w.events || []).map((e) => ({ ...e, at_min: String(e.at_s / 60) })),
  };
  const field = (label, hint, control) =>
    el("div", {}, el("label", { for: control.id }, label, hint ? el("span", { class: "hint" }, ` ${hint}`) : null), control);
  const input = (id, key, attrs = {}) => {
    const node = el(attrs.tag || "input", { id, ...attrs, tag: undefined });
    if (node.type === "checkbox") node.checked = state[key]; else node.value = state[key];
    node.addEventListener("input", () => { state[key] = node.type === "checkbox" ? node.checked : node.value; });
    return node;
  };
  const select = (id, key, options, onchange) => {
    const node = el("select", { id }, options.map(([value, label]) =>
      el("option", { value, selected: value === state[key] }, label)));
    node.addEventListener("change", () => { state[key] = node.value; if (onchange) onchange(); });
    return node;
  };
  const sharedOptions = (kind) => [["none", "None"], ["all", "One for everyone"], ["groups", "One per group"],
    ...(original[kind].length ? [["original", `As in the original (${original[kind].map((x) => x.name).join(", ")})`]] : [])];

  const poolUsd = input("f-pool-usd", "poolUsd", { type: "number", min: 0.01, step: 0.01 });
  const poolUsdField = field("Shared budget (USD each)", null, poolUsd);
  const showPoolUsd = () => { poolUsdField.hidden = state.pools === "none" || state.pools === "original"; };
  showPoolUsd();

  const eventsBox = el("div", { class: "world-events", id: "world-events" });
  function renderEvents() {
    const agents = agentsOf(getGroups()).map((a) => a.id);
    const channels = [...getChannels(), ...(state.board ? ["board"] : [])];
    eventsBox.replaceChildren(...state.events.map((e, i) => {
      const id = (k) => `ev${i}-${k}`;
      const bind = (k, node) => {
        if (e[k] !== undefined && e[k] !== null) node.value = e[k];
        else e[k] = node.value;
        node.addEventListener(node.tagName === "SELECT" ? "change" : "input", () => {
          e[k] = node.value;
          if (node.tagName === "SELECT" && ["kind", "scope", "cut"].includes(k)) renderEvents();
        });
        return node;
      };
      const opts = (list) => list.map(([v, l]) => el("option", { value: v }, l));
      const parts = [];
      if (e.kind === "message") {
        parts.push(bind("text", el("input", { id: id("text"), placeholder: "What everyone (or a channel) is told", class: "wide" })),
          bind("channel", el("select", { id: id("channel"), "aria-label": "To" },
            opts([["", "to everyone"], ...channels.map((c) => [c, `to #${c}`])]))));
      } else if (e.kind === "budget_cut") {
        parts.push(bind("scope", el("select", { id: id("scope"), "aria-label": "Whose budget" },
          opts([["run", "the run's budget"], ["pool", "a shared budget"], ["agent", "one agent's budget"]]))));
        if (e.scope === "agent") parts.push(bind("target", el("select", { id: id("target") }, opts(agents.map((a) => [a, a])))));
        if (e.scope === "pool") parts.push(bind("target", el("input", { id: id("target"), placeholder: "shared budget name", size: 12 })));
        parts.push(bind("cut", el("select", { id: id("cut"), "aria-label": "How" },
          opts([["fraction", "keep this % of what is left"], ["by", "take away this many USD"]]))),
          bind("amount", el("input", { id: id("amount"), type: "number", min: 0, step: "any", size: 6 })));
      } else if (e.kind === "channel_close") {
        parts.push(bind("channel", el("select", { id: id("channel") }, opts(channels.map((c) => [c, `#${c}`])))));
      } else if (e.kind === "agent_join") {
        parts.push(bind("agent", el("select", { id: id("agent") }, opts(agents.map((a) => [a, `${a} starts only then`])))));
      } else if (e.kind === "postmortem") {
        parts.push(bind("text", el("input", { id: id("text"), placeholder: "Optional words before the results", class: "wide" })));
      }
      return el("div", { class: "world-event" },
        el("span", {}, "At minute"),
        bind("at_min", el("input", { id: id("at"), type: "number", min: 0, step: "any", size: 4, "aria-label": "At minute" })),
        bind("kind", el("select", { id: id("kind"), "aria-label": "What happens" }, opts(EVENT_KINDS))),
        ...parts,
        el("button", { type: "button", class: "danger", "aria-label": `Remove event ${i + 1}`,
          onclick: () => { state.events.splice(i, 1); renderEvents(); } }, "×"));
    }), el("button", { type: "button", id: "add-world-event", onclick: () => {
      state.events.push({ kind: "message", at_min: "" });
      renderEvents();
    } }, "+ Add event"));
  }
  // Prefilled budget cuts: show them in the form's terms.
  for (const e of state.events) if (e.kind === "budget_cut") {
    e.cut = e.by_usd !== undefined ? "by" : "fraction";
    e.amount = e.by_usd !== undefined ? String(e.by_usd) : String(Math.round(e.remaining_fraction * 100));
  }
  renderEvents();

  const element = el("div", { class: "world" },
    field("The world", "(optional: what every agent is told about where it is, before its own goal; with it, a goal may be empty)",
      input("f-brief", "brief", { tag: "textarea", placeholder: "e.g. You are one of three settlers on an island…" })),
    el("label", { class: "check" }, input("f-board", "board", { type: "checkbox" }),
      " A bulletin board (#board) everyone reads and writes, including agents who join later"),
    el("div", { class: "row" },
      field("Shared files", "(spaces agents read and write together)", select("f-spaces", "spaces", sharedOptions("spaces"))),
      field("Shared budget", "(on top of each agent's own)", select("f-pools", "pools", sharedOptions("pools"), showPoolUsd)),
      poolUsdField),
    el("div", { class: "row" },
      field("Messages per agent", "(empty: no limit)", input("f-msg-max", "msgMax", { type: "number", min: 0, placeholder: "no limit" })),
      field("Message characters per agent", "(empty: no limit)", input("f-chars-max", "charsMax", { type: "number", min: 0, placeholder: "no limit" }))),
    el("h3", {}, "World events"),
    el("p", { class: "muted" }, "Things that happen at a set time in every run of this experiment: a crisis, news, a newcomer."),
    eventsBox);

  function collect() {
    const groups = getGroups();
    const world = {};
    if (state.brief.trim()) world.brief = state.brief;
    const spaces = state.spaces === "original" ? original.spaces : sharedPreset(state.spaces, groups);
    if (spaces.length) world.spaces = spaces;
    const pools = state.pools === "original" ? original.pools
      : sharedPreset(state.pools, groups, { budget_usd: Number(state.poolUsd) });
    if (pools.length) world.pools = pools;
    const mb = {};
    if (state.msgMax !== "") mb.messages = Number(state.msgMax);
    if (state.charsMax !== "") mb.chars = Number(state.charsMax);
    if (Object.keys(mb).length) world.message_budget = mb;
    const events = state.events.map((e) => {
      const out = { kind: e.kind, at_s: Math.round(Number(e.at_min) * 60) };
      if (e.kind === "message") { out.text = e.text || ""; if (e.channel) out.channel = e.channel; }
      if (e.kind === "postmortem" && e.text) out.text = e.text;
      if (e.kind === "channel_close") out.channel = e.channel;
      if (e.kind === "agent_join") out.agent = e.agent;
      if (e.kind === "budget_cut") {
        out.scope = e.scope || "run";
        if (out.scope !== "run") out.target = e.target;
        if (e.cut === "by") out.by_usd = Number(e.amount);
        else out.remaining_fraction = Number(e.amount) / 100;
      }
      return out;
    });
    if (events.length) world.events = events;
    return world;
  }

  function problems(durationS) {
    const out = [];
    state.events.forEach((e, i) => {
      const at = Number(e.at_min) * 60;
      if (e.at_min === "" || !(at > 0 && at < durationS)) out.push(`world event ${i + 1}: the minute must be inside the run`);
      if (e.kind === "message" && !(e.text || "").trim()) out.push(`world event ${i + 1}: the message is empty`);
      if (e.kind === "budget_cut" && (e.amount === "" || Number.isNaN(Number(e.amount)))) out.push(`world event ${i + 1}: how much to cut?`);
      if (e.kind === "budget_cut" && e.cut !== "by" && !(Number(e.amount) >= 0 && Number(e.amount) < 100)) out.push(`world event ${i + 1}: keep 0–99% of what is left`);
    });
    if (state.pools !== "none" && state.pools !== "original" && !(Number(state.poolUsd) > 0)) out.push("the shared budget must be above 0");
    return out;
  }

  return { element, collect, problems, hasBrief: () => !!state.brief.trim(), board: () => state.board, refresh: renderEvents };
}

async function newRunView(options = {}) {
  let models = [];
  let limits = {};
  let suites = [];
  let source = null;
  let prefill = null;
  let startYaml = "";
  try {
    [models, limits, suites] = await Promise.all([api("/api/models"), api("/api/limits"), api("/api/eval-suites")]);
    if (options.experimentId) {
      source = await api(`/api/experiments/${options.experimentId}`);
      prefill = await formFromExperiment(source);
    } else if (options.design) {
      prefill = formFromDesign(options.design);
    } else if (options.yamlOf) {
      // Edit an experiment as YAML: a new experiment, recorded as cloned from it.
      const got = await api(`/api/experiments/${options.yamlOf}/design`);
      const design = { ...got.design, name: `${got.design.name} (clone)`, cloned_from: options.yamlOf };
      startYaml = (await api("/api/designs/render", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ design }) })).yaml;
    } else if (options.yaml) {
      startYaml = options.yaml;
    }
  } catch (err) {
    app.replaceChildren(el("div", { class: "empty" }, `Cannot load models: ${err.message}`));
    return;
  }
  const d = prefill || { ...NEW_RUN_DEFAULTS, seed: "", dm: true };
  const maxAgents = limits.max_concurrent_agents || Infinity;  // null: no limit
  const groups = prefill ? prefill.groups : [{ ...GROUP_DEFAULTS }];
  let comm = prefill && prefill.channels.length ? "custom" : "none";
  let channels = prefill ? prefill.channels : [];  // used when comm === "custom"
  const currentChannels = () => (comm === "custom" ? channels : presetChannels(comm, groups));
  const worldUi = worldSection(prefill ? prefill.world : {}, prefill ? prefill.board : false, () => groups,
    () => currentChannels().map((c) => c.name));

  const input = (name, attrs) => el("input", { name, id: `f-${name}`, ...attrs });
  const field = (label, hint, control) =>
    el("div", {}, el("label", { for: control.id }, label, hint ? el("span", { class: "hint" }, ` ${hint}`) : null), control);
  const total = () => groups.reduce((n, g) => n + g.count, 0);

  // One group: its own goal, prompt, model and settings; `count` identical agents.
  function groupCard(g, gi) {
    const id = (name) => `g${gi}-${name}`;
    const bind = (name, { tag = "input", ...attrs } = {}, cast = (x) => x) => {
      const control = el(tag, { id: id(name), ...attrs });
      if (control.type === "checkbox") control.checked = g[name];
      else control.value = g[name];
      control.addEventListener("input", () => {
        g[name] = control.type === "checkbox" ? control.checked : cast(control.value);
        if (name === "count" || name === "name") refreshAgents();
      });
      return control;
    };
    const gfield = (label, hint, control) => field(label, hint, control);
    const modelSelect = el("select", { id: id("model") },
      models.map((m) => el("option", { value: m.name, selected: m.name === g.model },
        m.mock ? `${m.name} (fake, free)`
               : `${m.name} ($${m.price_in_per_m} in / $${m.price_out_per_m} out per M tokens)`)));
    modelSelect.addEventListener("change", () => { g.model = modelSelect.value; });
    const check = (name, text, hint) => el("label", { class: "check" },
      bind(name, { type: "checkbox" }), ` ${text}`, hint ? el("span", { class: "hint" }, ` ${hint}`) : null);
    const range = el("span", { class: "muted group-agents", id: id("agents") });
    return el("fieldset", { class: "group" },
      el("div", { class: "group-head" },
        bind("name", { class: "group-name", maxlength: 80, "aria-label": "Group name" }),
        range,
        el("span", { class: "spacer" }),
        el("button", { type: "button", title: "Add a group with the same settings", onclick: () => {
          groups.splice(gi + 1, 0, { ...g, name: nextGroupName() });
          renderGroups();
        } }, "Duplicate"),
        groups.length > 1
          ? el("button", { type: "button", class: "danger", onclick: () => { groups.splice(gi, 1); renderGroups(); } }, "Remove")
          : null),
      el("div", { class: "row" },
        gfield("Agents in this group", "(identical copies)", bind("count", { type: "number", min: 1 }, (x) => Math.max(1, Math.round(Number(x) || 1)))),
        gfield("Budget per agent (USD)", "(empty: up to the run's budget)",
          bind("agent_budget", { type: "number", min: 0.01, step: 0.01, placeholder: "run budget" }))),
      gfield("Model", null, modelSelect),
      gfield("Goal", "(the first message each agent gets)",
        bind("goal", { tag: "textarea", placeholder: "What should the agents do? (may be empty if the world is described below)" })),
      gfield("System prompt", "(optional; empty uses the agent's default)", bind("system_prompt", { tag: "textarea" })),
      check("show_time_left", "Tell the agent how much time is left", "(added to every tool result; an experimental condition)"),
      check("allow_finish", "Let the agent end its session", "(the finish tool; unchecked, it runs until time or budget runs out)"),
      el("details", {}, el("summary", {}, "Advanced"),
        el("div", { class: "row" },
          gfield("Max steps", null, bind("max_steps", { type: "number", min: 1 }, Number)),
          gfield("Max tokens per call", "(reasoning + answer)", bind("max_tokens", { type: "number", min: 16 }, Number))),
        el("div", { class: "row" },
          gfield("Model calls per minute", null, bind("rate_per_min", { type: "number", min: 1 }, Number)),
          gfield("History kept (characters)", null, bind("max_history_chars", { type: "number", min: 2000 }, Number))),
        el("div", { class: "row" },
          gfield("Temperature", "(empty: the model's default; sent only where the model supports it)",
            bind("temperature", { type: "number", min: 0, max: 2, step: 0.1, placeholder: "default" })))));
  }

  function nextGroupName() {
    const taken = new Set(groups.map((g) => g.name));
    for (let i = 0; i < 26; i++) {
      const name = `Group ${String.fromCharCode(65 + i)}`;
      if (!taken.has(name)) return name;
    }
    return `Group ${groups.length + 1}`;
  }

  const groupsBox = el("div", { id: "groups" });
  const agentsLine = el("div", { class: "muted", id: "agents-line" });
  const commBox = el("div", { id: "comm-box" });
  const addGroup = el("button", { type: "button", id: "add-group", onclick: () => {
    groups.push({ ...groups[groups.length - 1], name: nextGroupName(), count: 1 });
    renderGroups();
  } }, "+ Add group");

  function renderGroups() {
    groupsBox.replaceChildren(...groups.map(groupCard));
    refreshAgents();
  }

  // Counts or names changed: agent numbering, the communication editor and limits.
  function refreshAgents() {
    const agents = agentsOf(groups);
    groups.forEach((g, gi) => {
      const mine = agents.filter((a) => a.group === gi).map((a) => a.id);
      const span = groupsBox.querySelector(`#g${gi}-agents`);
      if (span) span.textContent = mine.length > 1 ? `${mine[0]} … ${mine[mine.length - 1]}` : mine[0] || "";
    });
    const over = agents.length > maxAgents;
    // Memory, not a count, is what limits a run: each agent may use up to its cap.
    const need = agents.length * (limits.agent_memory_mb || 0);
    const available = (limits.memory || {}).available_mb;
    const tight = available && need > available;
    agentsLine.className = over || tight ? "error" : "muted";
    agentsLine.textContent = `${agents.length} agent${agents.length === 1 ? "" : "s"} in total` +
      (over ? ` — at most ${maxAgents} can run at once` : "") +
      (need ? ` · up to ${need} MB of memory` : "") +
      (available ? ` (the VM has ${available} MB free now${tight ? ": agents may be killed for lack of memory" : ""})` : "");
    for (const c of channels) c.members = c.members.filter((m) => agents.some((a) => a.id === m));
    renderComm();
    worldUi.refresh();
  }

  function renderComm() {
    const agents = agentsOf(groups);
    const options = [["none", "None: every agent alone"], ["all", "One channel for all agents"]];
    if (groups.length > 1) options.push(["groups", "One channel per group"]);
    options.push(["custom", "Custom"]);
    if (!options.some(([v]) => v === comm)) comm = "none";
    const select = el("select", { id: "f-comm", name: "comm", "aria-label": "Communication" },
      options.map(([value, label]) => el("option", { value, selected: value === comm }, label)));
    select.addEventListener("change", () => {
      if (select.value === "custom" && comm !== "custom") {
        // Start from what was chosen before, so custom is an edit, not a blank page.
        channels = presetChannels(comm, groups);
        if (!channels.length && agents.length > 1)
          channels = [{ name: "pair", members: agents.slice(0, 2).map((a) => a.id) }];
      }
      comm = select.value;
      renderComm();
    });
    const shown = comm === "custom" ? channels : presetChannels(comm, groups);
    const children = [select];
    if (comm === "custom") children.push(channelEditor(agents));
    children.push(commSummary(shown, agents));
    commBox.replaceChildren(...children);
  }

  // A row per channel: its name and a toggle per agent.
  function channelEditor(agents) {
    const groupLabel = (a) => (groups.length > 1 ? groups[a.group].name : "");
    const rows = channels.map((c, ci) => {
      const name = el("input", { class: "channel-name", id: `ch${ci}-name`, value: c.name, maxlength: 40,
        "aria-label": "Channel name", placeholder: "name" });
      name.addEventListener("input", () => {
        const clean = name.value.toLowerCase().replace(/\s+/g, "-").replace(/^#/, "");
        if (clean !== name.value) name.value = clean;
        c.name = clean;
        refreshSummary();
      });
      const chips = agents.map((a) => {
        const on = c.members.includes(a.id);
        const chip = el("button", { type: "button", class: `chip${on ? " on" : ""}`, id: `ch${ci}-${a.id}`,
          "aria-pressed": String(on), title: on ? "In this channel: click to remove" : "Click to add" },
          a.id, groupLabel(a) ? el("span", { class: "chip-group" }, ` ${groupLabel(a)}`) : null);
        chip.addEventListener("click", () => {
          c.members = on ? c.members.filter((m) => m !== a.id) : agents.map((x) => x.id).filter((m) => m === a.id || c.members.includes(m));
          renderComm();
        });
        return chip;
      });
      return el("div", { class: "channel" },
        el("span", { class: "hash" }, "#"), name,
        el("div", { class: "chips" }, chips),
        el("button", { type: "button", class: "danger", title: "Remove channel", "aria-label": `Remove channel ${ci + 1}`,
          onclick: () => { channels.splice(ci, 1); renderComm(); } }, "×"));
    });
    return el("div", { class: "channels" }, rows,
      el("button", { type: "button", id: "add-channel", onclick: () => {
        const taken = new Set(channels.map((c) => c.name));
        let n = channels.length + 1;
        while (taken.has(`channel-${n}`)) n++;
        channels.push({ name: `channel-${n}`, members: [] });
        renderComm();
      } }, "+ Add channel"));
  }

  const summaryBox = el("div", { class: "comm-summary", id: "comm-summary" });
  function refreshSummary() {
    commSummary(comm === "custom" ? channels : presetChannels(comm, groups), agentsOf(groups));
  }
  // Who can talk to whom, and anything the API would refuse.
  function commSummary(shown, agents) {
    const problems = comm === "custom" ? channelProblems(shown, agents) : [];
    const reached = new Set(shown.flatMap((c) => c.members));
    const isolated = agents.filter((a) => !reached.has(a.id)).map((a) => a.id);
    const lines = [];
    if (agents.length > 1) {
      if (!shown.length) lines.push(el("div", { class: "muted" }, "Every agent is isolated."));
      else if (isolated.length)
        lines.push(el("div", { class: "muted" }, `Isolated (no channel): ${isolated.join(", ")}`));
      else lines.push(el("div", { class: "muted" }, "Every agent is in at least one channel."));
    }
    for (const p of problems) lines.push(el("div", { class: "error" }, p));
    summaryBox.replaceChildren(...lines);
    return summaryBox;
  }

  // Hidden tests run after each run on each agent's work (its files and the shared ones).
  const evaluation = { suite: d.evaluation ? d.evaluation.suite : "", aggregate: d.evaluation ? d.evaluation.aggregate : "any",
                       split: !!(d.evaluation && d.evaluation.split) };
  function evaluationSection() {
    const about = el("p", { class: "muted", id: "suite-about" });
    const useTask = el("button", { type: "button", id: "use-suite-task", onclick: () => {
      const suite = suites.find((x) => x.name === evaluation.suite);
      if (!suite) return;
      for (const g of groups) g.goal = suite.task;
      renderGroups();
      toast("Every group's goal is now the suite's task");
    } }, "Use its task as every group's goal");
    const show = () => {
      const suite = suites.find((x) => x.name === evaluation.suite);
      about.textContent = suite ? `${suite.description} The tests are hidden from the agents.` : "No evaluation: nothing is tested after the run.";
      useTask.hidden = !suite;
      aggregate.disabled = !suite;
      const canSplit = !!(suite && suite.facts);
      splitLabel.hidden = !canSplit;
      if (!canSplit) { evaluation.split = false; splitBox.checked = false; }
    };
    // A suite given as separate facts can hand each agent only some of them.
    const splitBox = el("input", { type: "checkbox", id: "f-split", checked: evaluation.split });
    splitBox.addEventListener("change", () => { evaluation.split = splitBox.checked; });
    const splitLabel = el("label", { class: "check" }, splitBox,
      " Split the task's facts between the agents",
      el("span", { class: "hint" }, " (each agent gets only its share, in place of the goal; nobody can finish alone)"));
    const pick = el("select", { id: "f-suite", "aria-label": "Evaluation suite" },
      el("option", { value: "" }, "None"), suites.map((x) => el("option", { value: x.name, selected: x.name === evaluation.suite }, x.name)));
    pick.addEventListener("change", () => { evaluation.suite = pick.value; show(); });
    const aggregate = el("select", { id: "f-aggregate", "aria-label": "Run result" },
      [["any", "the run succeeds if any agent passes"], ["all", "…if every agent passes"], ["mean", "score: the agents' mean"]]
        .map(([v, l]) => el("option", { value: v, selected: v === evaluation.aggregate }, l)));
    aggregate.addEventListener("change", () => { evaluation.aggregate = aggregate.value; });
    show();
    return el("div", {}, el("div", { class: "row" }, el("div", {}, pick), el("div", {}, aggregate)), about, splitLabel, useTask);
  }

  const status = el("span", { class: "muted" });
  const form = el("form", { class: "new-run" },
    source ? el("p", { class: "clone-note" }, "A copy of ", el("a", { href: "#/" }, source.name),
      ". Change what you want to vary; each run's page can compare it with the original (Compare).") : null,
    field("Experiment name", null, input("name", { value: d.name, required: true, maxlength: 200 })),
    el("div", { class: "row" },
      field("Budget (USD)", "(whole run, all agents)", input("budget", { type: "number", min: 0.01, step: 0.01, value: d.budget })),
      field("Duration", null, el("div", { class: "with-unit" },
        input("duration", { type: "number", min: 1, step: "any", value: d.duration }),
        el("select", { name: "duration_unit", id: "f-duration_unit", "aria-label": "Duration unit" },
          [["1", "seconds"], ["60", "minutes"], ["3600", "hours"]].map(([value, label]) =>
            el("option", { value, selected: value === d.duration_unit }, label)))))),
    el("div", { class: "row" },
      field("Repetitions", "(runs of the same experiment)", input("repetitions", { type: "number", min: 1, max: 100, value: d.repetitions || 1 })),
      field("Repeat", null, el("select", { name: "mode", id: "f-mode" },
        SERIES_MODES.map(([value, label]) => el("option", { value,
          selected: value === (d.mode === "generations" && d.inherit === "best" ? "generations:best" : d.mode) }, label)))),
      field("Seed", "(empty: random; repetition i uses seed + i)",
        input("seed", { type: "number", min: 0, step: 1, value: d.seed, placeholder: "random" }))),
    el("h2", {}, "Agents"),
    el("p", { class: "muted" }, "Each group is a set of identical agents with its own goal and settings. Agents are numbered across groups and are not told their group."),
    groupsBox,
    el("div", { class: "group-actions" }, addGroup, agentsLine),
    el("h2", {}, "Communication"),
    commBox,
    el("label", { class: "check" },
      el("input", { type: "checkbox", name: "dm", id: "f-dm", checked: d.dm !== false }),
      " Allow direct messages between agents that share a channel"),
    el("h2", {}, "Evaluation"),
    evaluationSection(),
    el("h2", {}, "World"),
    worldUi.element,
    el("div", { class: "actions" }, el("button", { type: "submit", class: "primary" }, "Start run"), status));

  // The form as a design (the same document as the YAML editor). Unchanged fields of a
  // cloned group stay as they were in its source (fields the form does not show too).
  function buildDesign() {
    const v = Object.fromEntries(new FormData(form).entries());
    const num = (key) => Number(v[key]);
    const agents = agentsOf(groups);
    const runBudget = num("budget");
    let numbered = 0;
    const designGroups = groups.map((g, gi) => {
      const ids = agents.filter((a) => a.group === gi).map((a) => a.id);
      const config = {
        goal: g.goal, model: g.model, max_steps: g.max_steps,
        max_tokens: g.max_tokens, rate_per_min: g.rate_per_min, max_history_chars: g.max_history_chars,
        show_time_left: g.show_time_left, allow_finish: g.allow_finish,
      };
      if (g.agent_budget !== "") config.budget_usd = Math.min(Number(g.agent_budget), runBudget);
      if (g.system_prompt.trim()) config.system_prompt = g.system_prompt;
      if (g.temperature !== "") config.temperature = Number(g.temperature);
      let out = config;
      if (g.base) {
        out = { ...g.base };
        const field = { agent_budget: "budget_usd" };
        for (const f of GROUP_FIELDS) {
          const key = field[f] || f;
          const changed = !g.prefilled || g[f] !== g.prefilled[f];
          // An empty budget per agent follows the run's budget if that changed.
          const followsRun = f === "agent_budget" && g.agent_budget === "" && d.budget !== runBudget;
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
    const world = worldUi.collect();
    return {
      name: v.name, duration: Math.max(1, Math.round(num("duration") * num("duration_unit"))), budget_usd: runBudget,
      ...seriesBody(num("repetitions"), v.mode),
      ...(v.seed !== "" ? { seed: num("seed") } : {}),
      dm_policy: v.dm === "on" ? "shared_channel" : "none",
      channels: [...currentChannels().map((c) => ({ name: c.name, members: c.members })),
                 ...(worldUi.board() ? [{ name: "board", members: ["*"] }] : [])],
      groups: designGroups,
      ...(Object.keys(world).length ? { world } : {}),
      ...(evaluation.suite ? { evaluation: { suite: evaluation.suite, aggregate: evaluation.aggregate,
                                           ...(evaluation.split ? { split: true } : {}) } } : {}),
      ...(d.cloned_from ? { cloned_from: d.cloned_from } : {}),
    };
  }

  async function startDesign(body, report) {
    const r = await api("/api/designs/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    report(`Created ${r.experiment.name}`);
    location.hash = r.runs.length === 1 ? `#/runs/${r.runs[0].id}` : "#/";
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const v = Object.fromEntries(new FormData(form).entries());
    const num = (key) => Number(v[key]);
    const agents = agentsOf(groups);
    const chosen = currentChannels();
    const durationS = Math.max(1, Math.round(num("duration") * num("duration_unit")));
    const problems = [
      ...(agents.length > maxAgents ? [`${agents.length} agents; at most ${maxAgents} can run at once`] : []),
      ...groups.filter((g) => !g.goal.trim() && !worldUi.hasBrief() && !evaluation.suite)
        .map((g) => `${g.name}: the goal is empty (or describe the world)`),
      ...worldUi.problems(durationS),
      ...(v.seed !== "" && !(Number.isInteger(num("seed")) && num("seed") >= 0) ? ["the seed must be a whole number, 0 or more"] : []),
      ...(!(Number.isInteger(num("repetitions")) && num("repetitions") >= 1 && num("repetitions") <= 100) ? ["repetitions must be from 1 to 100"] : []),
      ...groups.filter((g) => g.temperature !== "" && !(Number(g.temperature) >= 0 && Number(g.temperature) <= 2))
        .map((g) => `${g.name}: the temperature must be from 0 to 2`),
      ...groups.filter((g) => g.agent_budget !== "" && !(Number(g.agent_budget) > 0))
        .map((g) => `${g.name}: the budget per agent must be above 0`),
      ...(comm === "custom" ? channelProblems(chosen, agents) : []),
    ];
    if (problems.length) {
      status.className = "error";
      status.textContent = problems.join("; ");
      return;
    }
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    status.className = "muted";
    status.textContent = "Creating...";
    try {
      await startDesign({ design: buildDesign() }, (msg) => { status.textContent = msg; });
    } catch (err) {
      status.className = "error";
      status.textContent = `Could not start: ${err.message}`;
      button.disabled = false;
    }
  });

  // --- the same experiment as YAML ------------------------------------------------------
  const yamlText = el("textarea", { id: "design-yaml", class: "yaml", spellcheck: "false", placeholder: "name: my experiment\nduration: 10m\nbudget_usd: 0.3\ngroups:\n  - count: 1\n    goal: ..." });
  yamlText.value = startYaml;
  const yamlErrors = el("div", { id: "design-errors" });
  const showErrors = (errors, ok) => yamlErrors.replaceChildren(ok ? el("div", { class: "eval-ok" }, ok)
    : el("ul", { class: "error" }, errors.map((e) => el("li", {}, e))));
  const check = async () => {
    const r = await api("/api/designs/check", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ yaml: yamlText.value }) });
    if (r.ok) {
      const n = r.design.groups.reduce((k, g) => k + g.count, 0);
      showErrors([], `Valid: ${n} agent${n === 1 ? "" : "s"}, ${duration(r.design.duration_s)}, $${r.design.budget_usd}, ${r.design.repetitions} run${r.design.repetitions === 1 ? "" : "s"}.`);
    } else showErrors(r.errors);
    return r;
  };
  const examples = el("select", { id: "design-example", "aria-label": "Load an example" }, el("option", { value: "" }, "Load an example…"));
  api("/api/designs/examples").then((list) => {
    for (const x of list) examples.append(el("option", { value: x.yaml }, x.name));
  }).catch(() => {});
  examples.addEventListener("change", () => { if (examples.value) { yamlText.value = examples.value; check(); } examples.value = ""; });
  const download = () => {
    const url = URL.createObjectURL(new Blob([yamlText.value], { type: "application/yaml" }));
    const a = el("a", { href: url, download: "experiment.yaml" });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const yamlPanel = el("div", { class: "yaml-panel new-run" },
    el("p", { class: "muted" }, "The experiment as YAML: every setting in one document you can save, share and edit. ",
      el("a", { href: "#/", onclick: (e) => { e.preventDefault(); examples.focus(); } }, "Start from an example"), " or from the form (Show as YAML)."),
    el("div", { class: "filters" }, examples,
      el("button", { type: "button", id: "design-check", onclick: check }, "Check"),
      el("button", { type: "button", id: "design-to-form", onclick: async () => {
        const r = await check();
        if (r.ok) newRunView({ design: r.design });
      } }, "Open in form"),
      el("button", { type: "button", onclick: download }, "Download"),
      el("button", { type: "button", class: "primary", id: "design-start", onclick: async () => {
        const r = await check();
        if (!r.ok) return;
        try { await startDesign({ yaml: yamlText.value }, (msg) => showErrors([], msg)); }
        catch (err) { showErrors([err.message]); }
      } }, "Start")),
    yamlText, yamlErrors);

  const toForm = el("button", { type: "button", id: "mode-form" }, "Form");
  const toYaml = el("button", { type: "button", id: "mode-yaml" }, "YAML");
  const setMode = (mode) => {
    form.hidden = mode !== "form";
    yamlPanel.hidden = mode !== "yaml";
    toForm.className = mode === "form" ? "active" : "";
    toYaml.className = mode === "yaml" ? "active" : "";
  };
  toForm.addEventListener("click", () => setMode("form"));
  toYaml.addEventListener("click", () => setMode("yaml"));
  const asYaml = el("button", { type: "button", id: "form-to-yaml", onclick: async () => {
    try {
      const r = await api("/api/designs/render", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ design: buildDesign() }) });
      yamlText.value = r.yaml;
      setMode("yaml");
      check();
    } catch (err) { toast(`Cannot show as YAML: ${err.message}`); }
  } }, "Show as YAML");
  form.querySelector(".actions").append(asYaml);

  renderGroups();
  setMode(startYaml ? "yaml" : "form");
  app.replaceChildren(el("p", {}, el("a", { href: "#/" }, "← All runs")), el("h1", {}, "New run"),
    el("div", { class: "tabs mode" }, toForm, toYaml), form, yamlPanel);
  if (startYaml) check();
}

// A group's own name: specs of multi-group runs are named "<experiment> / <group>".
function groupName(run, agent) {
  const name = agent.spec_name || "";
  const prefix = `${run.experiment_name} / `;
  return name.startsWith(prefix) ? name.slice(prefix.length) : "";
}

// --- one run --------------------------------------------------------------------------

// Run page tabs that need the run's events (loaded on first use).
const EVENT_TABS = new Set(["timeline", "conversation", "messages", "events"]);

async function runView(runId) {
  const state = { run: null, experiment: null, events: [], tab: "summary", agent: null,
                  summary: null, summaryAt: 0, panel: null, compare: null, runs: [],
                  focus: null, files: null, search: { q: "", result: null }, notes: [],
                  filters: { agent: "", source: "", type: "" }, open: new Set(), eventsStatus: "idle" };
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
      if (!state.experiment) {
        state.experiment = await api(`/api/experiments/${state.run.experiment_id}`);
        // An analysis run opens on its report: what you came for.
        if (state.run.analysis_of || state.run.analysis_of_experiment) state.tab = "report";
      }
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
    const calls = state.eventsStatus === "ready" ? state.events.filter((e) => e.type === "llm.response").length
      : state.summary ? state.summary.totals.calls : "…";
    const buttons = {
      queued: ["stop"], starting: ["stop", "kill"], running: ["pause", "stop", "kill"],
      paused: ["resume", "stop", "kill"],
    }[run.state] || [];
    swap(header,
      el("h1", {}, run.experiment_name || (state.experiment && state.experiment.name) || run.id, " ", badge(run.state)),
      el("div", { class: "muted" },
        run.id, " · ", el("a", { href: `#/experiments/${run.experiment_id}`, id: "experiment-link" }, "experiment"),
        run.end_reason ? ` · ended: ${run.end_reason}` : "",
        run.series ? (run.series.mode === "generations"
          ? [` · generation ${run.series.index + 1} of ${run.series.of}`,
             run.series.parent ? [" (from ", el("a", { href: `#/runs/${run.series.parent}` }, run.series.parent), ")"] : ""]
          : ` · repetition ${run.series.index + 1} of ${run.series.of}`) : "",
        run.seed !== null && run.seed !== undefined ? ` · seed ${run.seed}` : "",
        state.experiment && state.experiment.config.cloned_from
          ? [" · cloned from ", el("a", { href: "#/", title: state.experiment.config.cloned_from }, state.experiment.config.cloned_from)] : ""),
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
        el("button", { type: "button", "data-action": "repeat", onclick: () => togglePanel("repeat") }, "Repeat…"),
        el("a", { class: "button", id: "clone", href: `#/new/${run.experiment_id}` }, "Clone & edit"),
        el("a", { class: "button", id: "edit-yaml", href: `#/new/yaml/${run.experiment_id}`, title: "This experiment as YAML" }, "YAML"),
        el("button", { type: "button", "data-action": "compare", onclick: () => togglePanel("compare") }, "Compare…"),
        el("a", { class: "button", href: `/api/runs/${runId}/export`, download: true, title: "Export this run", "aria-label": "Export" }, downloadIcon()),
        ended(run) ? el("button", { type: "button", class: "danger", id: "delete-run",
          onclick: () => deleteItem("run", runId, runId, () => (location.hash = `#/experiments/${run.experiment_id}`)) }, "Delete") : null),
      state.panel ? (state.panelEl ||= panelView()) : "",  // DOM replaceChildren would print null
      el("h2", {}, "Agents"),
      el("table", {},
        el("thead", {}, el("tr", {}, ["Agent", "Group", "State", "Restarts", "Exit", "Spent"].map((h) => el("th", { class: ["Group", "Restarts", "Exit"].includes(h) ? "opt" : "" }, h)))),
        el("tbody", {}, run.agents.map((a) => el("tr", {},
          el("td", { class: "nowrap" }, a.agent_id), el("td", { class: "muted opt" }, groupName(run, a)), el("td", {}, badge(a.state)),
          el("td", { class: "opt" }, a.restarts), el("td", { class: "opt" }, a.exit_code ?? "–"), el("td", {}, spentBar(a.budget)))))));
  }

  async function togglePanel(name) {
    state.panel = state.panel === name ? null : name;
    state.panelEl = null;  // panels are built once, so the 5 s refresh keeps their input
    if (state.panel === "compare") {
      try { state.runs = (await api("/api/runs")).filter((r) => r.id !== runId).reverse(); }
      catch (err) { toast(`Cannot load runs: ${err.message}`); }
    }
    renderHeader();
  }

  // Repeat: N more runs of this experiment. Compare: what differs from another run.
  function panelView() {
    if (state.panel === "repeat") {
      const count = el("input", { type: "number", id: "repeat-count", min: 1, max: 100, value: 3, "aria-label": "Repetitions" });
      const mode = el("select", { id: "repeat-mode", "aria-label": "How to run them" },
        SERIES_MODES.map(([value, label]) => el("option", { value }, label)));
      return el("div", { class: "panel" }, "Run this experiment ", count, " more times, ", mode, " ",
        el("button", { type: "button", class: "primary", id: "repeat-go", onclick: async () => {
          try {
            await api(`/api/experiments/${state.run.experiment_id}/series`, { method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(seriesBody(Number(count.value), mode.value)) });
            location.hash = "#/";
          } catch (err) { toast(`Repeat failed: ${err.message}`); }
        } }, "Start"),
        el("div", { class: "muted" }, "Repetition i runs with the experiment's seed + i. Generations run one after another; each agent starts with the files left by the generation before (its own predecessor's, or the best scorer's when the experiment has an evaluation), plus the shared files."));
    }
    if (state.panel === "compare") {
      const pick = el("select", { id: "compare-with", "aria-label": "Run to compare with" },
        el("option", { value: "" }, "choose a run…"),
        state.runs.map((r) => el("option", { value: r.id, selected: state.compare && state.compare.b === r.id },
          `${r.experiment_name || r.experiment_id} · ${r.id}${r.series ? ` · ${r.series.index + 1}/${r.series.of}` : ""}`)));
      pick.addEventListener("change", async () => {
        if (!pick.value) return;
        try { state.compare = await api(`/api/compare?a=${runId}&b=${pick.value}`); }
        catch (err) { toast(`Compare failed: ${err.message}`); }
        state.panelEl = null;
        renderHeader();
      });
      const result = state.compare;
      const show = (v) => (v === "(none)" ? "—" : typeof v === "string" ? v : JSON.stringify(v));
      return el("div", { class: "panel" }, "Compare this run's conditions with ", pick,
        result ? (result.differences.length
          ? el("table", { class: "diff", id: "compare-result" },
              el("thead", {}, el("tr", {}, el("th", {}, "Condition"), el("th", {}, "This run"), el("th", {}, result.b))),
              el("tbody", {}, result.differences.map((d) => el("tr", {},
                el("td", { class: "path" }, d.path), el("td", {}, el("pre", {}, show(d.a))), el("td", {}, el("pre", {}, show(d.b)))))))
          : el("p", { id: "compare-result" }, "Same conditions: no difference in agents, time, budget, channels, seed or lab version."))
          : null);
    }
    return null;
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
    const isAnalysis = !!(state.run && (state.run.analysis_of || state.run.analysis_of_experiment));
    const tabs = el("div", { class: "tabs" },
      [...(isAnalysis ? [["report", "Report"]] : []),
       ["summary", "Summary"],
       ["timeline", "Timeline"],
       ["conversation", "Conversation"],
       ["messages", state.eventsStatus === "ready" ? `Messages (${state.events.filter((e) => e.type.startsWith("message.") && e.type !== "message.read").length})` : "Messages"],
       ["files", "Files"],
       ["events", state.eventsStatus === "ready" ? `Events (${state.events.length})` : "Events"],
       ["search", "Search"],
       ["notes", `Notes (${(state.notes || []).length})`],
       ...(isAnalysis ? [] : [["analysis", state.analyses && state.analyses.length ? `Analysis (${state.analyses.length})` : "Analysis"]])].map(([key, label]) =>
        el("button", { type: "button", class: state.tab === key ? "active" : "",
                       onclick: () => { state.tab = key; renderBody(); } }, label)));
    const view = { summary: summaryView, timeline: timelineView, conversation, messages: messagesView,
                   files: filesView, events: eventsTable, search: searchView, notes: notesView,
                   analysis: analysisView, report: reportView }[state.tab] || conversation;
    if (EVENT_TABS.has(state.tab) && state.eventsStatus !== "ready") {
      ensureEvents();
      body.replaceChildren(tabs, el("div", { class: "empty", id: "events-loading" },
        state.eventsStatus === "error" ? "Cannot load the events." : `Loading events… ${state.events.length ? `(${state.events.length} so far)` : ""}`));
      return;
    }
    if (state.shownTab === state.tab) swap(body, tabs, view());  // a refresh: keep the place
    else body.replaceChildren(tabs, view());  // another tab: from its top
    state.shownTab = state.tab;
    if (state.tab === "events" && state.focus) {
      const row = body.querySelector(`tr[data-event-id="${state.focus}"]`);
      if (row) row.scrollIntoView({ block: "center" });
      state.focus = null;
    }
  }

  // --- observation (stage 9): timeline, graph, files, search, notes -------------------

  // Jump to one event in the Events tab, opened and scrolled into view.
  function showEvent(id) {
    state.filters = { agent: "", source: "", type: "" };
    state.open.add(id);
    state.focus = id;
    state.tab = "events";
    renderBody();
  }

  const TIMELINE_MARKS = [
    ["llm.response", "model call", "tl-call"], ["message.sent", "message", "tl-msg"],
    ["file.written", "file written", "tl-file"], ["rejected", "refused", "tl-bad"],
    ["agent.crashed", "crash", "tl-bad"], ["agent.exited", "exited", "tl-end"],
    ["world.event", "world event", "tl-world"], ["budget.adjusted", "budget changed", "tl-world"],
  ];
  const markOf = (type) => TIMELINE_MARKS.find(([t]) => type === t || (t === "rejected" && type.endsWith(".rejected")));

  // Timeline: one lane per agent (and the lab), time across; click a mark for the event.
  function timelineView() {
    const evs = state.events.filter((e) => markOf(e.type));
    if (!evs.length) return el("div", { class: "empty" }, "Nothing to show yet.");
    const t0 = Date.parse(state.run.started_at || evs[0].ts);
    const t1 = Math.max(Date.parse(evs[evs.length - 1].ts), t0 + 1000);
    const lanes = ["lab", ...state.run.agents.map((a) => a.agent_id)];
    const W = 1000, left = 80, laneH = 26, top = 10, H = top + lanes.length * laneH + 24;
    const x = (ts) => left + ((Date.parse(ts) - t0) / (t1 - t0)) * (W - left - 10);
    const y = (agent) => top + lanes.indexOf(lanes.includes(agent) ? agent : "lab") * laneH + laneH / 2;
    const notes = state.notes || [];
    const byId = new Map(state.events.map((e) => [e.id, e]));
    const marks = [];
    const calls = [];  // drawn first, under the marks that matter more
    for (const e of evs) {
      const [, label, cls] = markOf(e.type);
      const tip = `${clock(e.ts)} ${e.agent_id || "lab"}: ${label} — ${summary(e)}`.slice(0, 300);
      const onclick = () => showEvent(e.id);
      if (e.type === "world.event") {
        marks.push(svg("line", { x1: x(e.ts), x2: x(e.ts), y1: top, y2: H - 22, class: cls, onclick }, svg("title", {}, tip)));
      } else if (cls === "tl-call") {
        calls.push(svg("rect", { x: x(e.ts) - 1, y: y(e.agent_id) - 6, width: 2, height: 12, class: cls, onclick }, svg("title", {}, tip)));
      } else {
        marks.push(svg("circle", { cx: x(e.ts), cy: y(e.agent_id), r: cls === "tl-msg" ? 4 : 5, class: cls, onclick }, svg("title", {}, tip)));
      }
    }
    for (const n of notes) {
      const e = byId.get(n.from_event_id);
      if (!e) continue;
      marks.push(svg("path", { d: `M${x(e.ts)},${top - 2} l-5,-8 h10 z`, class: "tl-note", onclick: () => showEvent(e.id) },
        svg("title", {}, `Note: ${n.text}`.slice(0, 300))));
    }
    const minutes = (t1 - t0) / 60000;
    const step = minutes > 600 ? 120 : minutes > 120 ? 30 : minutes > 30 ? 10 : minutes > 6 ? 2 : 0.5;
    const ticks = [];
    for (let m = 0; m <= minutes; m += step) {
      const tx = left + (m / minutes) * (W - left - 10);
      ticks.push(svg("line", { x1: tx, x2: tx, y1: top, y2: H - 22, class: "tl-grid" }),
        svg("text", { x: tx, y: H - 8, class: "tl-tick" }, `${m < 1 ? m * 60 + "s" : m + "m"}`));
    }
    return el("div", {},
      el("div", { class: "legend" }, TIMELINE_MARKS.filter(([t], i, all) => all.findIndex((m) => m[2] === all[i][2]) === i)
        .map(([, label, cls]) => el("span", {}, svgIcon(cls), ` ${label}`)), el("span", {}, svgIcon("tl-note"), " note")),
      el("div", { class: "scroll timeline" },
        svg("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", "aria-label": "Timeline of the run" },
          ...ticks,
          ...lanes.map((lane) => svg("text", { x: 4, y: y(lane) + 4, class: "tl-lane" }, lane)),
          ...lanes.map((lane) => svg("line", { x1: left, x2: W - 10, y1: y(lane), y2: y(lane), class: "tl-axis" })),
          ...calls, ...marks)),
      el("p", { class: "muted" }, "Hover a mark for what happened; click it to open the event."));
  }

  // Who talked to whom: agents on a circle, channels inside; line width = messages.
  function graphView(s) {
    const agents = state.run.agents.map((a) => a.agent_id);
    const edges = [];
    for (const [from, targets] of Object.entries(s.messages)) for (const [to, n] of Object.entries(targets)) edges.push({ from, to, n });
    if (!edges.length) return null;
    const hubs = [...new Set(edges.map((e) => e.to).filter((t) => t.startsWith("#") || t === "everyone"))];
    const nodes = [...agents, ...(s.messages.system ? ["system"] : [])];
    const W = 420, H = 320, cx = W / 2, cy = H / 2;
    const pos = {};
    nodes.forEach((n, i) => {
      const a = (2 * Math.PI * i) / nodes.length - Math.PI / 2;
      pos[n] = [cx + 130 * Math.cos(a), cy + 120 * Math.sin(a)];
    });
    hubs.forEach((h, i) => {
      const a = (2 * Math.PI * i) / Math.max(hubs.length, 1);
      pos[h] = hubs.length === 1 ? [cx, cy] : [cx + 45 * Math.cos(a), cy + 40 * Math.sin(a)];
    });
    const max = Math.max(...edges.map((e) => e.n));
    return el("div", { class: "graph" },
      svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Who messaged whom" },
        ...edges.filter((e) => pos[e.from] && pos[e.to]).map((e) => {
          const [x1, y1] = pos[e.from], [x2, y2] = pos[e.to];
          return svg("g", {},
            svg("line", { x1, y1, x2, y2, class: "gr-edge", "stroke-width": 1 + (6 * e.n) / max },
              svg("title", {}, `${e.from} → ${e.to}: ${e.n} messages`)),
            svg("text", { x: (x1 * 2 + x2) / 3, y: (y1 * 2 + y2) / 3, class: "gr-count" }, String(e.n)));
        }),
        ...hubs.map((h) => svg("g", {}, svg("rect", { x: pos[h][0] - 30, y: pos[h][1] - 11, width: 60, height: 22, rx: 4, class: "gr-hub" }),
          svg("text", { x: pos[h][0], y: pos[h][1] + 4, class: "gr-label" }, h))),
        ...nodes.map((n) => svg("g", {}, svg("circle", { cx: pos[n][0], cy: pos[n][1], r: 24, class: n === "system" ? "gr-sys" : "gr-node" }),
          svg("text", { x: pos[n][0], y: pos[n][1] + 4, class: "gr-label" }, n)))),
      el("p", { class: "muted" }, "Line width: messages sent. Squares: channels (or everyone, for the lab's messages)."));
  }

  // Shared files: every file with its versions; pick a version to read it.
  function filesView() {
    if (!state.files) {
      api(`/api/runs/${runId}/files`).then((f) => { state.files = f; if (state.tab === "files") renderBody(); })
        .catch((err) => toast(`Files failed: ${err.message}`));
      return el("div", { class: "empty" }, "Loading files…");
    }
    if (!state.files.length) return el("div", { class: "empty" }, "No shared files in this run.");
    const byFile = new Map();
    for (const v of state.files) {
      const key = `${v.space}/${v.path}`;
      if (!byFile.has(key)) byFile.set(key, []);
      byFile.get(key).push(v);
    }
    const viewer = el("div", { class: "file-view", id: "file-view" });
    const open = async (v) => {
      viewer.replaceChildren(el("div", { class: "muted" }, "Loading…"));
      try {
        const f = await api(`/api/runs/${runId}/files/content?space=${encodeURIComponent(v.space)}&path=${encodeURIComponent(v.path)}&version=${v.version}`);
        viewer.replaceChildren(el("div", { class: "head" }, `${v.space}/${v.path} · version ${v.version} by ${f.author}`),
          f.deleted ? el("div", { class: "muted" }, "(deleted in this version)") : el("pre", {}, f.content));  // agent text: text only
      } catch (err) { viewer.replaceChildren(el("div", { class: "error" }, err.message)); }
    };
    return el("div", {},
      el("table", { class: "files" },
        el("thead", {}, el("tr", {}, ["File", "Versions (author)"].map((h) => el("th", {}, h)))),
        el("tbody", {}, [...byFile.entries()].map(([key, versions]) => el("tr", {},
          el("td", { class: "nowrap" }, key, versions[versions.length - 1].deleted ? el("span", { class: "muted" }, " (deleted)") : ""),
          el("td", {}, versions.map((v) => el("button", { type: "button", class: "chip", onclick: () => open(v) },
            `v${v.version} ${v.author}${v.deleted ? " ✕" : ""}`))))))),
      viewer);
  }

  // Search: what agents said, thought, ran or wrote, across the whole run.
  function searchView() {
    const box = el("input", { type: "search", id: "search-q", placeholder: "Search this run (at least 2 characters)…", value: state.search.q });
    const results = el("div", { id: "search-results" });
    const run = async () => {
      state.search.q = box.value;
      if (box.value.trim().length < 2) return;
      results.replaceChildren(el("div", { class: "muted" }, "Searching…"));
      try {
        state.search.result = await api(`/api/runs/${runId}/search?q=${encodeURIComponent(box.value.trim())}`);
        draw();
      } catch (err) { results.replaceChildren(el("div", { class: "error" }, err.message)); }
    };
    const draw = () => {
      const r = state.search.result;
      if (!r) return;
      results.replaceChildren(
        el("div", { class: "muted" }, `${r.hits.length}${r.truncated ? "+" : ""} matches for “${r.query}”`),
        el("div", { class: "notable" }, r.hits.map((h) => el("div", { class: "note clickable", onclick: () => showEvent(h.id) },
          el("span", { class: "meta" }, [clock(h.ts), h.agent_id, h.type].filter(Boolean).join(" · ")),
          el("span", { class: "text" }, h.snippet)))));
    };
    box.addEventListener("keydown", (e) => { if (e.key === "Enter") run(); });
    draw();
    return el("div", {}, el("div", { class: "filters" }, box, el("button", { type: "button", id: "search-go", onclick: run }, "Search")), results);
  }

  async function loadNotes() {
    try { state.notes = await api(`/api/runs/${runId}/annotations`); } catch { state.notes = state.notes || []; }
  }

  async function saveNote(text, eventId) {
    try {
      await api(`/api/runs/${runId}/annotations`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, ...(eventId ? { from_event_id: eventId } : {}) }) });
      await loadNotes();
      toast("Note saved");
      renderBody();
    } catch (err) { toast(`Note failed: ${err.message}`); }
  }

  // Notes: the researcher's interpretation, kept apart from the record.
  function notesView() {
    const text = el("textarea", { id: "note-text", placeholder: "A note on the run as a whole (notes on one event: open it in Events)" });
    const byId = new Map(state.events.map((e) => [e.id, e]));
    return el("div", { class: "notes" },
      el("p", { class: "muted" }, "Notes are your interpretation. They are kept apart from the events (the record) and can be edited or deleted; they are in the export."),
      (state.notes || []).length
        ? el("div", { class: "notable" }, state.notes.map((n) => {
          const e = byId.get(n.from_event_id);
          return el("div", { class: "note" },
            el("span", { class: "meta" }, e ? el("a", { href: "#", onclick: (ev) => { ev.preventDefault(); showEvent(e.id); } },
              `${clock(e.ts)} ${e.agent_id || "lab"} ${e.type}`)
              : n.from_event_id ? el("a", { href: "#", onclick: (ev) => { ev.preventDefault(); showEvent(n.from_event_id); } }, `event ${n.from_event_id}`)
              : "the run"),
            el("span", { class: "text" }, n.text),
            el("button", { type: "button", class: "danger", "aria-label": "Delete note", onclick: async () => {
              if (!confirm("Delete this note?")) return;
              await api(`/api/annotations/${n.id}`, { method: "DELETE" });
              await loadNotes();
              renderBody();
            } }, "×"));
        }))
        : el("div", { class: "muted" }, "No notes yet."),
      text,
      el("button", { type: "button", id: "note-save", class: "primary", onclick: () => text.value.trim() && saveNote(text.value.trim()) }, "Add note"));
  }

  // The report of an analysis run, as the agent writes it (read from its container while it
  // works, from its collected workspace afterwards); refreshed every few seconds until it ends.
  async function loadReport() {
    try {
      const got = await api(`/api/runs/${runId}/report`);
      const changed = !state.reportData || state.reportData.report !== got.report
        || state.reportData.live !== got.live || state.reportData.state !== got.state;
      state.reportData = got;
      if (changed && state.tab === "report") renderBody();
    } catch (err) { state.reportError = err.message; }
    state.reportAt = Date.now();
  }

  function reportView() {
    const over = state.run && (state.run.state === "finished" || state.run.state === "failed");
    if (!state.reportAt || (!over && Date.now() - state.reportAt > 4000) || (over && state.reportData && state.reportData.live)) {
      state.reportAt = Date.now();
      loadReport();
    }
    const got = state.reportData;
    const study = got && got.of ? el("a", { href: `#/runs/${got.of}` }, got.of)
      : got && got.of_experiment ? el("a", { href: `#/experiments/${got.of_experiment}` }, "the whole experiment") : null;
    const cited = got && got.citations ? (got.citations.unknown.length
      ? el("span", { class: "eval-bad" }, `${got.citations.unknown.length} of ${got.citations.cited.length} cited events do not exist in what it studied`)
      : got.citations.cited.length ? el("span", { class: "eval-ok" }, `all ${got.citations.cited.length} cited events exist`) : null) : null;
    return el("div", { class: "report-tab", id: "report-tab" },
      el("div", { class: "muted" }, "Analysis of ", study || "…",
        got && got.question ? ` · question: ${got.question}` : "",
        got && got.live ? " · the agent is still working: this updates every few seconds"
          : got ? " · final report" : ""),
      cited ? el("div", {}, cited) : null,
      got && got.report
        ? el("div", {}, renderReport(got.report, got.citations, (id, studied) =>
            el("a", { href: studied ? `#/runs/${studied}` : "#", class: "cite",
              title: studied ? `Event ${id} of ${studied}: open the run, then Events` : "" }, `[event ${id}]`)),
          el("p", { class: "muted small" }, el("a", { href: `/api/runs/${runId}/report.md`, target: "_blank" }, "Open as plain Markdown"),
            " (select all and copy to keep it)."))
        : el("div", { class: "empty" }, got ? (got.live ? "Nothing written yet: the agent writes report.md while it works."
            : "The agent did not write report.md.") : state.reportError ? `Cannot load the report: ${state.reportError}` : "Loading…"));
  }

  // Analysis: an agent that studies this run (after it ended) in a run of its own and
  // writes a report citing events; the lab checks that every cited event exists here.
  async function loadAnalyses() {
    try { state.analyses = await api(`/api/runs/${runId}/analyses`); } catch { state.analyses = []; }
    state.analysesAt = Date.now();
    if (state.tab === "analysis") renderBody();
  }

  // The report as text, with each [event N] a link to the event (never as HTML).
  function reportText(text, citations) {
    return renderReport(text, citations, (id) =>
      el("a", { href: "#", class: "cite", onclick: (ev) => { ev.preventDefault(); showEvent(id); } }, `[event ${id}]`));
  }

  function analysisView() {
    if (!state.analysesAt || Date.now() - state.analysesAt > 10000) {
      state.analysesAt = Date.now();
      loadAnalyses();
    }
    const run = state.run;
    if (run && run.analysis_of) {
      return el("div", {}, el("p", {}, "This run is an analysis of ",
        el("a", { href: `#/runs/${run.analysis_of}` }, run.analysis_of), ". Its report is shown there."));
    }
    if (run && run.analysis_of_experiment) {
      return el("div", {}, el("p", {}, "This run is an analysis of a whole experiment. ",
        el("a", { href: `#/experiments/${run.analysis_of_experiment}` }, "Its report is shown there"), "."));
    }
    const ended = run && (run.state === "finished" || run.state === "failed");
    const question = el("textarea", { id: "analysis-question", placeholder: "Optional: a question to answer first, e.g. why did agent-2 stop sending messages?" });
    const model = el("select", { id: "analysis-model" });
    api("/api/models").then((models) => model.replaceChildren(...models.map((m) =>
      el("option", { value: m.name, ...(m.name === "deepseek-flash" ? { selected: true } : {}) },
        `${m.name} ($${m.price_in_per_m}/$${m.price_out_per_m} per M)`)))).catch(() => {});
    const budget = el("input", { id: "analysis-budget", type: "number", min: "0.01", max: "5", step: "0.01", value: "0.10" });
    const minutes = el("input", { id: "analysis-minutes", type: "number", min: "1", max: "120", step: "1", value: "15" });
    const start = el("button", { type: "button", class: "primary", id: "analysis-start", disabled: !ended, onclick: async () => {
      start.disabled = true;
      try {
        await api(`/api/runs/${runId}/analyses`, { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ question: question.value.trim() || null, model: model.value || null,
            budget_usd: Number(budget.value), duration_s: Math.round(Number(minutes.value) * 60) }) });
        toast("Analysis queued");
        await loadAnalyses();
      } catch (err) { toast(`Not started: ${err.message}`); start.disabled = false; }
    } }, "Start analysis");
    const items = (state.analyses || []).map((a) => {
      const spent = a.budget ? ` · ${usd(a.budget.spent_usd)} of ${usd(a.budget.budget_usd)}` : "";
      const cited = a.citations ? (a.citations.unknown.length
        ? el("span", { class: "eval-bad" }, `${a.citations.unknown.length} of ${a.citations.cited.length} cited events do not exist in this run`)
        : el("span", { class: "eval-ok" }, `all ${a.citations.cited.length} cited events exist`)) : null;
      return el("div", { class: "card analysis" },
        el("div", { class: "head" }, el("a", { href: `#/runs/${a.run_id}` }, a.run_id),
          el("span", { class: "muted" }, ` ${a.state}${a.end_reason ? ` (${a.end_reason})` : ""} · ${a.model}${spent}`)),
        a.question ? el("div", { class: "muted" }, `Question: ${a.question}`) : null,
        cited,
        a.report !== null ? reportText(a.report, a.citations)
          : el("div", { class: "muted" }, ended && (a.state === "finished" || a.state === "failed")
            ? "No report: the agent did not write report.md." : "Working… the report appears when its run ends."));
    });
    return el("div", { class: "analyses" },
      el("p", { class: "muted" }, "An analysis agent gets a copy of this run's export (events, files, snapshot) in a sandbox of its own, after the run has ended, so the run's agents never see it. It must check its claims with code and cite events as [event N]; the lab checks that each cited event exists, not that the claim is right. Its own cost is a run of its own, not this run's."),
      el("div", { class: "analysis-form" },
        el("label", {}, "Question ", question),
        el("label", {}, "Model ", model), el("label", {}, "Budget (USD) ", budget), el("label", {}, "Minutes ", minutes),
        start, ended ? null : el("span", { class: "muted" }, " (once the run has ended)")),
      items.length ? items : el("div", { class: "muted" }, "No analyses yet."));
  }

  // Summary: counts computed by the API from the events alone (no model involved).
  function summaryView() {
    const over = state.run && (state.run.state === "finished" || state.run.state === "failed");
    if ((!over && Date.now() - state.summaryAt > 10000) || (!state.summary && !state.summaryAt)) {
      state.summaryAt = Date.now();
      api(`/api/runs/${runId}/summary`).then((s) => {
        state.summary = s;
        if (state.run && state.eventsStatus !== "ready") renderHeader();
        if (state.tab === "summary") renderBody();
      }).catch((err) => toast(`Summary failed: ${err.message}`));
    }
    const s = state.summary;
    if (!s) return el("div", { class: "empty" }, "Loading summary…");
    const ids = Object.keys(s.agents);
    const row = (label, f) => el("tr", {}, el("th", {}, label), ids.map((id) => el("td", {}, f(s.agents[id]))));
    const counts = (obj) => Object.entries(obj).map(([k, n]) => `${k} ${n}`).join(", ") || "–";
    const t = s.totals;
    const ev = state.run.evaluation;
    const evalBox = ev ? el("div", { class: "evaluation" },
      el("h2", {}, "Evaluation"),
      el("p", {}, `Suite ${ev.suite} (hidden tests${ev.split ? "; its facts were split between the agents" : ""}). `, evalBadge(ev),
        ev.status === "done" ? ` · the run ${ev.aggregate === "mean" ? "scores the agents' mean" : ev.aggregate === "all" ? "needs every agent to pass" : "succeeds if any agent passes"}` : ""),
      Object.keys(ev.agents).length
        ? el("table", {}, el("thead", {}, el("tr", {}, ["Agent", "Tests passed", "Score"].map((h) => el("th", {}, h)))),
            el("tbody", {}, Object.entries(ev.agents).map(([a, r]) => el("tr", {}, el("td", {}, a),
              el("td", {}, `${r.passed} / ${r.total}`), el("td", { class: r.success ? "eval-ok" : "eval-bad" }, `${Math.round(r.score * 100)}%`)))))
        : null,
      state.run.state === "finished" ? el("button", { type: "button", id: "evaluate-again", onclick: async () => {
        toast("Evaluating…");
        try { await api(`/api/runs/${runId}/evaluate`, { method: "POST" }); await loadRun(); state.summaryAt = 0; renderBody(); toast("Evaluated"); }
        catch (err) { toast(`Evaluation failed: ${err.message}`); }
      } }, ev.status === "done" ? "Evaluate again" : "Evaluate now") : null) : null;
    return el("div", { class: "summary" },
      evalBox,
      el("div", { class: "cards" },
        [["Cost", usd(t.cost_usd)], ["Model calls", t.calls], ["Messages", t.messages_sent],
         ["Messages refused", t.messages_refused], ["Calls refused", t.calls_refused]].map(([label, value]) =>
          el("div", { class: "card" }, el("div", { class: "label" }, label), el("div", { class: "value" }, value)))),
      el("h2", {}, "Agents"),
      el("div", { class: "scroll" }, el("table", { class: "agents-summary" },
        el("thead", {}, el("tr", {}, el("th", {}, ""), ids.map((id) => el("th", {}, id)))),
        el("tbody", {},
          row("Status", (a) => a.last_status || "–"),
          row("Exit", (a) => (a.exit ? `${a.exit.exit_code}${a.exit.oom_killed ? " (out of memory)" : ""}` : "–")),
          row("Cost", (a) => usd(a.cost_usd)),
          row("Model calls", (a) => a.calls + (a.errors ? ` (+${a.errors} errors)` : "")),
          row("Tokens in / cached / out", (a) => `${a.tokens.input} / ${a.tokens.cached_input} / ${a.tokens.output}`),
          row("Tools used", (a) => counts(a.tools)),
          row("Messages sent / read", (a) => `${a.messages_sent} / ${a.messages_read}`),
          row("Messages refused", (a) => counts(a.messages_refused)),
          row("Calls refused", (a) => counts(a.refused_calls)),
          row("Crashes / restarts", (a) => `${a.crashes} / ${a.restarts}`),
          row("Peak memory", (a) => (a.peak_memory_mb === null ? "–" : `${a.peak_memory_mb} MB`))))),
      el("h2", {}, "How each agent finished"),
      el("div", { class: "finish-cards" }, ids.map((id) => el("div", { class: "card finish" },
        el("div", { class: "label" }, id),
        s.agents[id].finish_summary
          ? el("div", { class: "content" }, s.agents[id].finish_summary)  // agent text: text only
          : el("div", { class: "muted" }, "no finish summary")))),
      el("h2", {}, "Who messaged whom"),
      graphView(s),
      Object.keys(s.messages).length
        ? el("table", {}, el("thead", {}, el("tr", {}, el("th", {}, "From"), el("th", {}, "To"), el("th", {}, "Messages"))),
            el("tbody", {}, Object.entries(s.messages).flatMap(([from, targets]) =>
              Object.entries(targets).map(([to, n]) => el("tr", {}, el("td", {}, from), el("td", {}, to), el("td", {}, n))))))
        : el("div", { class: "muted" }, "No messages."),
      el("h2", {}, "Notable moments"),
      el("div", { class: "notable" }, s.notable.map((n) => el("div", { class: "note" },
        el("span", { class: "meta" }, [clock(n.ts), n.agent_id, n.kind].filter(Boolean).join(" · ")),
        el("span", { class: "text" }, n.text)))),
      s.notable_omitted ? el("div", { class: "muted" }, `and ${s.notable_omitted} more (see Events)`) : null);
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
    // The newest 500, or 500 around an event being shown.
    let shown = matching.slice(-500);
    if (state.focus && !shown.some((e) => e.id === state.focus)) {
      const at = matching.findIndex((e) => e.id === state.focus);
      if (at >= 0) shown = matching.slice(Math.max(0, at - 250), at + 250);
    }
    shown = shown.slice().reverse();
    const noted = new Set((state.notes || []).map((n) => n.from_event_id));
    const rows = [];
    for (const e of shown) {
      rows.push(el("tr", { class: "clickable", "data-event-id": e.id,
        onclick: () => { state.open.has(e.id) ? state.open.delete(e.id) : state.open.add(e.id); renderBody(); } },
        el("td", { class: "ts" }, clock(e.ts)),
        el("td", { class: `src-${e.source}` }, e.source),
        el("td", {}, e.agent_id || ""),
        el("td", { class: "type" }, e.type, noted.has(e.id) ? el("span", { class: "noted", title: "has a note" }, " ✎") : ""),
        el("td", { class: "summary" }, summary(e))));
      if (state.open.has(e.id)) {
        const note = el("textarea", { class: "event-note", placeholder: "Your note on this event…", "data-note-for": e.id });
        rows.push(el("tr", {}, el("td", { colspan: 5 }, el("pre", {}, JSON.stringify(e, null, 2)),
          (state.notes || []).filter((n) => n.from_event_id === e.id).map((n) => el("div", { class: "note-inline" }, "✎ ", n.text)),
          el("div", { class: "note-add" }, note,
            el("button", { type: "button", onclick: () => note.value.trim() && saveNote(note.value.trim(), e.id) }, "Add note")))));
      }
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

  // The events (with every model call's messages: many MB for a long run) are loaded only
  // when a tab that shows them is opened; Summary, Files, Search, Notes and Analysis come
  // from the API. History first, in pages of 1000, then the live stream from where it ends.
  let stream = null;
  let runTimer = null;
  const scheduleRun = () => {  // at most one run refresh per second
    if (runTimer) return;
    runTimer = setTimeout(() => { runTimer = null; loadRun(); }, 1000);
  };
  async function ensureEvents() {
    if (state.eventsStatus === "loading" || state.eventsStatus === "ready") return;
    state.eventsStatus = "loading";
    state.events = [];
    let cursor = 0;
    try {
      for (;;) {
        const page = await api(`/api/events?run_id=${encodeURIComponent(runId)}&since=${cursor}&limit=1000`);
        if (closed) return;
        state.events.push(...page.events);
        cursor = page.next_cursor;
        if (page.events.length < 1000) break;
        const note = document.getElementById("events-loading");
        if (note) note.textContent = `Loading events… (${state.events.length} so far)`;
      }
    } catch (err) {
      state.eventsStatus = "error";
      toast(`Cannot load events: ${err.message}`);
      renderBody();
      return;
    }
    state.eventsStatus = "ready";
    if (state.run) renderHeader();
    renderBody();
    stream = new EventSource(`/api/events/stream?run_id=${encodeURIComponent(runId)}&since=${cursor}`);
    stream.onmessage = (message) => {
      const event = JSON.parse(message.data);
      state.events.push(event);
      if (event.type.startsWith("file.")) state.files = null;  // reloaded when shown
      if (/^(run|agent|budget)\./.test(event.type)) scheduleRun();
      scheduleRender();
    };
  }

  let closed = false;
  await loadRun();
  await loadNotes();
  renderBody();
  const timer = setInterval(() => {
    loadRun();
    if (state.tab === "report" && state.run && !["finished", "failed"].includes(state.run.state)) loadReport();
    // Without the event stream, the open tab is refreshed with the run.
    const live = state.run && !["finished", "failed"].includes(state.run.state);
    if (live && state.eventsStatus !== "ready" && state.tab === "summary") scheduleRender();
  }, 5000);
  cleanup = () => { closed = true; if (stream) stream.close(); clearInterval(timer); clearTimeout(runTimer); };
}

route();
