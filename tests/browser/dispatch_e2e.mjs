/**
 * Runway smoke/regression test. Uses only Boxlane's isolated read-only demo
 * and browser-local response fixtures. No commands, hooks or provider actions.
 * Run with Node + Playwright installed: node tests/browser/dispatch_e2e.mjs
 */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { mkdtemp, mkdir, rm } from "node:fs/promises";
import { existsSync } from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const { chromium } = (() => {
  try { return require("playwright"); } catch { return require("playwright-core"); }
})();
const repo = fileURLToPath(new URL("../..", import.meta.url));
const temp = await mkdtemp(path.join(os.tmpdir(), "boxlane-dispatch-"));
await mkdir(path.join(temp, "home"));
const socket = net.createServer();
await new Promise((resolve, reject) => {
  socket.once("error", reject);
  socket.listen(0, "127.0.0.1", resolve);
});
const { port } = socket.address();
await new Promise(resolve => socket.close(resolve));
const base = `http://127.0.0.1:${port}`;
const proc = spawn(process.env.PYTHON || "python3", ["-m", "boxlane.cli", "ui", "--demo", "--read-only", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: repo,
  env: { ...process.env, PYTHONPATH: path.join(repo, "src"), HOME: path.join(temp, "home"),
    BOXLANE_CONFIG_DIR: path.join(temp, "config"), BOXLANE_STATE_DIR: path.join(temp, "state"), BOXLANE_LOCK_DIR: path.join(temp, "locks") },
  stdio: ["ignore", "ignore", "inherit"],
});
let browser;
const pageErrors = [], forbidden = [];
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
async function pageFor(options) {
  const page = await browser.newPage(options);
  page.on("pageerror", err => pageErrors.push(err.message));
  await page.route("**/*", route => {
    const req = route.request();
    if (!req.url().startsWith(base + "/") || req.method() !== "GET") {
      forbidden.push(`${req.method()} ${req.url()}`);
      return route.abort();
    }
    return route.continue();
  });
  return page;
}
async function assertWidth(page) {
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), page.viewportSize().width, "Document must not overflow horizontally");
}
try {
  let health;
  for (let n = 0; n < 60; n++) {
    try { health = await (await fetch(base + "/api/health")).json(); if (health.ok) break; } catch {}
    await sleep(100);
  }
  assert.equal(health?.read_only, true);
  assert.equal(health?.demo, true);
  const snap = await (await fetch(base + "/api/fleet")).json();
  const executablePath = process.env.CHROME_PATH || process.env.CHROMIUM_PATH || (existsSync("/usr/bin/chromium") ? "/usr/bin/chromium" : undefined);
  browser = await chromium.launch({headless:true, ...(executablePath ? { executablePath } : {})});

  const page = await pageFor({viewport:{width:1440,height:900}, reducedMotion:"no-preference"});
  await page.goto(base);
  await page.locator("#rwJobs .rw-row").first().waitFor();
  assert.equal(await page.locator("#nav-dispatch").getAttribute("aria-selected"), "true");
  assert.equal(await page.locator("#rwLaneCount").textContent(), String(snap.lanes.length));
  assert.match(await page.locator("#rwMetrics").textContent(), new RegExp(snap.active_jobs.length + " active"));
  const first = page.locator("#rwJobs .rw-row").first();
  await first.focus();
  await page.evaluate(() => { window.initialDispatchRow = document.activeElement; });
  await page.waitForTimeout(1900);
  assert.equal(await page.evaluate(() => window.initialDispatchRow === document.activeElement), true, "SSE should preserve job focus");
  await first.press("Enter");
  assert.equal(await page.evaluate(() => document.activeElement.id), "rwJobTitle");
  assert.ok((await page.locator("#rwJobTitle").textContent()).includes(snap.active_jobs[0].project));
  assert.equal(await page.locator("#rwCommand code").textContent(), snap.active_jobs[0].cmd);
  assert.notEqual(await page.locator("#rwJobTitle").textContent(), snap.active_jobs[0].cmd);
  const activeSkip = snap.active_jobs[0].skipped[0].reason;
  assert.match(await page.locator("#rwEvents").textContent(), new RegExp(activeSkip));
  const waves = page.locator("#rwTrack .rw-wave").first();
  await page.locator("#rwMotion").click();
  assert.equal(await waves.evaluate(el => getComputedStyle(el).animationPlayState), "paused");
  await page.locator("#rwMotion").click();

  await page.locator("#rwTraceButton").click();
  await page.locator("#detailModal:not([hidden])").waitFor();
  assert.ok(await page.locator('#detailBody [data-xray="stop"]').first().isDisabled());
  await page.keyboard.press("Escape");
  assert.equal(await page.evaluate(() => document.activeElement.id), "rwTraceButton");

  await page.getByRole("button", {name:"Finished", exact:true}).click();
  await page.locator("#rwJobs .rw-row").first().click();
  assert.match(await page.locator("#rwStatus").textContent(), /Passed|Failed|Unrouted/);
  assert.ok(await page.locator("#rwMotion").isHidden());
  await page.locator("#rwTraceButton").click();
  await page.locator("#detailBody").getByText("Failover provenance", {exact:true}).waitFor();
  await page.keyboard.press("Escape");
  await page.locator("#rwLanes button").first().click();
  await page.locator("#detailModal:not([hidden])").waitFor();
  await page.keyboard.press("Escape");

  await page.locator("#rwSimButton").click();
  await page.locator("#rwPrediction h3").waitFor();
  await page.getByRole("button",{name:"Docker",exact:true}).click();
  await page.locator("#rwTimeout").focus();
  await page.keyboard.press("End");
  assert.match(await page.locator("#rwTimeoutValue").textContent(), /30 min/);
  await page.waitForFunction(() => /Predicted lane|No eligible lane/.test(document.querySelector("#rwPrediction").textContent));
  await page.locator("#rwSimTopology").click();
  assert.equal(new URL(page.url()).hash, "#topology");
  assert.equal(await page.locator("#simCustomTimeout").inputValue(), "1800");
  await page.locator("#topologyStageShell").waitFor();
  await page.locator("#nav-dispatch").click();
  await page.locator("#btnThemeToggle").click();
  assert.equal(await page.locator("html").getAttribute("data-theme"), "light");
  await assertWidth(page);
  if (process.env.BOXLANE_SHOTS_DIR) {
    const dir = process.env.BOXLANE_SHOTS_DIR;
    await mkdir(dir, { recursive:true });
    await page.mouse.move(0, 0);
    await page.waitForTimeout(350);
    await page.screenshot({path:path.join(dir,"runway-light-desktop.png")});
    await page.locator("#btnThemeToggle").click();
    await page.getByRole("button",{name:"All",exact:true}).click();
    await page.locator("#rwJobs .rw-row").first().click();
    await page.mouse.move(0, 0);
    await page.waitForTimeout(350);
    await page.screenshot({path:path.join(dir,"runway-desktop.png")});
  }
  await page.goto(base + "/#topology");
  await page.locator("#topologyStageShell").waitFor();
  await page.goto(base + "/#history");
  await page.locator("#histTableBody tr").first().waitFor();

  const mobile = await pageFor({viewport:{width:390,height:844}, isMobile:true, hasTouch:true, deviceScaleFactor:1, reducedMotion:"reduce"});
  await mobile.goto(base);
  await mobile.locator("#rwJobs .rw-row").first().waitFor();
  assert.equal(await mobile.locator(".mob-nav-btn[data-tab='dispatch']").getAttribute("aria-current"), "page");
  assert.ok(await mobile.locator("#rwMotion").isHidden());
  await assertWidth(mobile);
  if (process.env.BOXLANE_SHOTS_DIR) await mobile.screenshot({path:path.join(process.env.BOXLANE_SHOTS_DIR,"runway-mobile.png")});
  for (const tab of ["topology", "providers", "hooks", "playground", "history", "dispatch"]) {
    await mobile.locator(`.mob-nav-btn[data-tab='${tab}']`).tap();
    await mobile.locator(`#tab-${tab}.active`).waitFor();
    await assertWidth(mobile);
  }

  const tablet = await pageFor({viewport:{width:768,height:1024}, isMobile:true, hasTouch:true, deviceScaleFactor:1});
  await tablet.goto(base);
  await tablet.locator("#rwJobs .rw-row").first().waitFor();
  await tablet.locator("#nav-dispatch").focus();
  await tablet.keyboard.press("ArrowRight");
  assert.equal(await tablet.evaluate(() => document.activeElement.id), "nav-topology");
  await tablet.locator("#tab-topology.active").waitFor();
  for (const width of [768, 1031]) {
    await tablet.setViewportSize({width,height:1024});
    for (const tab of ["topology", "providers", "hooks", "playground", "history", "dispatch"]) {
      await tablet.locator(`#nav-${tab}`).tap();
      await tablet.locator(`#tab-${tab}.active`).waitFor();
      await assertWidth(tablet);
    }
  }

  const fixture = await pageFor({viewport:{width:390,height:844}, reducedMotion:"reduce"});
  await fixture.addInitScript(() => { window.EventSource = undefined; });
  await fixture.route("**/api/fleet", route => route.fulfill({json:{...snap, active_jobs:[], recent_events:[]}}));
  await fixture.goto(base);
  await fixture.getByRole("heading",{name:"No jobs to show"}).waitFor();
  assert.ok(await fixture.locator("#rwTraceButton").isDisabled());
  await assertWidth(fixture);
  await fixture.route("**/api/fleet", route => route.fulfill({status:503, json:{error:"QA fixture unavailable"}}));
  await fixture.reload();
  await fixture.getByRole("heading",{name:"Fleet unavailable"}).waitFor();
  await fixture.waitForTimeout(250);
  assert.equal(await fixture.locator("#rwJobTitle").textContent(), "Fleet unavailable");
  await assertWidth(fixture);

  assert.deepEqual(forbidden, [], "No mutations or external requests");
  assert.deepEqual(pageErrors, [], "No JavaScript runtime errors");
  console.log("Dispatch E2E passed: live snapshot/SSE, job and lane details, safe route simulation, deep links, themes, phone/tablet responsive navigation and reduced motion, empty and offline states.");
} finally {
  await browser?.close();
  if (proc.exitCode === null) {
    await new Promise(resolve => { proc.once("exit", resolve); proc.kill(); });
  }
  await rm(temp, {recursive:true, force:true});
}
