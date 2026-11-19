// The frame around every page: navigation, the provider balance, the emergency stop.
import { html } from "../lib/html.js";
import { invalidate, post, useApi } from "../lib/api.js";
import { money } from "../lib/format.js";
import { attempt, Icon, Toasts } from "./ui.js";

const NAV = [
  ["experiments", "#/", "list", "Experiments"],
  ["new", "#/new", "plus", "New experiment"],
  ["plan", "#/plan", "flask", "Plan"],
  ["compare", "#/compare", "compare", "Compare"],
  ["workers", "#/workers", "server", "Workers"],
  ["settings", "#/settings", "gear", "Settings"],
];

function Balance() {
  const { data } = useApi("/api/providers", { interval: 60000, maxAge: 30000 });
  if (!Array.isArray(data)) return null;
  const withBalance = data.find((p) => p.status && p.status.balance);
  const broken = data.find((p) => p.status && p.status.ok === false && p.kind === "openai");
  if (!withBalance && !broken) return null;
  return html`<a class=${`balance-chip${broken ? " bad" : ""}`} id="balance" href="#/settings" title="Provider balance and keys">
    ${withBalance
      ? html`<span>${withBalance.name}</span><strong>${money(withBalance.status.balance.total, withBalance.status.balance.currency)}</strong>`
      : html`<span>${broken.name}: key problem</span>`}
  </a>`;
}

function Version() {
  const { data } = useApi("/health", { maxAge: 300000 });
  return data && data.commit ? html`<span class="version muted" id="version" title="The commit this lab runs">version ${data.commit}</span>` : null;
}

async function killAll() {
  if (!confirm("Kill every active run now? Agents are killed immediately.")) return;
  const result = await attempt(() => post("/api/kill-all"), null, "Kill all failed");
  if (result) {
    invalidate("/api/runs");
    attempt(async () => result, `Killed ${result.killed.length} run(s)`);
  }
}

export function Shell({ route, children }) {
  const current = route.name === "experiment" || route.name === "run" ? "experiments" : route.name;
  return html`<div class="shell">
    <nav class="sidebar" aria-label="Main">
      <a class="brand" href="#/"><span class="brand-mark" aria-hidden="true">◐</span><span>Fishbowl<small>Agent Lab</small></span></a>
      ${NAV.map(([name, href, icon, label]) => html`<a class="nav-item" href=${href} id=${`nav-${name}`}
          aria-current=${current === name ? "page" : undefined}><${Icon} name=${icon} /><span class=${name === "new" ? "label-long" : ""}>${name === "new" ? label : label}</span></a>`)}
      <div class="sidebar-foot">
        <${Balance} />
        <${Version} />
        <button type="button" class="danger small" id="kill-all" onClick=${killAll} title="Kill every active run now">
          <${Icon} name="stop" size=${12} /> Kill all</button>
      </div>
    </nav>
    <main class="main" id="app"><div class="page">${children}</div></main>
    <${Toasts} />
  </div>`;
}
