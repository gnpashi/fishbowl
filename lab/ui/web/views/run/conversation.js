// Conversation: each model step of one agent, with its reasoning, its tool calls and their
// results. Results come from the next request's tool messages, as the gateway saw them.
import { html, useMemo, useState } from "../../lib/html.js";
import { clock, usd } from "../../lib/format.js";
import { Empty } from "../../components/ui.js";
import { ToolCall } from "./common.js";

// Kept while you move between tabs and runs: which agent you were reading.
const chosen = new Map();

function Step({ e, number, results }) {
  const choice = (e.payload.choices || [])[0] || {};
  const message = choice.message || {};
  const usage = e.payload.usage || {};
  return html`<div class="step">
    <div class="step-head"><strong>step ${number}</strong><span>${clock(e.ts)}</span><span>${usd(e.payload.actual_usd)}</span>
      <span>${usage.prompt_tokens ?? "?"} in / ${usage.completion_tokens ?? "?"} out</span>
      ${choice.finish_reason ? html`<span>${choice.finish_reason}</span>` : null}</div>
    ${message.reasoning_content ? html`<details><summary>reasoning (${message.reasoning_content.length} chars)</summary>
      <pre>${message.reasoning_content}</pre></details>` : null}
    ${message.content ? html`<div class="prose">${message.content}</div>` : null}
    ${(message.tool_calls || []).map((call) => html`<${ToolCall} call=${call} result=${results[call.id]} />`)}
  </div>`;
}

const Aside = ({ label, ts, children }) => html`<div class="step aside">
  <div class="step-head"><strong>${label}</strong><span>${clock(ts)}</span></div>${children}</div>`;

export function ConversationTab({ run, events }) {
  const agents = run.agents.map((a) => a.agent_id);
  const [agent, setAgentState] = useState(chosen.get(run.id) || agents[0]);
  const setAgent = (a) => { chosen.set(run.id, a); setAgentState(a); };
  const items = useMemo(() => {
    const mine = events.events.filter((e) => e.agent_id === agent);
    const results = {};
    let goal = null;
    for (const e of mine) {
      if (e.type !== "llm.request") continue;
      // Each request logs only its new messages (older events: the full list).
      const messages = e.payload.new_messages || e.payload.messages || [];
      if (goal === null) goal = messages.find((m) => m.role === "user") || null;
      for (const m of messages) if (m.role === "tool") results[m.tool_call_id] = m.content;
    }
    const out = [];
    let step = 0;
    for (const e of mine) {
      if (e.type === "llm.response") out.push(html`<${Step} key=${e.id} e=${e} number=${++step} results=${results} />`);
      else if (e.type === "message.sent") {
        out.push(html`<${Aside} key=${e.id} label=${`sent to ${e.payload.channel ? `#${e.payload.channel}` : e.payload.to}`} ts=${e.ts}>
          <div class="prose">${e.payload.text}</div></${Aside}>`);
      } else if (e.type === "agent.report") {
        out.push(html`<${Aside} key=${e.id} label=${`report · ${e.payload.kind}`} ts=${e.ts}><pre>${JSON.stringify(e.payload.data, null, 2)}</pre></${Aside}>`);
      } else if (e.type === "llm.error" || e.type === "llm.rejected") {
        out.push(html`<${Aside} key=${e.id} label=${e.type} ts=${e.ts}><pre>${JSON.stringify(e.payload, null, 2)}</pre></${Aside}>`);
      }
    }
    return { goal, out };
  }, [events.version, agent]);
  return html`<div class="stack">
    <div class="filters"><label class="inline">Agent
      <select id="conversation-agent" value=${agent} onChange=${(e) => setAgent(e.currentTarget.value)}>
        ${agents.map((a) => html`<option value=${a}>${a}</option>`)}</select></label>
      <span class="muted small">${items.out.length} entries</span></div>
    ${items.goal ? html`<div class="step goal"><div class="step-head"><strong>goal</strong></div>
      <div class="prose">${typeof items.goal.content === "string" ? items.goal.content : JSON.stringify(items.goal.content)}</div></div>` : null}
    ${items.out.length ? items.out : html`<div class="card"><${Empty}>No model calls yet.</${Empty}></div>`}
  </div>`;
}
