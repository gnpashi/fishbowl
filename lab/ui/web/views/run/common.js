// What the run's tabs share: a one-line summary of an event, tool calls and their output.
import { html } from "../../lib/html.js";
import { usd } from "../../lib/format.js";

export function summarize(e) {
  const p = e.payload || {};
  switch (e.type) {
    case "run.state_changed": return `${p.from ?? "∅"} → ${p.to} (${p.reason})`;
    case "llm.request": return `${p.model ?? "?"}, max ${p.max_tokens ?? "?"} tokens, ${p.message_count ?? (p.messages || []).length} messages (${(p.new_messages || p.messages || []).length} new), reserved ${usd(p.reserved_usd)}`;
    case "llm.response": {
      const m = ((p.choices || [])[0] || {}).message || {};
      const calls = (m.tool_calls || []).map((c) => (c.function || {}).name).join(", ");
      return `${usd(p.actual_usd)} · ${calls ? `calls ${calls}` : (m.content || "").slice(0, 120)}`;
    }
    case "budget.reserved": return `reserved ${usd(p.reserved_usd)}, agent left ${usd(p.agent_remaining_usd)}`;
    case "budget.settled": return `actual ${usd(p.actual_usd)} of ${usd(p.reserved_usd)}${p.overrun ? " OVERRUN" : ""}`;
    case "message.sent": return `${p.from || e.agent_id} → ${p.channel ? `#${p.channel}` : p.to}: ${String(p.text || "").slice(0, 160)}`;
    case "message.rejected": return `${p.from || e.agent_id} → ${p.channel ? `#${p.channel}` : p.to} refused: ${p.reason}`;
    case "agent.report": return `${p.kind}: ${JSON.stringify(p.data).slice(0, 160)}`;
    default: return JSON.stringify(p).slice(0, 160);
  }
}

export function ToolCall({ call, result }) {
  const fn = call.function || {};
  let args = fn.arguments;
  try { args = JSON.parse(fn.arguments); } catch { /* shown as text */ }
  const shown = fn.name === "bash" && args && args.command !== undefined ? args.command : JSON.stringify(args, null, 2);
  let output = result;
  if (result !== undefined) {
    try {
      const r = JSON.parse(result);
      if (r && typeof r === "object" && ("stdout" in r || "exit_code" in r)) {
        output = [`exit ${r.exit_code ?? "–"}${r.error ? ` (${r.error})` : ""}`,
          r.stdout ? r.stdout : null, r.stderr ? `[stderr]\n${r.stderr}` : null].filter(Boolean).join("\n");
      }
    } catch { /* plain text */ }
  }
  return html`<div class="tool">
    <div class="tool-name">${fn.name || "tool"}</div>
    <pre class="tool-input">${shown}</pre>
    ${result === undefined ? html`<div class="muted small">…no result yet</div>` : html`<pre class="tool-output">${output}</pre>`}
  </div>`;
}

// The group name of an agent (its spec's name without the experiment's prefix).
export function groupName(run, agent) {
  const name = agent.spec_name || "";
  const prefix = `${run.experiment_name} / `;
  return name.startsWith(prefix) ? name.slice(prefix.length) : "";
}

export const TAB_NEEDS_EVENTS = new Set(["timeline", "conversation", "messages", "events"]);
