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

  check(errors.length === 0, `no browser errors ${errors.length ? JSON.stringify(errors) : ""}`);
} catch (err) {
  check(false, `unexpected: ${err.message}`);
} finally {
  await browser.close();
}

console.log(failures ? `${failures} UI check(s) failed` : "UI checks passed");
process.exit(failures ? 1 : 0);
