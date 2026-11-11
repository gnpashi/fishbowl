// Markdown as Preact nodes (a model wrote it: never HTML). Headings, paragraphs, lists,
// tables, fenced code, quotes, rules; inline `code`, **bold**, *italic*, links as plain
// text, and each [event N] (or [event N, M ...]) becomes whatever cite(id) returns.
import { h, html } from "../lib/html.js";

const LIST = "#?\\d+(?:\\s*(?:,|and|&)\\s*#?\\d+)*";
const INLINE = new RegExp(
  "(`[^`\\n]+`)|(\\*\\*[^*\\n]+\\*\\*)|(\\[events?\\s+" + LIST + "[^\\]\\n]*\\])|(\\[[^\\]\\n]+\\]\\([^)\\n]+\\))|(\\*[^*\\s][^*\\n]*\\*)",
  "gi",
);
const CITE = new RegExp("^\\[events?\\s+(" + LIST + ")([^\\]]*)\\]$", "i");

function inline(text, cite) {
  const out = [];
  let last = 0;
  for (const m of text.matchAll(INLINE)) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const t = m[0];
    if (m[1]) out.push(h("code", null, t.slice(1, -1)));
    else if (m[2]) out.push(h("strong", null, ...inline(t.slice(2, -2), cite)));
    else if (m[3]) {
      const parts = t.match(CITE);
      parts[1].match(/\d+/g).forEach((id, k) => {
        if (k) out.push(" ");
        out.push(cite(Number(id)));
      });
      if (parts[2].trim()) out.push(parts[2]);
    } else if (m[4]) {
      const split = t.indexOf("](");
      out.push(t.slice(1, split), h("span", { class: "muted" }, ` (${t.slice(split + 2, -1)})`));
    } else out.push(h("em", null, ...inline(t.slice(1, -1), cite)));
    last = m.index + t.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

const cells = (line) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
const isRule = (l) => /^\s*([-*_])(\s*\1){2,}\s*$/.test(l);
const isTableSep = (l) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(l);
const ITEM = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;

export function Markdown({ text, cite, class: cls = "" }) {
  const c = cite || ((id) => `[event ${id}]`);
  const lines = String(text || "").replace(/\r\n?/g, "\n").split("\n");
  const blocks = [];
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
      blocks.push(h("pre", null, h("code", null, body.join("\n"))));
      continue;
    }
    const heading = line.match(/^(#{1,6})\s+(.*?)\s*#*\s*$/);
    if (heading) {
      blocks.push(h(`h${Math.min(5, heading[1].length + 1)}`, null, ...inline(heading[2], c)));
      i += 1;
      continue;
    }
    if (isRule(line)) { blocks.push(h("hr")); i += 1; continue; }
    if (line.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const head = cells(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) { rows.push(cells(lines[i])); i += 1; }
      blocks.push(h("div", { class: "scroll" }, h("table", { class: "md-table" },
        h("thead", null, h("tr", null, head.map((x) => h("th", null, ...inline(x, c))))),
        h("tbody", null, rows.map((r) => h("tr", null, head.map((_, k) => h("td", null, ...inline(r[k] || "", c)))))))));
      continue;
    }
    if (/^\s*>/.test(line)) {
      const body = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) { body.push(lines[i].replace(/^\s*>\s?/, "")); i += 1; }
      blocks.push(h("blockquote", null, ...inline(body.join(" "), c)));
      continue;
    }
    const item = line.match(ITEM);
    if (item) {
      const ordered = /\d/.test(item[2]);
      const items = [];
      while (i < lines.length) {
        const m = lines[i].match(ITEM);
        if (!m) break;
        const depth = Math.min(3, Math.floor(m[1].replace(/\t/g, "  ").length / 2));
        let content = m[3];
        i += 1;
        while (i < lines.length && lines[i].trim() && /^\s{2,}\S/.test(lines[i]) && !ITEM.test(lines[i])) {
          content += ` ${lines[i].trim()}`;
          i += 1;
        }
        items.push(h("li", { class: depth ? `md-depth-${depth}` : undefined }, ...inline(content, c)));
      }
      blocks.push(h(ordered ? "ol" : "ul", null, items));
      continue;
    }
    const para = [];
    while (i < lines.length && lines[i].trim() && !/^\s*(```|~~~|#{1,6}\s|>|([-*+]|\d+[.)])\s)/.test(lines[i]) && !isRule(lines[i])
      && !(lines[i].includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1]))) {
      para.push(lines[i].trim());
      i += 1;
    }
    if (!para.length) { para.push(line.trim()); i += 1; }
    blocks.push(h("p", null, ...inline(para.join(" "), c)));
  }
  return h("div", { class: `md ${cls}` }, blocks);
}

// An analysis report: each cited event is a link (cite gives it), an invented one is marked.
export function Report({ text, citations, link }) {
  const unknown = new Set((citations && citations.unknown) || []);
  const runs = (citations && citations.runs) || {};
  return html`<${Markdown} class="analysis-report" text=${text} cite=${(id) => (unknown.has(id)
    ? html`<span class="eval-bad" title="No such event here">[event ${id}] (no such event)</span>`
    : link(id, runs[String(id)]))} />`;
}

export function CitationCheck({ citations, scope = "what it studied" }) {
  if (!citations || !citations.cited.length) return null;
  return citations.unknown.length
    ? html`<span class="eval-bad">${citations.unknown.length} of ${citations.cited.length} cited events do not exist in ${scope}</span>`
    : html`<span class="eval-ok">all ${citations.cited.length} cited events exist</span>`;
}
