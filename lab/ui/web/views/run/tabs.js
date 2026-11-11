// The run's smaller tabs: messages, shared files, raw events (with notes), search, notes.
import { html, useEffect, useMemo, useRef, useState } from "../../lib/html.js";
import { api, del, invalidate, post, useApi } from "../../lib/api.js";
import { clock } from "../../lib/format.js";
import { attempt, Badge, Card, Empty, ErrorBox, Icon, Loading, Mono } from "../../components/ui.js";
import { summarize } from "./common.js";

async function saveNote(runId, text, eventId) {
  const done = await attempt(() => post(`/api/runs/${runId}/annotations`, { text, ...(eventId ? { from_event_id: eventId } : {}) }),
    "Note saved", "Note failed");
  if (done) invalidate(`/api/runs/${runId}/annotations`);
  return done;
}

// Messages between agents, as the gateway recorded them: sent and refused.
export function MessagesTab({ exp, events }) {
  const config = exp ? exp.config : {};
  const channels = config.channels || [];
  const rows = useMemo(() => events.events.filter((e) => e.type === "message.sent" || e.type === "message.rejected"), [events.version]);
  return html`<div class="stack">
    <div class="filters">
      ${channels.length ? channels.map((c) => html`<${Badge} tone="accent">#${c.name}: ${c.members.join(", ")}</${Badge}>`)
        : html`<span class="muted">No channels: every agent is isolated.</span>`}
      <span class="muted small">direct messages: ${config.dm_policy === "none" ? "off" : "between agents sharing a channel"}</span>
    </div>
    ${rows.length ? html`<div class="card flush"><div class="scroll"><table class="events messages">
      <thead><tr><th>Time</th><th>From</th><th>To</th><th>Message</th></tr></thead>
      <tbody>${rows.map((e) => {
        const p = e.payload;
        const rejected = e.type === "message.rejected";
        return html`<tr key=${e.id} class=${rejected ? "rejected" : ""}>
          <td class="ts">${clock(e.ts)}</td><td class="nowrap">${p.from || e.agent_id}</td>
          <td class="nowrap">${p.channel ? `#${p.channel}` : p.to ? `→ ${p.to}` : "?"}</td>
          <td class="text-cell">${rejected ? `refused: ${p.reason}` : p.text}</td></tr>`;
      })}</tbody>
    </table></div></div>` : html`<div class="card"><${Empty}>No messages.</${Empty}></div>`}
  </div>`;
}

// Shared files: every file with its versions; pick a version to read it.
export function FilesTab({ run }) {
  const files = useApi(`/api/runs/${run.id}/files`);
  const [open, setOpen] = useState(null);  // {v, data, error}
  const show = async (v) => {
    setOpen({ v });
    try {
      const data = await api(`/api/runs/${run.id}/files/content?space=${encodeURIComponent(v.space)}&path=${encodeURIComponent(v.path)}&version=${v.version}`);
      setOpen({ v, data });
    } catch (error) { setOpen({ v, error }); }
  };
  if (files.error) return html`<${ErrorBox} error=${files.error} />`;
  if (!files.data) return html`<${Loading} label="Loading files…" />`;
  if (!files.data.length) return html`<div class="card"><${Empty}>No shared files in this run.</${Empty}></div>`;
  const byFile = new Map();
  for (const v of files.data) {
    const key = `${v.space}/${v.path}`;
    if (!byFile.has(key)) byFile.set(key, []);
    byFile.get(key).push(v);
  }
  return html`<div class="stack">
    <div class="card flush"><div class="scroll"><table class="files">
      <thead><tr><th>File</th><th>Versions (author)</th></tr></thead>
      <tbody>${[...byFile.entries()].map(([key, versions]) => html`<tr key=${key}>
        <td class="nowrap"><${Mono}>${key}</${Mono}>${versions[versions.length - 1].deleted ? html` <span class="muted">(deleted)</span>` : null}</td>
        <td><div class="chips">${versions.map((v) => html`<button type="button"
          class=${`chip${open && open.v === v ? " active" : ""}`} onClick=${() => show(v)}>v${v.version} ${v.author}${v.deleted ? " ✕" : ""}</button>`)}</div></td>
      </tr>`)}</tbody>
    </table></div></div>
    <div class="file-view" id="file-view">${open ? html`
      <div class="file-head">${open.v.space}/${open.v.path} · version ${open.v.version}${open.data ? ` by ${open.data.author}` : ""}</div>
      ${open.error ? html`<${ErrorBox} error=${open.error} />` : !open.data ? html`<${Loading} />`
        : open.data.deleted ? html`<div class="muted pad">(deleted in this version)</div>` : html`<pre>${open.data.content}</pre>`}`
      : html`<div class="muted pad">Pick a version to read it.</div>`}</div>
  </div>`;
}

// Kept per run while you switch tabs: filters and which rows are open.
const eventsState = new Map();
function stateFor(runId) {
  if (!eventsState.has(runId)) eventsState.set(runId, { filters: { agent: "", source: "", type: "" }, open: new Set() });
  return eventsState.get(runId);
}

function EventDetail({ run, e, notes }) {
  const [text, setText] = useState("");
  const add = async () => { if (text.trim() && await saveNote(run.id, text.trim(), e.id)) setText(""); };
  return html`<tr class="event-detail"><td colspan="5">
    <pre>${JSON.stringify(e, null, 2)}</pre>
    ${notes.filter((n) => n.from_event_id === e.id).map((n) => html`<div class="note-inline">✎ ${n.text}</div>`)}
    <div class="note-add">
      <textarea class="event-note" placeholder="Your note on this event…" data-note-for=${e.id} value=${text}
        onInput=${(ev) => setText(ev.currentTarget.value)}></textarea>
      <button type="button" onClick=${add}>Add note</button>
    </div>
  </td></tr>`;
}

export function EventsTab({ run, events, notes, focus }) {
  const st = stateFor(run.id);
  const [, rerender] = useState(0);
  const redraw = () => rerender((n) => n + 1);
  const f = st.filters;
  const focusId = focus && focus.id;
  // Showing one event: no filters, that row open.
  const handled = useRef(null);
  if (focus && handled.current !== focus.n) {
    handled.current = focus.n;
    st.filters = { agent: "", source: "", type: "" };
    st.open.add(focus.id);
  }
  useEffect(() => {
    if (!focusId) return;
    const row = document.querySelector(`tr[data-event-id="${focusId}"]`);
    if (row) row.scrollIntoView({ block: "center" });
  }, [focus && focus.n]);
  const matching = events.events.filter((e) => (!st.filters.agent || e.agent_id === st.filters.agent)
    && (!st.filters.source || e.source === st.filters.source) && (!st.filters.type || e.type.includes(st.filters.type)));
  // The newest 500, or 500 around the event being shown.
  let shown = matching.slice(-500);
  if (focusId && !shown.some((e) => e.id === focusId)) {
    const at = matching.findIndex((e) => e.id === focusId);
    if (at >= 0) shown = matching.slice(Math.max(0, at - 250), at + 250);
  }
  shown = shown.slice().reverse();
  const noted = new Set(notes.map((n) => n.from_event_id));
  const setFilter = (key) => (e) => { st.filters = { ...st.filters, [key]: e.currentTarget.value }; redraw(); };
  const toggle = (id) => { st.open.has(id) ? st.open.delete(id) : st.open.add(id); redraw(); };
  return html`<div class="stack">
    <div class="filters">
      <select value=${f.agent} onChange=${setFilter("agent")} aria-label="Agent"><option value="">all agents</option>
        ${run.agents.map((a) => html`<option value=${a.agent_id}>${a.agent_id}</option>`)}</select>
      <select value=${f.source} onChange=${setFilter("source")} aria-label="Source"><option value="">all sources</option>
        ${["system", "gateway", "runner", "agent"].map((s) => html`<option value=${s}>${s}</option>`)}</select>
      <input type="search" placeholder="type contains…" value=${f.type} onChange=${setFilter("type")} aria-label="Type contains" />
      <span class="muted small">${matching.length} events${matching.length > 500 ? " (500 shown)" : ""}</span>
    </div>
    <div class="card flush"><div class="scroll"><table class="events">
      <thead><tr><th>Time</th><th>Source</th><th>Agent</th><th>Type</th><th>Summary</th></tr></thead>
      <tbody>${shown.map((e) => html`
        <tr key=${e.id} class=${`clickable${st.open.has(e.id) ? " open" : ""}${e.id === focusId ? " focus" : ""}`}
          data-event-id=${e.id} onClick=${() => toggle(e.id)}>
          <td class="ts">${clock(e.ts)}</td><td class=${`src src-${e.source}`}>${e.source}</td>
          <td class="nowrap">${e.agent_id || ""}</td>
          <td class="type">${e.type}${noted.has(e.id) ? html`<span class="noted" title="has a note"> ✎</span>` : null}</td>
          <td class="text-cell clip">${summarize(e)}</td>
        </tr>
        ${st.open.has(e.id) ? html`<${EventDetail} key=${`d${e.id}`} run=${run} e=${e} notes=${notes} />` : null}`)}</tbody>
    </table></div></div>
  </div>`;
}

// Search: what agents said, thought, ran or wrote, across the whole run.
const searches = new Map();
export function SearchTab({ run, showEvent }) {
  const [q, setQ] = useState((searches.get(run.id) || {}).q || "");
  const [result, setResult] = useState((searches.get(run.id) || {}).result || null);
  const [state, setState] = useState("idle");
  const go = async () => {
    if (q.trim().length < 2) return;
    setState("busy");
    try {
      const r = await api(`/api/runs/${run.id}/search?q=${encodeURIComponent(q.trim())}`);
      setResult(r);
      searches.set(run.id, { q, result: r });
      setState("idle");
    } catch (err) { setState(err); }
  };
  return html`<div class="stack">
    <div class="filters">
      <input type="search" id="search-q" class="grow" placeholder="Search this run (at least 2 characters)…" value=${q}
        onInput=${(e) => setQ(e.currentTarget.value)} onKeyDown=${(e) => { if (e.key === "Enter") go(); }} />
      <button type="button" class="primary" id="search-go" onClick=${go}><${Icon} name="search" /> Search</button>
    </div>
    <div id="search-results">
      ${state === "busy" ? html`<${Loading} label="Searching…" />` : state instanceof Error ? html`<${ErrorBox} error=${state} />` : null}
      ${result && state === "idle" ? html`<p class="muted small">${result.hits.length}${result.truncated ? "+" : ""} matches for “${result.query}”</p>
        <div class="notable">${result.hits.map((hit) => html`<div class="note clickable" onClick=${() => showEvent(hit.id)}>
          <span class="meta">${[clock(hit.ts), hit.agent_id, hit.type].filter(Boolean).join(" · ")}</span>
          <span class="text">${hit.snippet}</span></div>`)}</div>` : null}
    </div>
  </div>`;
}

// Notes: the researcher's interpretation, kept apart from the record.
export function NotesTab({ run, events, notes, showEvent }) {
  const [text, setText] = useState("");
  const byId = new Map(events.events.map((e) => [e.id, e]));
  const remove = async (n) => {
    if (!confirm("Delete this note?")) return;
    if (await attempt(() => del(`/api/annotations/${n.id}`), "Note deleted", "Not deleted")) invalidate(`/api/runs/${run.id}/annotations`);
  };
  const link = (id, label) => html`<a href="#" onClick=${(ev) => { ev.preventDefault(); showEvent(id); }}>${label}</a>`;
  return html`<${Card} class="notes">
    <p class="muted small">Notes are your interpretation. They are kept apart from the events (the record), can be deleted,
      and are in the export.</p>
    ${notes.length ? html`<div class="notable">${notes.map((n) => {
      const e = byId.get(n.from_event_id);
      return html`<div class="note" key=${n.id}>
        <span class="meta">${e ? link(e.id, `${clock(e.ts)} ${e.agent_id || "lab"} ${e.type}`)
          : n.from_event_id ? link(n.from_event_id, `event ${n.from_event_id}`) : "the run"}</span>
        <span class="text">${n.text}</span>
        <button type="button" class="ghost icon small danger" aria-label="Delete note" onClick=${() => remove(n)}><${Icon} name="x" /></button>
      </div>`;
    })}</div>` : html`<p class="muted">No notes yet.</p>`}
    <textarea id="note-text" class="top-gap" value=${text} onInput=${(e) => setText(e.currentTarget.value)}
      placeholder="A note on the run as a whole (a note on one event: open it in Events)"></textarea>
    <div class="actions top-gap"><button type="button" id="note-save" class="primary"
      onClick=${async () => { if (text.trim() && await saveNote(run.id, text.trim())) setText(""); }}>Add note</button></div>
  </${Card}>`;
}
