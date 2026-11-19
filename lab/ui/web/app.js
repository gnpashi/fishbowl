// Fishbowl's UI: one page, hash routes, every view a Preact component that only calls the
// Admin API (lab/admin). Agent-written text is only ever text (Preact escapes it).
import { html, render } from "./lib/html.js";
import { useRoute } from "./lib/router.js";
import { Shell } from "./components/shell.js";
import { Empty, PageHead } from "./components/ui.js";
import { ExperimentsView } from "./views/experiments.js";
import { ExperimentView } from "./views/experiment.js";
import { RunView } from "./views/run/index.js";
import { NewView } from "./views/new/index.js";
import { PlanView } from "./views/plan.js";
import { CompareView } from "./views/compare.js";
import { SettingsView } from "./views/settings.js";
import { WorkersView } from "./views/workers.js";

const VIEWS = {
  experiments: ExperimentsView,
  experiment: ExperimentView,
  run: RunView,
  compare: CompareView,
  new: NewView,
  plan: PlanView,
  settings: SettingsView,
  workers: WorkersView,
};

function NotFound() {
  return html`<${PageHead} title="Not found" back=${["#/", "Experiments"]} />
    <div class="card"><${Empty}>No page at this address.</${Empty}></div>`;
}

function App() {
  const route = useRoute();
  const View = VIEWS[route.name] || NotFound;
  return html`<${Shell} route=${route}><${View} key=${route.hash} route=${route} /></${Shell}>`;
}

render(html`<${App} />`, document.getElementById("root"));
