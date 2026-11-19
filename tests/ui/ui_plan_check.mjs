// Drives the planner in Chromium: describe an experiment, follow the planner's design (the
// lab's check, its notes as text, never HTML) and open the design in New run.
// Run by tests/ui/test_ui.py, which seeds a planner "still writing" a valid design.yaml
// and passes BASE_URL and PLAN_RUN_ID.
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const base = process.env.BASE_URL;
const planRun = process.env.PLAN_RUN_ID;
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

try {
  // The seeded planner's page: its design, the lab's check, its notes.
  await page.goto(`${base}/#/runs/${planRun}`);
  await page.waitForSelector("#plan-result #plan-yaml");
  check((await page.textContent("#plan-check")).includes("Valid: 50 agents"), "Planner run: the lab's check of its design");
  check((await page.textContent("#plan-yaml")).includes("one channel for everyone"), "Planner run: the design is shown");
  check((await page.textContent("#plan-result")).includes("still working"), "Planner run: says it is live");
  check(await page.locator(".plan-notes h3", { hasText: "Why" }).count() === 1, "Planner run: its notes are rendered");
  check(await page.locator(".plan-notes script").count() === 0 && !(await page.evaluate(() => window.__owned)),
        "Planner run: a script in its notes stays text");
  check(await page.locator("#analysis-start").count() === 0, "Planner run: no analysis panel");
  check(await page.locator("#plan-revise").count() === 0, "Planner run: cannot be revised while it works");

  // Open the design in New run: as YAML, checked.
  await page.click("#plan-open");
  await page.waitForSelector("#design-yaml:visible");
  check((await page.inputValue("#design-yaml")).includes("one channel for everyone"), "New run: the planner's design is loaded as YAML");
  const valid = await page.waitForFunction(() => (document.querySelector("#design-errors .eval-ok")?.textContent || "").includes("Valid: 50 agents"),
    null, { timeout: 10000 }).then(() => true, () => false);
  check(valid, "New run: the design checks out");

  // Describe a new experiment.
  await page.goto(`${base}/#/plan`);
  await page.waitForSelector("#plan-form");
  check(await page.locator("#nav-plan").count() === 1, "Plan: in the navigation");
  check(await page.isDisabled("#plan-start"), "Plan: cannot start without a request");
  check((await page.textContent("#plan-list")).includes(planRun), "Plan: earlier plans are listed");
  await page.fill("#plan-request", "Twenty agents in two teams; compare with one team.");
  await page.selectOption("#plan-model", "mock-model");
  await page.click("#plan-start");
  await page.waitForFunction((old) => location.hash.startsWith("#/runs/") && !location.hash.endsWith(old), planRun);
  const made = await page.evaluate(() => location.hash.split("/").pop());
  const got = await page.evaluate(async (id) => (await fetch(`/api/runs/${id}/plan`)).json(), made);
  check(got.request === "Twenty agents in two teams; compare with one team.", "Plan: the planner got the request");
  await page.waitForSelector("#plan-result");
  check((await page.textContent("#plan-result")).includes("No design.yaml yet"), "Plan: the new planner's page waits for its design");

  check(errors.length === 0, `no browser errors ${errors.length ? JSON.stringify(errors) : ""}`);
} catch (err) {
  check(false, `unexpected: ${err.message}`);
} finally {
  await browser.close();
}
process.exit(failures ? 1 : 0);
