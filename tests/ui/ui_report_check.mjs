// Drives the analysis run's page in Chromium: its report, rendered, never as HTML.
// Run by tests/ui/test_ui.py, which starts the server (with a seeded analysis run whose
// agent is "still writing" report.md) and passes BASE_URL and ANALYSIS_RUN_ID.
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const base = process.env.BASE_URL;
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
  await page.goto(`${base}/#/runs/${process.env.ANALYSIS_RUN_ID}`);
  await page.waitForSelector("#report-tab .analysis-report h3");
  check((await page.textContent(".tabs button.active")).trim() === "Report", "Analysis run: opens on the Report tab");
  check((await page.textContent("#report-tab")).includes("the agent is still working"), "Analysis run: says the report is live");
  check(await page.locator(".analysis-report h3", { hasText: "Findings" }).count() === 1, "Report: headings are rendered");
  check(await page.locator(".analysis-report li").count() === 4, "Report: list items are rendered");
  check(await page.locator(".analysis-report strong", { hasText: "bold" }).count() === 1
        && await page.locator(".analysis-report em", { hasText: "slanted" }).count() === 1
        && await page.locator(".analysis-report li code", { hasText: "code" }).count() === 1, "Report: bold, italic and code are rendered");
  check((await page.textContent(".analysis-report pre code")).includes("raw <b>text</b>")
        && await page.locator(".analysis-report pre b").count() === 0, "Report: a code block shows its text literally");
  check(await page.locator(".analysis-report table.md-table td", { hasText: "3" }).count() === 1, "Report: tables are rendered");
  check(await page.locator(".analysis-report script").count() === 0 && !(await page.evaluate(() => window.__owned))
        && (await page.textContent(".analysis-report")).includes("<script>window.__owned = true</script>"), "Report: a script in it stays text");
  check(await page.locator(".analysis-report a[href^='http']").count() === 0
        && (await page.textContent(".analysis-report")).includes("(http://example.com/x)"), "Report: a link is plain text, never an anchor");
  check(await page.locator(".analysis-report a.cite").count() === 2
        && await page.locator(".analysis-report .eval-bad").count() === 2
        && (await page.textContent(".analysis-report .eval-bad")).includes("(no such event)"),
        "Report: a real citation is a link, an invented one is marked, also inside a list [event 1, 2]");
  check((await page.textContent(".analysis-report")).includes("in the runs]") === false
        && (await page.textContent(".analysis-report")).includes(" in the runs"), "Report: words after the ids in a citation list are kept");
  check((await page.textContent("#report-tab")).includes("1 of 2 cited events do not exist"), "Report: the lab's citation check is shown");
  check(await page.getAttribute("#report-tab a[href$='/report.md']", "href") === `/api/runs/${process.env.ANALYSIS_RUN_ID}/report.md`, "Report: a link to the plain Markdown");
  check(await page.locator(".tabs button", { hasText: /^Analysis/ }).count() === 0, "Analysis run: no Analysis tab of its own");


  // Redrawing must not throw the reader back to the start
  const kept = await page.evaluate(() => {
    const root = document.createElement("div");
    document.body.append(root);
    const make = () => {
      const box = document.createElement("div");
      box.className = "scroll";
      box.style.cssText = "width:100px;overflow:auto";
      const inner = document.createElement("div");
      inner.style.width = "1000px";
      inner.textContent = "wide";
      box.append(inner);
      return box;
    };
    root.append(make());
    root.firstChild.scrollLeft = 300;
    swap(root, make());  // redrawn, same structure: the place is kept
    const same = root.firstChild.scrollLeft;
    swap(root, make(), make());  // the structure changed: nothing is guessed
    return { same, changed: root.children[0].scrollLeft };
  });
  check(kept.same === 300, `A redraw keeps a scrolled table where it was (${kept.same})`);
  check(kept.changed === 0, "A redraw that changes the structure does not guess");
  await page.evaluate(() => { window.__report = document.querySelector(".analysis-report"); });
  await page.waitForTimeout(6500);  // the page refreshes the report every few seconds
  check(await page.evaluate(() => document.querySelector(".analysis-report") === window.__report),
        "An unchanged report is not redrawn (so it cannot jump)");

  check(errors.length === 0, `no browser errors ${errors.length ? JSON.stringify(errors) : ""}`);
} catch (err) {
  check(false, `unexpected: ${err.message}`);
} finally {
  await browser.close();
}
process.exit(failures ? 1 : 0);
