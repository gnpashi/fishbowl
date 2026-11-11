// Fishbowl's UI: one page, hash routes, every view a Preact component that only calls the
// Admin API (lab/admin). Agent-written text is only ever text (Preact escapes it).
import { html, render } from "./lib/html.js";
import { useRoute } from "./lib/router.js";
import { Shell } from "./components/shell.js";
import { Empty, PageHead } from "./components/ui.js";
import { ExperimentsView } from "./views/experiments.js";
import { ExperimentView } from "./views/experiment.js";
import { RunView } from "./views/run/index.js";

const VIEWS = {
  experiments: ExperimentsView,
  experiment: ExperimentView,
  run: RunView,
};

function NotYet({ route }) {
  return html`<${PageHead} title="Not built yet" back=${["#/", "Experiments"]} />
    <div class="card"><${Empty} action=${html`<a class="button" href=${`/ui/${route.hash}`}>Open it in the classic UI</a>`}>
      This page is still being rebuilt.</${Empty}></div>`;
}

function App() {
  const route = useRoute();
  const View = VIEWS[route.name] || NotYet;
  return html`<${Shell} route=${route}><${View} key=${route.hash} route=${route} /></${Shell}>`;
}

render(html`<${App} />`, document.getElementById("root"));
