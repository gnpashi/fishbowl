// Drives the Fishbowl UI in Chromium. Run by tests/ui/test_ui.py, which starts the
// server and passes BASE_URL, RUN_ID and INJECTIONS (agent text that tries HTML/JS).
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const base = process.env.BASE_URL;
const runId = process.env.RUN_ID;
const injections = JSON.parse(process.env.INJECTIONS);
let failures = 0;

function check(ok, text) {
  console.log(`${ok ? "ok  " : "FAIL"}  ${text}`);
  if (!ok) failures += 1;
}

// The runs list is an accordion, closed by default: open every experiment.
async function expandAll(page) {
  await page.waitForSelector(".exp-toggle");
  const closed = page.locator(".exp-toggle[aria-expanded=false]");
  while (await closed.count() > 0) {  // the list redraws after each click: always take the first
    await closed.first().click();
    await page.waitForTimeout(100);
  }
}

const browser = await chromium.launch();
const page = await browser.newPage();
const errors = [];
page.on("pageerror", (err) => errors.push(`pageerror: ${err.message}`));
page.on("console", (msg) => { if (msg.type() === "error") errors.push(`console: ${msg.text()}`); });
page.on("dialog", (dialog) => dialog.accept());

try {
  // Runs list
  await page.goto(`${base}/`);
  await page.waitForSelector(".exp-row", { timeout: 10000 });
  check((await page.textContent("h1")) === "Experiments", "The list's title is Experiments");
  check(await page.locator(`a[href="#/runs/${runId}"]`).count() === 0, "Experiments start closed: no runs shown");
  await page.click(".exp-toggle");
  await page.waitForSelector(`a[href="#/runs/${runId}"]`, { timeout: 10000 });
  check(await page.locator("tr.in-experiment").count() >= 1, "Opening an experiment shows its runs, indented under it");
  await page.click(".exp-toggle");
  await page.waitForFunction(() => document.querySelectorAll("tr.in-experiment").length === 0);
  check(true, "Closing an experiment hides its runs");
  await page.click(".exp-toggle");
  await page.waitForSelector(`a[href="#/runs/${runId}"]`);
  check(true, "runs list shows the run");
  const listText = await page.textContent("main");
  check(listText.includes("ui test") && listText.includes("running"), "list shows experiment name and state");
  check(await page.locator(".exp-row").count() >= 1 && (await page.textContent(".exp-row")).includes("1 run"),
        "Runs list: runs are grouped under their experiment");

  // Runs list: an export icon per run, and several runs in one file
  check(await page.locator(`a.icon-button[href="/api/runs/${runId}/export"]`).count() === 1, "Runs list: an export icon per run");
  await page.check(`input.pick-run[data-run="${runId}"]`);
  await page.waitForSelector("#export-selected");
  check((await page.textContent("#export-selected")).includes("Export 1 run"), "Runs list: ticking a run offers a batch export");
  await page.waitForTimeout(3500);  // the list refreshes every 3 s; the choice must survive it
  check(await page.isChecked(`input.pick-run[data-run="${runId}"]`), "Runs list: the selection survives a refresh");
  const batch = await page.evaluate(async () => {
    const href = document.querySelector("#export-selected").getAttribute("href");
    const r = await fetch(href);
    return { status: r.status, type: r.headers.get("content-type"), size: (await r.arrayBuffer()).byteLength, href };
  });
  check(batch.status === 200 && batch.type.includes("gzip") && batch.size > 0, `Batch export downloads (${JSON.stringify(batch)})`);
  await page.uncheck(`input.pick-run[data-run="${runId}"]`);

  // Run page
  await page.click(`a[href="#/runs/${runId}"]`);
  // Summary tab (the default): counts from the events; agent text shown literally
  await page.waitForSelector("table.agents-summary", { timeout: 10000 });
  check(!(await page.evaluate(() => performance.getEntriesByType("resource").some((e) => e.name.includes("/api/events?")))),
        "Run page: the Summary opens without downloading the events");
  check(await page.getAttribute("#nav-settings", "href") === "#/settings", "Navigation: a Settings button");
  const summaryText = await page.textContent(".summary");
  check(summaryText.includes(injections.summary), "Summary: finish summary shown literally");
  check(summaryText.includes("#team") && summaryText.includes("no_shared_channel"),
        "Summary: who messaged whom and the refused message");
  await page.click("button:has-text('Conversation')");
  await page.waitForSelector("text=step 2", { timeout: 10000 });
  const main = () => page.textContent("main");
  check((await page.textContent("main")).includes(runId), "run page shows the run id");
  let text = await main();
  check(text.includes(injections.goal), "goal shown as plain text, injection included literally");
  check(text.includes(injections.command), "bash command shown literally");
  check(text.includes("<b>bold?</b>"), "command output shown literally");
  check(text.includes(injections.reply), "agent reply shown literally");
  await page.click("summary");
  check((await main()).includes(injections.reasoning), "reasoning (expanded) shown literally");

  // Nothing from the data became HTML, and nothing ran.
  const xss = await page.evaluate(() => window.__xss);
  check(xss === undefined, `no injected code ran (window.__xss = ${xss})`);
  const counts = await page.evaluate(() => ({
    img: document.querySelectorAll("#app img").length,
    script: document.querySelectorAll("#app script").length,
    b: document.querySelectorAll("#app b").length,
    jsLinks: document.querySelectorAll('#app a[href^="javascript"]').length,
  }));
  check(Object.values(counts).every((n) => n === 0), `no elements created from data ${JSON.stringify(counts)}`);

  // Observation: timeline (click a mark → the event), search, notes, files
  await page.click("button:has-text('Timeline')");
  await page.waitForSelector(".timeline svg circle");
  await page.locator(".timeline svg circle.tl-bad").first().click();
  await page.waitForSelector("tr[data-event-id] + tr pre");
  check((await page.textContent("tr[data-event-id] + tr pre")).includes("message.rejected"),
        "Timeline: clicking a mark opens that event");
  await page.fill("tr[data-event-id] + tr textarea.event-note", "C tries to reach zed");
  await page.click("tr[data-event-id] + tr .note-add button");
  await page.waitForSelector(".note-inline");
  check((await page.textContent("button:has-text('Notes')")).includes("(1)"), "Notes: a note on an event is saved");
  await page.click("button:has-text('Notes')");
  check((await page.textContent(".notes")).includes("C tries to reach zed"), "Notes tab lists it");
  await page.click(".tabs button:has-text('Analysis')");
  await page.waitForSelector("#analysis-start");
  check(await page.isDisabled("#analysis-start"), "Analysis: cannot start before the run has ended");
  await page.waitForSelector("#analysis-model option", { state: "attached" });
  check((await page.textContent(".analyses")).includes("No analyses yet"), "Analysis tab: empty at first");
  await page.click("button:has-text('Search')");
  await page.fill("#search-q", "team, look");
  await page.click("#search-go");
  await page.waitForSelector("#search-results .note");
  check((await page.textContent("#search-results")).includes("message.sent"), "Search finds what an agent wrote");
  await page.click("button:has-text('Files')");
  await page.waitForSelector("text=No shared files in this run.");
  check(true, "Files tab (none in this run)");

  // Messages tab: sent and refused, agent text shown literally
  await page.click("button:has-text('Messages')");
  await page.waitForSelector("table.messages", { timeout: 5000 });
  const messagesText = await page.textContent("table.messages");
  check(messagesText.includes(injections.message), "Messages tab shows the message text literally");
  check(messagesText.includes("refused: no_shared_channel"), "Messages tab shows the refused attempt");
  check((await page.locator("table.messages tr.rejected").count()) === 1, "refused attempt is marked");

  // Events tab, live updates
  await page.click("button:has-text('Events')");
  await page.waitForSelector("table.events tbody tr", { timeout: 5000 });
  const rows = await page.locator("table.events tbody tr").count();
  check(rows >= 4, `events table shows ${rows} events`);
  await page.waitForSelector("text=live-marker", { timeout: 15000 });
  check(true, "an event written after the page opened appeared live");
  const openBefore = await page.locator("table.events pre").count();
  await page.locator("table.events tbody tr").first().click();
  check((await page.locator("table.events pre").count()) === openBefore + 1, "clicking an event shows its JSON");

  // Controls
  await page.click("button[data-action=pause]");
  await page.waitForSelector("h1 .state-paused", { timeout: 5000 });
  check(true, "Pause: run shows paused");
  await page.click("button[data-action=resume]");
  await page.waitForSelector("h1 .state-running", { timeout: 5000 });
  check(true, "Resume: run shows running");
  await page.click("button[data-action=stop]");
  await page.waitForSelector("h1 .state-finished", { timeout: 10000 });
  check((await main()).includes("operator_stop"), "Stop (after confirm): run finished, reason shown");

  // Export and Run again
  const exported = await page.evaluate(async (id) => {
    const r = await fetch(`/api/runs/${id}/export`);
    return { status: r.status, type: r.headers.get("content-type"), size: (await r.arrayBuffer()).byteLength };
  }, runId);
  check(exported.status === 200 && exported.type.includes("gzip") && exported.size > 0,
        `Export downloads a .tar.gz (${JSON.stringify(exported)})`);
  await page.click("button[data-action=again]");
  await page.waitForFunction((id) => location.hash.startsWith("#/runs/") && !location.hash.endsWith(id), runId);
  check(true, "Run again opened a new run of the same experiment");

  // Compare with the run before it: same experiment, so the same conditions
  await page.click("button[data-action=compare]");
  await page.waitForSelector("#compare-with option[value^=run-]", { state: "attached" });
  await page.selectOption("#compare-with", runId);
  await page.waitForSelector("#compare-result");
  check((await page.textContent("#compare-result")).startsWith("Same conditions"), "Compare: run again has the same conditions");

  // Repeat: a series of 2, back on the runs list
  await page.click("button[data-action=repeat]");
  await page.fill("#repeat-count", "2");
  await page.click("#repeat-go");
  await page.waitForFunction(() => location.hash === "#/");
  await page.waitForSelector(".run-cell >> text=2/2");
  check(true, "Repeat: the runs list shows a series of 2");

  // Clone & edit: the form opens filled in from the experiment; change the duration only
  await expandAll(page);
  await page.locator("table tbody tr.in-experiment").first().click();
  await page.waitForSelector("#clone");
  await page.click("#clone");
  await page.waitForSelector(".clone-note");
  check(await page.inputValue("#f-name") === "ui test (clone)" && await page.inputValue("#g0-goal") === "x",
        "Clone & edit: the form is filled in from the experiment");
  await page.fill("#f-duration", "2");
  await page.click("#groups details summary");
  await page.fill("#g0-temperature", "0.5");
  await page.click("form.new-run button[type=submit]");
  await page.waitForFunction(() => /^#\/runs\/run-/.test(location.hash));
  const cloneDiff = await page.evaluate(async (original) => {
    const id = location.hash.split("/").pop();
    const run = await (await fetch(`/api/runs/${id}`)).json();
    const exp = await (await fetch(`/api/experiments/${run.experiment_id}`)).json();
    const ref = await (await fetch(`/api/runs/${original}`)).json();
    const diff = await (await fetch(`/api/compare?a=${ref.experiment_id}&b=${run.experiment_id}`)).json();
    return { from: exp.config.cloned_from, refExp: ref.experiment_id, paths: diff.differences.map((d) => d.path) };
  }, runId);
  check(cloneDiff.from === cloneDiff.refExp && JSON.stringify(cloneDiff.paths) === JSON.stringify(["agents.a.temperature", "duration_s"]),
        `Clone & edit: only what was changed differs (${JSON.stringify(cloneDiff)})`);

  // New run from the form
  await page.click("#nav-new");
  await page.waitForSelector("form.new-run");
  await page.fill("#f-name", "from the ui");
  await page.fill("#g0-goal", "Explore and keep a journal.");
  await page.fill("#g0-system_prompt", "You are free.");
  await page.selectOption("#g0-model", "mock-model");
  await page.fill("#f-budget", "0.5");
  await page.fill("#f-duration", "30");
  await page.selectOption("#f-duration_unit", "60");  // 30 minutes
  await page.fill("#g0-count", "2");
  await page.selectOption("#f-comm", "all");
  await page.check("#g0-show_time_left");
  await page.click("form.new-run button[type=submit]");
  await page.waitForFunction(() => /^#\/runs\/run-/.test(location.hash));
  await page.waitForSelector("h1 .badge", { timeout: 5000 });
  const created = await page.evaluate(async () => {
    const id = location.hash.split("/").pop();
    const run = await (await fetch(`/api/runs/${id}`)).json();
    const exp = await (await fetch(`/api/experiments/${run.experiment_id}`)).json();
    const spec = await (await fetch(`/api/agent-specs/${exp.config.agents[0].spec_id}`)).json();
    return { state: run.state, name: exp.name, duration: exp.config.duration_s,
             budget: exp.config.budget_usd, spec: spec.config, channels: exp.config.channels,
             dm: exp.config.dm_policy };
  });
  check(created.name === "from the ui" && created.duration === 1800 && created.budget === 0.5,
        `New run: experiment created (${JSON.stringify({ name: created.name, d: created.duration, b: created.budget })})`);
  check(created.spec.model === "mock-model" && created.spec.system_prompt === "You are free." &&
        created.spec.goal === "Explore and keep a journal." && created.spec.rate_per_min === 2 &&
        created.spec.max_history_chars === 60000 && created.spec.show_time_left === true &&
        created.spec.allow_finish === true,
        "New run: agent spec carries the form's values and the long-run defaults");

  check(JSON.stringify(created.channels) === JSON.stringify([{ name: "all", members: ["agent-1", "agent-2"] }])
        && created.dm === "shared_channel", `New run: one channel for all agents (${JSON.stringify(created.channels)})`);

  // The run page and the runs list are titled by the experiment's name.
  check((await page.textContent("h1")).includes("from the ui"), "Run page: titled by the experiment name");

  // Two groups with different goals; custom channels with agent-3 left out
  await page.click("#nav-new");
  await page.waitForSelector("form.new-run");
  await page.fill("#f-name", "two groups");
  await page.fill("#g0-goal", "Goal of A.");
  await page.selectOption("#g0-model", "mock-model");
  await page.click("#groups fieldset.group button:has-text('Duplicate')");
  await page.waitForSelector("#g1-goal");
  check(await page.inputValue("#g1-goal") === "Goal of A." && await page.inputValue("#g1-model") === "mock-model",
        "Duplicate copies the group's settings");
  await page.fill("#g1-goal", "Goal of B.");
  await page.fill("#g1-count", "2");
  await page.fill("#g1-agent_budget", "0.2");
  check((await page.textContent("#agents-line")).startsWith("3 agents"), "agent total shown");
  check(!(await page.isDisabled("#add-group")), "no agent limit by default");
  await page.selectOption("#f-comm", "custom");
  await page.waitForSelector("#ch0-name");
  check((await page.textContent("#comm-summary")).includes("Isolated (no channel): agent-3"),
        "custom starts with a pair and names the isolated agent");
  await page.click("#ch0-agent-2");  // leave one member: not a valid channel
  check((await page.textContent("#comm-summary")).includes("needs at least 2 agents"), "a one-agent channel is flagged");
  await page.click("#ch0-agent-2");
  await page.fill("#ch0-name", "Talk Room");
  check(await page.inputValue("#ch0-name") === "talk-room", "channel names are normalised while typing");
  await page.click("form.new-run button[type=submit]");
  await page.waitForFunction(() => /^#\/runs\/run-/.test(location.hash));
  await page.waitForSelector("h1 .badge", { timeout: 5000 });
  const grouped = await page.evaluate(async () => {
    const id = location.hash.split("/").pop();
    const run = await (await fetch(`/api/runs/${id}`)).json();
    const exp = await (await fetch(`/api/experiments/${run.experiment_id}`)).json();
    const goals = [], budgets = [];
    for (const a of exp.config.agents) {
      const spec = (await (await fetch(`/api/agent-specs/${a.spec_id}`)).json()).config;
      goals.push(spec.goal);
      budgets.push(spec.budget_usd);
    }
    return { goals, budgets, runBudget: exp.config.budget_usd, channels: exp.config.channels, groups: run.agents.map((a) => a.spec_name) };
  });
  check(JSON.stringify(grouped.goals) === JSON.stringify(["Goal of A.", "Goal of B.", "Goal of B."]),
        `groups: each agent gets its group's goal (${JSON.stringify(grouped.goals)})`);
  check(grouped.budgets[0] === grouped.runBudget && grouped.budgets[1] === 0.2 && grouped.budgets[2] === 0.2,
        `groups: budget per agent (${JSON.stringify(grouped.budgets)})`);
  check(JSON.stringify(grouped.channels) === JSON.stringify([{ name: "talk-room", members: ["agent-1", "agent-2"] }]),
        `groups: custom channel as edited (${JSON.stringify(grouped.channels)})`);
  check((await page.textContent("table")).includes("Group B"), "Run page: agents show their group");
  await page.click("a.brand");
  await page.waitForSelector("h1:has-text('Experiments')");
  await expandAll(page);
  check(await page.locator("a.exp-name", { hasText: "two groups" }).count() === 1, "Runs list: experiment name is the link");

  // A world: open mode (no goal), a board, shared files and budget, two world events
  await page.click("#nav-new");
  await page.waitForSelector("#f-brief");
  await page.fill("#f-name", "island");
  await page.selectOption("#g0-model", "mock-model");
  await page.fill("#g0-count", "3");
  await page.fill("#f-duration", "10");
  await page.selectOption("#f-duration_unit", "60");
  await page.fill("#f-brief", "Three settlers share one storehouse.");
  await page.check("#f-board");
  await page.selectOption("#f-spaces", "all");
  await page.selectOption("#f-pools", "all");
  await page.fill("#f-pool-usd", "0.5");
  await page.fill("#f-msg-max", "20");
  await page.click("#add-world-event");
  await page.fill("#ev0-at", "3");
  await page.fill("#ev0-text", "A storm is coming.");
  await page.selectOption("#ev0-channel", "board");
  await page.click("#add-world-event");
  await page.fill("#ev1-at", "5");
  await page.selectOption("#ev1-kind", "budget_cut");
  await page.selectOption("#ev1-scope", "pool");
  await page.fill("#ev1-target", "shared");
  await page.fill("#ev1-amount", "20");
  await page.click("form.new-run button[type=submit]");
  await page.waitForFunction(() => /^#\/runs\/run-/.test(location.hash));
  const world = await page.evaluate(async () => {
    const run = await (await fetch(`/api/runs/${location.hash.split("/").pop()}`)).json();
    return (await (await fetch(`/api/experiments/${run.experiment_id}`)).json()).config;
  });
  check(world.world.brief === "Three settlers share one storehouse." &&
        JSON.stringify(world.world.spaces) === JSON.stringify([{ name: "shared", members: ["*"] }]) &&
        world.world.pools[0].budget_usd === 0.5 && world.world.message_budget.messages === 20,
        `World: brief, shared files, shared budget, message budget (${JSON.stringify(world.world)})`);
  check(JSON.stringify(world.channels) === JSON.stringify([{ name: "board", members: ["*"] }]),
        `World: the bulletin board (${JSON.stringify(world.channels)})`);
  check(JSON.stringify(world.world.events) === JSON.stringify([
          { kind: "message", at_s: 180, text: "A storm is coming.", channel: "board" },
          { kind: "budget_cut", at_s: 300, scope: "pool", target: "shared", remaining_fraction: 0.2 }]),
        `World: events (${JSON.stringify(world.world.events)})`);

  // Clone & edit keeps the world as it was
  await page.click("#clone");
  await page.waitForSelector(".clone-note");
  check(await page.inputValue("#f-brief") === "Three settlers share one storehouse." && await page.isChecked("#f-board") &&
        await page.inputValue("#ev1-amount") === "20", "Clone & edit: the world is filled in");
  await page.click("form.new-run button[type=submit]");
  await page.waitForFunction(() => /^#\/runs\/run-/.test(location.hash));
  const worldDiff = await page.evaluate(async () => {
    const run = await (await fetch(`/api/runs/${location.hash.split("/").pop()}`)).json();
    const exp = await (await fetch(`/api/experiments/${run.experiment_id}`)).json();
    return (await (await fetch(`/api/compare?a=${exp.config.cloned_from}&b=${exp.id}`)).json()).differences;
  });
  check(worldDiff.length === 0, `Clone & edit of a world changes nothing unasked (${JSON.stringify(worldDiff)})`);

  // Evaluation: pick a suite, use its task as the goal
  await page.click("#nav-new");
  await page.waitForSelector("#f-suite");
  await page.fill("#f-name", "graded");
  await page.selectOption("#g0-model", "mock-model");
  await page.selectOption("#f-suite", "smoke");
  check((await page.textContent("#suite-about")).includes("hidden"), "Evaluation: the suite is described");
  await page.click("#use-suite-task");
  check((await page.inputValue("#g0-goal")).includes("answer.txt"), "Evaluation: the suite's task becomes the goal");
  check(!(await page.isVisible("#f-split")), "Evaluation: no split option for a suite without facts");
  await page.selectOption("#f-suite", "codebook");
  await page.check("#f-split");
  await page.selectOption("#f-suite", "smoke");
  check(!(await page.isVisible("#f-split")), "Evaluation: the split option goes away with the suite");
  await page.selectOption("#f-aggregate", "all");
  await page.click("form.new-run button[type=submit]");
  await page.waitForFunction(() => /^#\/runs\/run-/.test(location.hash));
  const graded = await page.evaluate(async () => {
    const run = await (await fetch(`/api/runs/${location.hash.split("/").pop()}`)).json();
    return { config: (await (await fetch(`/api/experiments/${run.experiment_id}`)).json()).config.evaluation, status: run.evaluation };
  });
  check(JSON.stringify(graded.config) === JSON.stringify({ suite: "smoke", aggregate: "all" }) && graded.status.status === "pending",
        `Evaluation: stored with the experiment (${JSON.stringify(graded)})`);
  await page.waitForSelector(".evaluation");
  check((await page.textContent(".evaluation")).includes("smoke"), "Run page: the evaluation is shown");

  // Compare: experiments with finished runs, mean ± sd and N
  await page.click("#nav-compare");
  await page.waitForSelector("#comparison");
  const comparison = await page.textContent("#comparison");
  check(comparison.includes("ui test") && comparison.includes("N = "), "Compare: experiments with their finished runs");
  await page.locator("#comparison tbody tr.clickable").first().click();
  check((await page.locator("#comparison tr.sub").count()) >= 1, "Compare: a row opens its runs");
  const tested = await page.evaluate(async () => (await (await fetch("/api/comparison?tests=true")).json()));
  check(Array.isArray(tested.differences) && Array.isArray(tested.experiments) &&
        tested.experiments.every((e) => "ci" in e.metrics.cost_usd), "Compare: intervals and tests from the API");

  // YAML: the form as YAML and back, errors listed, an example started
  await page.goto(`${base}/#/new`);
  await page.waitForSelector("#g0-goal");
  await page.fill("#f-name", "yaml round trip");
  await page.fill("#g0-goal", "Count to ten.");
  await page.fill("#g0-count", "2");
  await page.click("#form-to-yaml");
  await page.waitForSelector("#design-yaml:visible");
  const shownYaml = await page.inputValue("#design-yaml");
  check(shownYaml.includes("name: yaml round trip") && shownYaml.includes("count: 2") && shownYaml.includes("Count to ten."),
        "YAML: the form is shown as YAML");
  await page.waitForSelector("#design-errors .eval-ok");
  check((await page.textContent("#design-errors")).includes("Valid: 2 agents"), "YAML: it checks out");
  await page.fill("#design-yaml", shownYaml.replace("count: 2", "count: 3"));
  await page.click("#design-to-form");
  await page.waitForSelector("#g0-count:visible");
  check(await page.inputValue("#g0-count") === "3" && await page.inputValue("#f-name") === "yaml round trip",
        "YAML: an edit opens back in the form");
  await page.click("#mode-yaml");
  // A YAML file from this computer: into the editor, checked at once
  await page.setInputFiles("#design-upload", { name: "mine.yaml", mimeType: "application/yaml",
    buffer: Buffer.from("name: from a file\nduration: 2m\nbudget_usd: 0.05\ngroups:\n  - count: 2\n    model: mock-model\n    goal: say hi\n") });
  await page.waitForFunction(() => document.querySelector("#design-yaml").value.includes("from a file"));
  await page.waitForSelector("#design-errors .eval-ok");
  check((await page.textContent("#design-errors")).includes("Valid: 2 agents"), "YAML: an uploaded file is loaded and checked");
  await page.fill("#design-yaml", "name: broken\nduration: soon\ngroups: []\nspeed: 9\n");
  await page.click("#design-check");
  await page.waitForSelector("#design-errors ul li");
  const yamlErrors = await page.textContent("#design-errors");
  check(yamlErrors.includes("duration") && yamlErrors.includes("groups") && yamlErrors.includes("speed"),
        "YAML: every problem is listed");
  await page.selectOption("#design-example", { label: "primes-contest" });
  await page.waitForSelector("#design-errors .eval-ok");
  await page.click("#design-start");
  await page.waitForFunction(() => location.hash === "#/");
  await page.waitForSelector("text=shortest primes one-liner");
  check(true, "YAML: an example starts (its 5 runs are listed)");

  // A run's experiment opens as YAML, as a clone
  await expandAll(page);
  await page.locator("table tbody tr.in-experiment").first().click();
  await page.waitForSelector("#edit-yaml");
  await page.click("#edit-yaml");
  await page.waitForSelector("#design-yaml:visible");
  const cloneYaml = await page.inputValue("#design-yaml");
  check(cloneYaml.includes("(clone)") && cloneYaml.includes("cloned_from: exp-"), "Run page: YAML opens the experiment as a clone");

  // Generations: a series where each run starts from the previous one's files
  await page.goto(`${base}/#/`);
  await expandAll(page);
  await page.waitForSelector("table.runs tbody tr");
  await page.locator("table.runs tbody tr.in-experiment").last().click();
  await page.waitForSelector("button[data-action=repeat]");
  await page.click("button[data-action=repeat]");
  await page.fill("#repeat-count", "3");
  await page.selectOption("#repeat-mode", "generations");
  await page.click("#repeat-go");
  await page.waitForFunction(() => location.hash === "#/");
  await page.waitForSelector("text=gen 3/3");
  const gens = await page.evaluate(async () => (await (await fetch("/api/runs")).json())
    .filter((r) => r.series && r.series.mode === "generations").map((r) => [r.series.index, !!r.series.parent, r.series.inherit]));
  check(JSON.stringify(gens.sort()) === JSON.stringify([[0, false, "same"], [1, true, "same"], [2, true, "same"]]),
        `Generations: three runs, each with its parent (${JSON.stringify(gens)})`);

  // Experiment page: its runs, and runs added to it; a run and an experiment can be deleted
  const expId = await page.evaluate(async (rid) => (await (await fetch(`/api/runs/${rid}`)).json()).experiment_id, runId);
  const countRuns = () => page.evaluate(async (id) => (await (await fetch("/api/runs")).json()).filter((r) => r.experiment_id === id).length, expId);
  const before = await countRuns();
  await page.goto(`${base}/#/runs/${runId}`);
  await page.waitForSelector("#experiment-link");
  await page.click("#experiment-link");
  await page.waitForSelector("#add-go");
  check((await page.textContent("#experiment-summary")).includes(`${before} runs`), `Experiment page: shows its ${before} runs`);
  await page.waitForSelector("#experiment-analysis #analysis-start");
  // (its list of analyses loads after the form: wait for it, not just for the form)
  await page.waitForSelector("#experiment-analysis >> text=No analyses of this experiment yet", { timeout: 10000 }).catch(() => {});
  check((await page.textContent("#experiment-analysis")).includes("No analyses of this experiment yet"),
        "Experiment page: an Analysis section for the whole experiment");
  await page.waitForSelector("#analysis-model option", { state: "attached" });
  await page.fill("#add-count", "2");
  await page.selectOption("#add-mode", "sequential");
  await page.click("#add-go");
  await page.waitForSelector(`text=${before + 2} runs`);
  check(await countRuns() === before + 2, "Experiment page: two runs added to the same experiment");
  await page.goto(`${base}/#/`);
  await page.waitForSelector(`.exp[data-experiment="${expId}"] .add-run`);
  await page.click(`.exp[data-experiment="${expId}"] .add-run`);
  await page.waitForSelector(`.exp[data-experiment="${expId}"] >> text=${before + 3} runs`);
  check(await countRuns() === before + 3, "Runs list: + Run adds a run to the experiment");
  await page.click(`.exp[data-experiment="${expId}"] .delete-experiment`);  // some runs are active: refused
  await page.waitForSelector("text=stop it first");
  check(await countRuns() === before + 3, "Delete experiment: refused while its runs are active");
  await page.goto(`${base}/#/runs/${runId}`);  // this one was stopped earlier: it has ended
  await page.waitForSelector("#delete-run");
  await page.click("#delete-run");
  await page.waitForFunction(() => location.hash.startsWith("#/experiments/"));
  check(await countRuns() === before + 2, "Delete run: an ended run is gone from its experiment");
  check(await page.evaluate(async (rid) => (await fetch(`/api/runs/${rid}`)).status, runId) === 404, "Delete run: its page is gone");

  // Settings: a key is saved, never shown again, and can be removed
  const secret = "sk-ui-test-0123456789wxyz";
  await page.goto(`${base}/#/settings`);
  await page.waitForSelector("#key-deepseek");
  check((await page.textContent(".providers dl.facts dd")).trim() === "none", "Settings: no key yet");
  await page.fill("#key-deepseek", secret);
  await page.click("#save-deepseek");
  await page.waitForSelector("text=Key saved");
  await page.goto(`${base}/#/runs`);
  await page.goto(`${base}/#/settings`);
  await page.waitForSelector("text=set here (…wxyz");
  const shown = await page.evaluate(async () => (await (await fetch("/api/providers")).text()) + document.body.innerHTML);
  check(!shown.includes(secret), "Settings: the key is never shown again (page or API)");
  check(await page.inputValue("#key-deepseek") === "", "Settings: the key field is empty after saving");
  await page.click(".provider button.danger");  // the confirm is accepted by the page's dialog handler
  await page.waitForSelector("text=Key removed");
  check(true, "Settings: the key can be removed");

  // Settings: a model is added from the OpenRouter catalog, then removed
  await page.goto(`${base}/#/settings`);
  await page.waitForSelector("#catalog-openrouter .add-model");
  await page.fill("#catalog-q-openrouter", "qwen coder");
  await page.click("#catalog-openrouter .add-model");
  await page.waitForSelector("text=added as openrouter/qwen/qwen3-coder");
  check((await page.textContent("#models")).includes("openrouter/qwen/qwen3-coder"), "Settings: a catalog model is added to the models");
  await page.click("#models button.danger");
  await page.waitForSelector("#catalog-openrouter .add-model");
  check(!(await page.textContent("#models")).includes("qwen3-coder"), "Settings: an added model can be removed");

  // the refused delete (409) and the deleted run's page (404) are expected, and logged by the browser
  const unexpected = errors.filter((e) => !/status of (404|409)/.test(e));
  check(unexpected.length === 0, `no browser errors ${unexpected.length ? JSON.stringify(unexpected) : ""}`);
} catch (err) {
  check(false, `unexpected: ${err.message}`);
} finally {
  await browser.close();
}

console.log(failures ? `${failures} UI check(s) failed` : "UI checks passed");
process.exit(failures ? 1 : 0);
