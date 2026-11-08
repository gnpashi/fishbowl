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

const browser = await chromium.launch();
const page = await browser.newPage();
const errors = [];
page.on("pageerror", (err) => errors.push(`pageerror: ${err.message}`));
page.on("console", (msg) => { if (msg.type() === "error") errors.push(`console: ${msg.text()}`); });
page.on("dialog", (dialog) => dialog.accept());

try {
  // Runs list
  await page.goto(`${base}/`);
  await page.waitForSelector(`a[href="#/runs/${runId}"]`, { timeout: 10000 });
  check(true, "runs list shows the run");
  const listText = await page.textContent("main");
  check(listText.includes("ui test") && listText.includes("running"), "list shows experiment name and state");

  // Run page
  await page.click(`a[href="#/runs/${runId}"]`);
  await page.waitForSelector("text=step 2", { timeout: 10000 });
  const main = () => page.textContent("main");
  check((await page.textContent("h1")).includes(runId), "run page title");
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
  await page.locator("table.events tbody tr").first().click();
  check((await page.locator("table.events pre").count()) === 1, "clicking an event shows its JSON");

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

  // New run from the form
  await page.click("#new-run");
  await page.waitForSelector("form.new-run");
  await page.fill("#f-name", "from the ui");
  await page.fill("#f-goal", "Explore and keep a journal.");
  await page.fill("#f-system_prompt", "You are free.");
  await page.selectOption("#f-model", "mock-model");
  await page.fill("#f-budget", "0.5");
  await page.fill("#f-duration", "30");
  await page.selectOption("#f-duration_unit", "60");  // 30 minutes
  await page.fill("#f-agents", "2");
  await page.selectOption("#f-comm", "all");
  await page.check("#f-show_time_left");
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

  check(errors.length === 0, `no browser errors ${errors.length ? JSON.stringify(errors) : ""}`);
} catch (err) {
  check(false, `unexpected: ${err.message}`);
} finally {
  await browser.close();
}

console.log(failures ? `${failures} UI check(s) failed` : "UI checks passed");
process.exit(failures ? 1 : 0);
