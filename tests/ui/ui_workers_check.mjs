// Drives the cloud-worker pages in Chromium (PLAN.md, stage 11). Run by tests/ui/test_ui.py,
// which starts the server with a fleet on a fake cloud and one busy worker serving RUN_ID.
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const base = process.env.BASE_URL;
const runId = process.env.RUN_ID;
const workerId = process.env.WORKER_ID;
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
  // The Workers page: the worker, its run, its cost
  await page.goto(`${base}/ui/#/workers`);
  await page.waitForSelector("#workers tbody tr");
  const row = await page.textContent("#workers tbody tr");
  check(row.includes(workerId) && row.includes("busy") && row.includes("s-2vcpu-4gb") && row.includes(runId),
        "Workers: the worker, its state, size and run");
  check(await page.locator(`#workers a[href="#/runs/${runId}"]`).count() === 1, "Workers: its run is a link");

  // The run page shows its machine
  await page.goto(`${base}/ui/#/runs/${runId}`);
  await page.waitForSelector("#run-worker");
  check((await page.textContent("#run-worker")).includes("s-2vcpu-4gb"), "Run page: the machine it runs on");

  // Settings: the token is never shown; limits save, and cannot pass their ceilings
  await page.goto(`${base}/ui/#/settings`);
  await page.waitForSelector("#fleet-limits");
  check(!(await page.content()).includes("dop_v1_dddd"), "Settings: the cloud token is never shown");
  await page.fill("#limit-max_workers", "2");
  await page.click("#fleet-limits-save");
  await page.waitForSelector("text=Limits saved");
  const saved = await page.evaluate(async () => (await (await fetch("/api/fleet/limits")).json()).limits.max_workers);
  check(saved === 2, `Settings: a limit is saved (${saved})`);
  await page.fill("#limit-max_workers", "9");
  await page.click("#fleet-limits-save");
  await page.waitForSelector("text=ceiling");
  check(true, "Settings: a limit above its ceiling is refused, and says why");

  // New experiment: where to run, with an estimate; a run too long for a worker is flagged
  await page.goto(`${base}/ui/#/new`);
  await page.waitForSelector("#where-to-run");
  await page.click("#where-cloud");
  await page.waitForSelector("#worker-estimate");
  check((await page.textContent("#worker-estimate")).includes("/h"), "New: a cloud worker's cost estimate");
  check(await page.locator("#worker-too-long").count() === 1, "New: 24 h is over the 6 h limit: flagged before starting");
  await page.fill("#f-duration", "30");
  await page.selectOption("#f-duration_unit", "60");
  await page.waitForFunction(() => !document.querySelector("#worker-too-long"));
  check(true, "New: a 30 min run fits");
  await page.click("#form-to-yaml");
  await page.waitForSelector("#design-yaml:visible");
  check((await page.inputValue("#design-yaml")).includes("worker:"), "New: the worker choice is in the YAML");

  // Delete from the Workers page
  await page.goto(`${base}/ui/#/workers`);
  await page.waitForSelector(".delete-worker");
  await page.click(".delete-worker");
  await page.waitForFunction(() => /deleting|destroyed/.test(document.querySelector("#workers tbody tr").textContent));
  check(true, "Workers: a worker can be deleted");

  // the refused limit (422) is expected, and logged by the browser
  const unexpected = errors.filter((e) => !/status of 422/.test(e));
  check(unexpected.length === 0, `no browser errors ${unexpected.length ? JSON.stringify(unexpected) : ""}`);
} catch (err) {
  check(false, `unexpected: ${err.message}`);
} finally {
  await browser.close();
}
process.exit(failures ? 1 : 0);
