// Settings: provider keys (set here, never shown again), their status and balance, the
// models agents can be given, and a provider's catalog to add more from.
import { html, useEffect, useRef, useState } from "../lib/html.js";
import { api, del, invalidate, post, put, useApi } from "../lib/api.js";
import { ago, money } from "../lib/format.js";
import { attempt, Badge, Card, Empty, ErrorBox, Loading, PageHead } from "../components/ui.js";
import { WorkersSettings } from "./workers.js";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const perM = (v) => `$${Number(v).toFixed(v < 1 ? 3 : 2)}`;

// The gateway checks keys (the admin cannot reach providers): wait for its answer.
async function waitForCheck(name, requestedAt, setBusy) {
  setBusy("Checking…");
  for (let i = 0; i < 20; i += 1) {
    await sleep(1500);
    const now = (await api("/api/providers")).find((x) => x.name === name);
    if (now && now.status && now.status.checked_at >= requestedAt - 1) {
      setBusy("");
      invalidate("/api/providers");
      return;
    }
  }
  setBusy("No answer from the gateway yet (is it running?).");
}

const Spend = ({ x, label }) => (x ? html`<div class="small">${label}: the provider's balance fell by ${money(x.provider_spent, x.currency)};
  the lab recorded ${money(x.lab_recorded, "USD")}${x.topped_up ? html`<span class="muted"> (topped up in between: not comparable)</span>` : null}</div>` : null);

function Provider({ p }) {
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState("");
  const s = p.status;
  if (p.kind !== "openai") {
    return html`<${Card} class="provider" title=${html`${p.name} <span class="muted small">${p.kind}</span>`}>
      <p class="muted">Runs in the gateway itself; no key, no cost.</p></${Card}>`;
  }
  const source = p.ui_key ? `set here (${p.ui_key.hint}, ${ago(p.ui_key.set_at)})` : s && s.key_source === "env" ? "from .env in the VM" : "none";
  const save = async () => {
    if (!key.trim()) return;
    const r = await attempt(() => put(`/api/providers/${p.name}/key`, { key: key.trim() }), "Key saved", "Not saved");
    if (r) { setKey(""); waitForCheck(p.name, r.check_requested_at, setBusy); }
  };
  const test = async () => {
    const r = await attempt(() => post(`/api/providers/${p.name}/check`), null, "Test failed");
    if (r) waitForCheck(p.name, r.check_requested_at, setBusy);
  };
  const remove = async () => {
    if (!confirm(`Remove the key set here for ${p.name}? The gateway falls back to .env, if it has one.`)) return;
    const r = await attempt(() => del(`/api/providers/${p.name}/key`), null, "Not removed");
    if (r) { attempt(async () => r, r.removed ? "Key removed" : "No key to remove"); invalidate("/api/providers"); }
  };
  return html`<${Card} class="provider" title=${html`${p.name} <span class="muted small">${p.kind}</span>`}
      actions=${!s ? html`<${Badge}>not checked</${Badge}>` : s.ok ? html`<${Badge} tone="green">works</${Badge}>` : html`<${Badge} tone="red">failing</${Badge}>`}>
    <dl class="facts">
      <dt>Key</dt><dd>${source}</dd>
      <dt>Status</dt><dd>${!s ? html`<span class="muted">not checked yet</span>`
        : s.ok ? html`<span class="eval-ok">works</span> <span class="muted">(checked ${ago(s.checked_at)})</span>`
        : html`<span class="eval-bad">${s.error || "failed"}</span> <span class="muted">(checked ${ago(s.checked_at)})</span>`}</dd>
      ${s && s.balance ? html`<dt>Balance</dt><dd><strong>${money(s.balance.total, s.balance.currency)}</strong></dd>` : null}
    </dl>
    <${Spend} x=${p.spending_24h} label="Last 24 h" /><${Spend} x=${p.spending_all} label="Since the first reading" />
    <div class="key-row top-gap">
      <input type="password" id=${`key-${p.name}`} placeholder="paste a new API key" autocomplete="off" spellcheck="false"
        value=${key} onInput=${(e) => setKey(e.currentTarget.value)} onKeyDown=${(e) => { if (e.key === "Enter") save(); }} />
      <button type="button" class="primary" id=${`save-${p.name}`} onClick=${save}>Save key</button>
      <button type="button" id=${`check-${p.name}`} onClick=${test}>Test</button>
      ${p.ui_key ? html`<button type="button" class="danger" onClick=${remove}>Remove</button>` : null}
    </div>
    ${busy ? html`<p class="muted small top-gap">${busy}</p>` : null}
  </${Card}>`;
}

function Catalog({ p }) {
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [note, setNote] = useState("");
  const timer = useRef(null);
  useEffect(() => () => clearTimeout(timer.current), []);
  const path = `/api/providers/${p.name}/catalog?limit=40&q=${encodeURIComponent(query)}`;
  const r = useApi(path);
  const refresh = async () => {
    const req = await attempt(() => post(`/api/providers/${p.name}/catalog/refresh`), null, "Refresh failed");
    if (!req) return;
    setNote("Fetching…");
    for (let i = 0; i < 20; i += 1) {
      await sleep(1500);
      const c = await api(`/api/providers/${p.name}/catalog?limit=1`);
      if (c.fetched_at && c.fetched_at >= req.requested_at - 1) { setNote(""); invalidate(`/api/providers/${p.name}/catalog`); return; }
    }
    setNote("No answer from the gateway yet (is it running?).");
  };
  const add = async (m) => {
    const added = await attempt(() => post("/api/models", { provider: p.name, upstream: m.id }), null, "Not added");
    if (added) { attempt(async () => added, `Added ${added.name}`); invalidate("/api/models", `/api/providers/${p.name}/catalog`); }
  };
  const data = r.data;
  return html`<${Card} title=${`${p.name} catalog`}>
    <div class="key-row">
      <input type="search" id=${`catalog-q-${p.name}`} placeholder="search, e.g. qwen, llama, gemini" spellcheck="false" value=${q}
        onInput=${(e) => { const v = e.currentTarget.value; setQ(v); clearTimeout(timer.current); timer.current = setTimeout(() => setQuery(v), 300); }} />
      <button type="button" onClick=${refresh}>Refresh catalog</button>
    </div>
    <div class="catalog" id=${`catalog-${p.name}`}>
      ${note ? html`<p class="muted">${note}</p>` : null}
      ${r.error ? html`<${ErrorBox} error=${r.error} />` : !data ? html`<${Loading} />`
        : !data.fetched_at ? html`<p class="muted top-gap">Not fetched yet: press Refresh catalog.</p>`
        : html`<p class="muted small top-gap">${data.matches} of ${data.total} models that can call tools, cheapest first
            (fetched ${ago(data.fetched_at)}). Prices are the catalog's, per million tokens.</p>
          <div class="scroll"><table class="comparison">
            <thead><tr><th></th><th>Model</th><th class="num">In / M</th><th class="num">Out / M</th><th class="num">Context</th></tr></thead>
            <tbody>${data.models.map((m) => html`<tr key=${m.id}>
              <td class="nowrap">${m.added_as ? html`<span class="muted small">added as ${m.added_as}</span>`
                : html`<button type="button" class="small primary add-model" onClick=${() => add(m)}>Add</button>`}</td>
              <td>${m.name}<div class="muted small">${m.id}${m.reasoning ? " · reasoning" : ""}</div></td>
              <td class="num">${perM(m.price_in_per_m)}</td><td class="num">${perM(m.price_out_per_m)}</td>
              <td class="num">${m.context_length ? `${Math.round(m.context_length / 1000)}k` : "–"}</td>
            </tr>`)}</tbody>
          </table></div>`}
    </div>
  </${Card}>`;
}

function Models({ providers }) {
  const models = useApi("/api/models");
  const remove = async (m) => {
    if (!confirm(`Remove ${m.name}? Runs that used it keep its prices.`)) return;
    if (await attempt(() => del(`/api/models/${m.name}`), "Model removed", "Not removed")) invalidate("/api/models", "/api/providers/");
  };
  return html`<div class="stack" id="models-section">
    <div class="section-title"><h2>Models</h2></div>
    <p class="muted">What agents can be given. Models added from a catalog are kept on the lab's data disk with the catalog's
      prices; the lab prices every call with them, and each run records them in its snapshot. Check a model's prices on the
      provider's site before a long experiment.</p>
    <div class="card flush"><div class="scroll"><table class="comparison" id="models">
      <thead><tr><th>Model</th><th>Provider</th><th class="num">In / M</th><th class="num">Cached / M</th><th class="num">Out / M</th><th></th></tr></thead>
      <tbody>${(models.data || []).map((m) => html`<tr key=${m.name}>
        <td><strong>${m.name}</strong></td><td>${m.provider}</td>
        <td class="num">${perM(m.price_in_per_m)}</td><td class="num">${perM(m.price_in_cached_per_m)}</td><td class="num">${perM(m.price_out_per_m)}</td>
        <td class="nowrap">${m.added ? html`<button type="button" class="small danger" onClick=${() => remove(m)}>Remove</button>`
          : html`<span class="muted small">${m.mock ? "test" : "providers.yaml"}</span>`}</td>
      </tr>`)}</tbody>
    </table></div></div>
    ${providers.filter((p) => p.has_catalog).map((p) => html`<${Catalog} key=${p.name} p=${p} />`)}
  </div>`;
}

export function SettingsView() {
  const providers = useApi("/api/providers", { interval: 30000 });
  const head = html`<${PageHead} title="Settings" />`;
  if (providers.error) return html`${head}<${ErrorBox} error=${`Cannot load providers: ${providers.error.message}`} />`;
  if (!providers.data) return html`${head}<${Loading} />`;
  return html`${head}
    <div class="section-title"><h2>Model providers</h2></div>
    <p class="muted">A key saved here is stored on the lab's data disk for the gateway only. It is never shown again, sent to
      agents, logged or exported. The gateway checks keys and reads the balance every 10 minutes, or when you press Test.</p>
    <div class="providers">${providers.data.length ? providers.data.map((p) => html`<${Provider} key=${p.name} p=${p} />`)
      : html`<${Empty}>No providers in providers.yaml.</${Empty}>`}</div>
    <${Models} providers=${providers.data} />
    <${WorkersSettings} />`;
}
