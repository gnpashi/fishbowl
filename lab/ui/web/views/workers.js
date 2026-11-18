// Cloud workers (PLAN.md, stage 11): the machines the lab creates for runs and deletes
// after them; and, in Settings, the cloud token and the limits (never above the
// ceilings set at install on the server).
import { html, useState } from "../lib/html.js";
import { del, invalidate, put, useApi } from "../lib/api.js";
import { ago, usd } from "../lib/format.js";
import { attempt, Badge, Card, Empty, ErrorBox, Icon, Loading, Mono, PageHead } from "../components/ui.js";

const STATE_TONES = { booting: "blue", preparing: "blue", ready: "green", busy: "blue", idle: "gray",
  deleting: "amber", destroyed: "gray", failed: "red", requested: "gray" };
const LIMIT_FIELDS = [
  ["max_workers", "Workers at once", "", 1],
  ["max_price_hourly", "Largest size", "USD per hour", 0.01],
  ["max_hours", "A worker's lifetime", "hours, at most", 0.5],
  ["max_usd_per_experiment", "Per experiment", "USD of machine time", 0.5],
  ["max_usd_per_month", "Per month", "USD of machine time", 1],
  ["idle_minutes", "Keep idle for", "minutes, for the next run (0: delete at once)", 1],
];

export function WorkerState({ state }) {
  return html`<${Badge} tone=${STATE_TONES[state] || "gray"}>${state === "busy" || state === "preparing" || state === "booting"
    ? html`<span class="pulse"></span>` : null}${state}</${Badge}>`;
}

function deleteWorker(w) {
  if (!confirm(`Delete worker ${w.id} now? A run on it is killed.`)) return;
  attempt(() => del(`/api/workers/${w.id}`), `Deleting ${w.id}`, "Not deleted").then(() => invalidate("/api/workers"));
}

export function WorkersTable({ workers }) {
  if (!workers.length) return html`<${Empty}>No workers yet: a run that needs one makes one.</${Empty}>`;
  return html`<div class="scroll"><table class="workers" id="workers">
    <thead><tr><th>Worker</th><th>State</th><th>Size</th><th>Run</th><th class="opt">Created</th>
      <th class="num">Cost</th><th></th></tr></thead>
    <tbody>${workers.map((w) => html`<tr key=${w.id}>
      <td><${Mono}>${w.id}</${Mono}>${w.address ? html`<div class="muted small">${w.address}</div>` : null}</td>
      <td><${WorkerState} state=${w.state} />${w.detail && w.state !== "destroyed" ? html`<div class="muted small clip-text">${w.detail}</div>` : null}</td>
      <td class="nowrap">${w.size}<div class="muted small">${w.region} · ${usd(w.price_hourly, 3)}/h</div></td>
      <td>${w.run_id ? html`<a href=${`#/runs/${w.run_id}`}><${Mono}>${w.run_id}</${Mono}></a>` : "–"}</td>
      <td class="opt muted" title=${w.created_at}>${ago(w.created_at)}</td>
      <td class="num">${usd(w.cost_usd)}</td>
      <td class="pick">${w.state !== "destroyed" && w.state !== "deleting" ? html`<button type="button"
        class="ghost icon small danger delete-worker" title=${`Delete ${w.id}`} aria-label=${`Delete ${w.id}`}
        onClick=${() => deleteWorker(w)}><${Icon} name="trash" /></button>` : null}</td>
    </tr>`)}</tbody>
  </table></div>`;
}

export function WorkersView() {
  const fleet = useApi("/api/fleet", { interval: 10000 });
  const workers = useApi(fleet.data && fleet.data.enabled ? "/api/workers" : null, { interval: 5000 });
  const head = html`<${PageHead} title="Workers"
    subtitle="Cloud machines the lab creates for runs and deletes after them. Limits and the cloud token: Settings."
    actions=${html`<a class="button" href="#/settings">Settings</a>`} />`;
  if (fleet.error) return html`${head}<${ErrorBox} error=${fleet.error} />`;
  if (!fleet.data) return html`${head}<${Loading} />`;
  if (!fleet.data.enabled) return html`${head}<div class="card"><${Empty}>Cloud workers are not set up on this server.</${Empty}></div>`;
  const list = workers.data || [];
  const live = list.filter((w) => !["destroyed", "deleting"].includes(w.state));
  return html`${head}
    <div class="grid stats">
      <div class="stat"><div class="stat-label">Now</div><div class="stat-value">${live.length}</div>
        <div class="stat-note">of ${fleet.data.limits.max_workers} at most</div></div>
      <div class="stat"><div class="stat-label">This month</div><div class="stat-value">${usd(fleet.data.spent_month_usd, 2)}</div>
        <div class="stat-note">of ${usd(fleet.data.limits.max_usd_per_month, 2)}</div></div>
      <div class="stat"><div class="stat-label">Agents on this server</div><div class="stat-value">${fleet.data.local_agents ? "allowed" : "never"}</div>
        <div class="stat-note">${fleet.data.local_agents ? "runs without a worker run here" : "every run gets a worker"}</div></div>
    </div>
    <div class="card flush">${workers.error ? html`<${ErrorBox} error=${workers.error} />` : !workers.data ? html`<${Loading} />`
      : html`<${WorkersTable} workers=${list} />`}</div>`;
}

function TokenCard({ status }) {
  const [token, setToken] = useState("");
  const save = async () => {
    if (!token.trim()) return;
    if (await attempt(() => put("/api/fleet/token", { token: token.trim() }), "Token saved", "Not saved")) {
      setToken("");
      invalidate("/api/fleet");
    }
  };
  const remove = async () => {
    if (!confirm("Remove the cloud token? No worker can be made until a new one is set.")) return;
    if (await attempt(() => del("/api/fleet/token"), "Token removed", "Not removed")) invalidate("/api/fleet");
  };
  return html`<${Card} title="DigitalOcean token" actions=${status.token.set ? html`<${Badge} tone="green">set</${Badge}>` : html`<${Badge}>not set</${Badge}>`}>
    <p class="muted small">Make a token for the lab only, scoped to droplets, firewalls and tags. It is kept by the fleet
      service alone (its own volume), never shown again, logged or exported; the admin only passes it on.</p>
    <dl class="facts"><dt>Token</dt><dd>${status.token.set ? `set (${status.token.hint}, ${ago(status.token.set_at)})` : "none"}</dd>
      <dt>Control address</dt><dd>${status.control_ip || html`<span class="eval-bad">not set (FISHBOWL_CONTROL_IP)</span>`}</dd></dl>
    <div class="key-row top-gap">
      <input type="password" id="fleet-token" placeholder="paste a DigitalOcean API token" autocomplete="off" spellcheck="false"
        value=${token} onInput=${(e) => setToken(e.currentTarget.value)} onKeyDown=${(e) => { if (e.key === "Enter") save(); }} />
      <button type="button" class="primary" id="fleet-token-save" onClick=${save}>Save token</button>
      ${status.token.set ? html`<button type="button" class="danger" onClick=${remove}>Remove</button>` : null}
    </div>
  </${Card}>`;
}

function LimitsCard({ status }) {
  const sizes = useApi(status.token.set ? "/api/fleet/sizes" : null, { maxAge: 600000 });
  const [draft, setDraft] = useState(null);
  const limits = draft || status.limits;
  const set = (key, value) => setDraft({ ...limits, [key]: value });
  const save = async () => {
    const changes = {};
    for (const [key] of LIMIT_FIELDS) changes[key] = Number(limits[key]);
    changes.default_size = limits.default_size;
    changes.region = limits.region;
    if (await attempt(() => put("/api/fleet/limits", changes), "Limits saved", "Not saved")) {
      setDraft(null);
      invalidate("/api/fleet");
    }
  };
  const allowed = (sizes.data || []).filter((s) => s.regions.includes(limits.region) && s.price_hourly <= Number(limits.max_price_hourly) && s.available);
  return html`<${Card} title="Limits" id="fleet-limits">
    <p class="muted small">Every request for a worker is checked against these, and a worker's worst case (its price times its
      lifetime) counts against the cost limits. None can be set above its ceiling, which only the server's .env can change.</p>
    <div class="form-grid">
      ${LIMIT_FIELDS.map(([key, label, hint, step]) => html`<div class="field">
        <label for=${`limit-${key}`}>${label} <span class="hint">${hint}${status.ceilings[key] !== undefined ? ` · ceiling ${status.ceilings[key]}` : ""}</span></label>
        <input id=${`limit-${key}`} type="number" min="0" step=${step} max=${status.ceilings[key]}
          value=${limits[key]} onInput=${(e) => set(key, e.currentTarget.value)} /></div>`)}
      <div class="field"><label for="limit-region">Region <span class="hint">DigitalOcean's slug, e.g. fra1, ams3, nyc3</span></label>
        <input id="limit-region" value=${limits.region} onInput=${(e) => set("region", e.currentTarget.value.trim())} /></div>
      <div class="field"><label for="limit-default_size">Default size <span class="hint">when an experiment names none</span></label>
        ${sizes.data ? html`<select id="limit-default_size" value=${limits.default_size} onChange=${(e) => set("default_size", e.currentTarget.value)}>
            ${!allowed.some((s) => s.slug === limits.default_size) ? html`<option value=${limits.default_size}>${limits.default_size} (not allowed now)</option>` : null}
            ${allowed.map((s) => html`<option value=${s.slug}>${s.slug}: ${s.vcpus} vCPU, ${Math.round(s.memory_mb / 1024)} GB, ${usd(s.price_hourly, 3)}/h</option>`)}
          </select>`
          : html`<input id="limit-default_size" value=${limits.default_size} onInput=${(e) => set("default_size", e.currentTarget.value.trim())} />`}</div>
    </div>
    <div class="actions top-gap"><button type="button" class="primary" id="fleet-limits-save" onClick=${save} disabled=${!draft}>Save limits</button>
      ${draft ? html`<button type="button" class="ghost" onClick=${() => setDraft(null)}>Undo</button>` : null}</div>
  </${Card}>`;
}

export function WorkersSettings() {
  const fleet = useApi("/api/fleet", { interval: 30000 });
  if (fleet.error) return html`<${ErrorBox} error=${fleet.error} />`;
  if (!fleet.data) return html`<${Loading} />`;
  const status = fleet.data;
  return html`<div class="stack" id="workers-settings">
    <div class="section-title"><h2>Cloud workers</h2><a class="small" href="#/workers">the workers now →</a></div>
    ${status.enabled ? html`
      <p class="muted">${status.local_agents ? "Runs whose experiment asks for a worker run on one; the others run on this server."
        : "No agent runs on this server: every run gets a cloud worker, made for it and deleted after it."}</p>
      <div class="providers"><${TokenCard} status=${status} /></div>
      <${LimitsCard} status=${status} />`
      : html`<p class="muted">Not set up on this server (no fleet service): every run runs here.</p>`}
  </div>`;
}
