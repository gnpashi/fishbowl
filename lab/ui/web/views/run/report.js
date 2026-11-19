// An analysis run's report, live while the agent writes it; and, on a studied run, its
// analyses (start one, read them).
import { html, useEffect } from "../../lib/html.js";
import { useApi } from "../../lib/api.js";
import { ended } from "../../lib/format.js";
import { AnalysisPanel } from "../../components/analysis.js";
import { CitationCheck, Report } from "../../components/markdown.js";
import { Card, Empty, ErrorBox, Loading } from "../../components/ui.js";

export function ReportTab({ run }) {
  const over = ended(run);
  const got = useApi(`/api/runs/${run.id}/report`, { interval: over ? 0 : 4000 });
  const data = got.data;
  // The run ended: one more read, for the final version.
  useEffect(() => { if (over) got.reload(); }, [over]);
  if (got.error) return html`<${ErrorBox} error=${`Cannot load the report: ${got.error.message}`} />`;
  if (!data) return html`<${Loading} />`;
  const study = data.of ? html`<a href=${`#/runs/${data.of}`}>${data.of}</a>`
    : data.of_experiment ? html`<a href=${`#/experiments/${data.of_experiment}`}>the whole experiment</a>` : "…";
  return html`<${Card} class="report-tab" id="report-tab">
    <p class="muted">Analysis of ${study}${data.question ? ` · question: ${data.question}` : ""}${data.live
      ? " · the agent is still working: this updates every few seconds" : " · final report"}</p>
    <p><${CitationCheck} citations=${data.citations} /></p>
    ${data.report ? html`
      <${Report} text=${data.report} citations=${data.citations} link=${(id, studied) => html`<a class="cite"
        href=${studied ? `#/runs/${studied}` : "#"} title=${studied ? `Event ${id} of ${studied}: open the run, then Events` : ""}>[event ${id}]</a>`} />
      <p class="muted small top-gap"><a href=${`/api/runs/${run.id}/report.md`} target="_blank">Open as plain Markdown</a> (select all and copy to keep it).</p>`
      : html`<${Empty}>${data.live ? "Nothing written yet: the agent writes report.md while it works." : "The agent did not write report.md."}</${Empty}>`}
  </${Card}>`;
}

export function RunAnalysisTab({ run, showEvent }) {
  if (run.analysis_of) {
    return html`<div class="card"><p>This run is an analysis of <a href=${`#/runs/${run.analysis_of}`}>${run.analysis_of}</a>. Its report is shown there.</p></div>`;
  }
  if (run.analysis_of_experiment) {
    return html`<div class="card"><p>This run is an analysis of a whole experiment.
      <a href=${`#/experiments/${run.analysis_of_experiment}`}>Its report is shown there</a>.</p></div>`;
  }
  return html`<${AnalysisPanel} listPath=${`/api/runs/${run.id}/analyses`} startPath=${`/api/runs/${run.id}/analyses`}
    canStart=${ended(run) && (!run.evaluation || run.evaluation.status === "done")}
    notReady=${ended(run) ? "Once the run's evaluation is done." : "Once the run has ended."} defaults=${{ budget: Math.min(1, 0.10 + 0.01 * run.agents.length).toFixed(2), minutes: "15" }} scope="this run"
    intro="An analysis agent gets a copy of this run's export (events, files, snapshot, and what each agent was told) in a sandbox of its own, after the run has ended, so the run's agents never see it. It must check its claims with code and cite events as [event N]; the lab checks that each cited event exists, not that the claim is right. Its cost is a run of its own, not this run's."
    linkFor=${(id) => html`<a href="#" class="cite" onClick=${(e) => { e.preventDefault(); showEvent(id); }}>[event ${id}]</a>`} />`;
}
