/**
 * Fleet Orbit regression. Run: node tests/browser/orbit_e2e.mjs
 * Requires Node, Playwright and Chromium (or CHROME_PATH). Uses only a fresh
 * read-only demo on loopback, with browser-local fixtures for failure cases.
 */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { existsSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const { chromium } = (() => {
  try { return require("playwright"); } catch { return require("playwright-core"); }
})();
const repo = fileURLToPath(new URL("../..", import.meta.url));
const home = await mkdtemp(path.join(os.tmpdir(), "boxlane-orbit-"));
const errors = [], forbidden = [];
let browser, base;

// Let the server bind its own ephemeral port; never connect to a developer's UI.
const server = spawn(process.env.PYTHON || "python3", ["-B", "-c", `
from boxlane.server import create_server
with create_server(host="127.0.0.1", port=0, quiet=True, demo=True, read_only=True) as srv:
    print(srv.server_port, flush=True)
    srv.serve_forever()
`], {
  cwd: repo, stdio: ["ignore", "pipe", "inherit"],
  env: { PATH: process.env.PATH, PYTHONPATH: path.join(repo, "src"), HOME: home,
    BOXLANE_CONFIG_DIR: path.join(home, "config"), BOXLANE_STATE_DIR: path.join(home, "state"),
    BOXLANE_LOCK_DIR: path.join(home, "locks") },
});

async function openPage(options = {}) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 }, serviceWorkers: "block", ...options });
  page.setDefaultTimeout(7000);
  page.on("pageerror", err => errors.push(err.message));
  await page.route("**/*", route => {
    const req = route.request();
    if (req.method() !== "GET" || new URL(req.url()).origin !== base) {
      forbidden.push(req.method() + " " + req.url());
      return route.abort();
    }
    return route.continue();
  });
  return page;
}

async function assertFits(page) {
  const width = page.viewportSize().width;
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    "No horizontal document overflow at " + width);
  const box = await page.locator("#fleetOrbit").boundingBox();
  assert.ok(box && box.x >= -1 && box.x + box.width <= width + 1 && box.height > 0,
    "Fleet Orbit fits the viewport at " + width);
}

try {
  const port = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("Demo server startup timed out")), 10000);
    server.once("error", reject);
    server.once("exit", code => reject(new Error("Demo exited early: " + code)));
    server.stdout.once("data", chunk => { clearTimeout(timer); resolve(Number(chunk)); });
  });
  assert.ok(Number.isInteger(port) && port > 0);
  base = "http://127.0.0.1:" + port;
  const get = async endpoint => (await fetch(base + endpoint, { redirect: "error" })).json();
  const health = await get("/api/health");
  assert.equal(health.demo, true);
  assert.equal(health.read_only, true);
  const snap = await get("/api/fleet");
  const executablePath = process.env.CHROME_PATH || process.env.CHROMIUM_PATH ||
    (existsSync("/usr/bin/chromium") ? "/usr/bin/chromium" : undefined);
  browser = await chromium.launch({ headless: true, executablePath });

  // Dispatch is still the landing page. Topology must also work as a direct URL.
  const page = await openPage({ reducedMotion: "no-preference" });
  await page.goto(base);
  await page.locator("#rwJobs .rw-row").first().waitFor();
  assert.equal(await page.locator("#nav-dispatch").getAttribute("aria-selected"), "true");
  await page.locator("#nav-topology").click();
  await page.locator("#orbitLayout").waitFor();
  assert.equal(new URL(page.url()).hash, "#topology");
  await page.reload();
  await page.locator("#orbitLayout").waitFor();
  assert.equal(await page.locator("#nav-topology").getAttribute("aria-selected"), "true");
  await assertFits(page);

  const targets = snap.lanes.flatMap(lane => lane.instances);
  const jobs = page.locator("#orbitJobs [data-orbit-job]");
  const nodes = page.locator("#orbitStage [data-orbit-node]");
  const inspector = page.locator("#orbitSelection");
  const search = page.locator("#orbitSearch");
  assert.equal(await jobs.count(), snap.active_jobs.length);
  assert.match(await page.locator("#orbitCount").innerText(), new RegExp("^" + targets.length + "\\b"));
  assert.ok((await page.locator("#orbitStage").textContent()).includes(snap.host.hostname));
  assert.equal(await page.locator("#orbitMap").getAttribute("aria-pressed"), "true");
  assert.equal(await nodes.count(), targets.length, "One selectable target per demo instance, including the host");
  await page.locator("#orbitMotion").click();
  assert.match(await page.locator("#orbitMotion").innerText(), /resume|play/i);
  await page.locator("#orbitMotion").click();

  // Inspect one idle member of a busy lane, not just the lane-wide state.
  const lane = snap.lanes.find(l => l.instances.some(i => i.any_busy) && l.instances.some(i => !i.any_busy));
  const idle = lane.instances.find(i => !i.any_busy).instance;
  const busy = lane.instances.find(i => i.any_busy).instance;
  const pool = snap.lanes.find(l => l.provider === "modal");
  const profile = pool.instances[0].instance;
  await page.getByRole("button", { name: "Inspect " + profile + "," }).press("Enter");
  assert.match(await inspector.innerText(), /pool profile/i);
  await page.locator("#orbitFocus").click();
  const focused = await nodes.count();
  assert.ok(focused > 0 && focused < targets.length, "Focus narrows the orbit to one group");
  await page.locator("#orbitCounter [data-orbit-group='all']").click();
  assert.equal(await nodes.count(), targets.length);
  await page.locator("#orbitList").click();
  assert.equal(await page.locator("#orbitList").getAttribute("aria-pressed"), "true");
  assert.equal(await nodes.count(), targets.length);
  const idleRow = nodes.filter({ hasText: idle });
  await idleRow.focus();
  await idleRow.press("Enter");
  assert.ok((await inspector.innerText()).includes(idle));
  assert.match(await inspector.innerText(), /ready/i);
  await page.locator("#orbitMap").click();
  assert.ok((await inspector.innerText()).includes(idle), "Selection survives switching back to Orbit");
  await page.locator("#orbitList").click();
  await page.locator('[data-orbit-filter="busy"]').click();
  assert.equal(await nodes.count(), targets.filter(i => i.any_busy).length);
  assert.equal(await nodes.filter({ hasText: idle }).count(), 0);
  assert.equal(await nodes.filter({ hasText: busy }).count(), 1);
  await page.locator('[data-orbit-filter="all"]').click();
  await page.keyboard.press("/");
  assert.equal(await page.evaluate(() => document.activeElement.id), "orbitSearch");
  await search.fill(idle.toUpperCase());
  assert.equal(await nodes.count(), 1);
  await search.fill("no-such-orbit-target");
  assert.equal(await nodes.count(), 0);
  await page.locator("#orbitClear").click();
  assert.equal(await search.inputValue(), "");
  assert.equal(await nodes.count(), targets.length);
  await page.locator("#btnThemeToggle").click();
  assert.equal(await page.locator("html").getAttribute("data-theme"), "light");
  await page.locator("#orbitMap").click();
  await page.locator("#orbitRouting").click();
  await page.locator("#topologyStageShell").waitFor();
  assert.equal(await page.evaluate(() => document.activeElement.id), "routerTitle");
  await page.locator("#nav-dispatch").click();
  await page.locator("#rwJobs .rw-row").first().waitFor();
  assert.equal(await page.locator("#fleetOrbit").isVisible(), false);

  const mobile = await openPage({
    viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, reducedMotion: "reduce",
  });
  await mobile.goto(base + "/#topology");
  await mobile.locator("#orbitLayout").waitFor();
  await assertFits(mobile);
  assert.equal(await mobile.locator(".mob-nav-btn[data-tab='topology']").getAttribute("aria-current"), "page");
  assert.equal(await mobile.locator("#fleetOrbit").evaluate(el =>
    el.getAnimations({ subtree: true }).some(a => a.effect.getTiming().iterations === Infinity && a.playState === "running")
  ), false, "Reduced motion should disable continuous Orbit animation");
  assert.ok(await mobile.locator("#orbitMotion").isHidden());
  await mobile.locator("#orbitList").tap();
  await mobile.locator("#orbitSearch").fill(busy);
  await mobile.locator("#orbitStage [data-orbit-node]").first().tap();
  assert.ok((await mobile.locator("#orbitSelection").innerText()).includes(busy));
  for (const width of [320, 768, 1024]) {
    await mobile.setViewportSize({ width, height: 900 });
    await assertFits(mobile);
  }

  // Fail closed on missing data. Never fall back to the prototype's sample fleet.
  const fixture = await openPage();
  await fixture.addInitScript(() => { window.EventSource = undefined; });
  let response = { status: 503, json: { error: "QA fixture unavailable" } };
  await fixture.route(base + "/api/fleet", r => r.fulfill(response));
  await fixture.goto(base + "/#topology");
  await fixture.locator("#orbitMessage").filter({ hasText: /unavailable|offline|cannot|unable/i }).waitFor();
  assert.ok(await fixture.locator("#orbitLayout").isHidden());
  const empty = { ...snap, lanes: [], active_jobs: [], recent_events: [] };
  response = { json: empty };
  await fixture.reload();
  await fixture.locator("#orbitMessage").filter({ hasText: /no |empty|connect/i }).waitFor();
  assert.equal(await fixture.locator("#orbitStage [data-orbit-node]").count(), 0);
  // A lane without instances is a placeholder, not a healthy machine.
  const placeholder = { ...lane, configured: false, state: "unconfigured", instances: [], active_jobs: [] };
  response = { json: { ...empty, lanes: [placeholder] } };
  await fixture.reload();
  await fixture.locator("#orbitLayout").waitFor();
  assert.match(await fixture.locator("#orbitSelection").innerText(), /unconfigured/i);
  assert.match(await fixture.locator("#orbitSelection").innerText(), /no instances/i);
  assert.equal(await fixture.locator("#orbitJobs [data-orbit-job]").count(), 0);
  // The map may page a dense fleet, but search and List must reach every target.
  const sample = lane.instances.find(i => !i.any_busy);
  const many = Array.from({ length: 61 }, (_, i) => ({ ...sample, instance: "studio-" + (i + 1) }));
  const dense = { ...lane, instances: many, state: "ready", active_jobs: [], slots: {
    job_busy: 0, browser_busy: 0, job_total: sample.job_total * many.length, browser_total: sample.browser_total * many.length,
  } };
  response = { json: { ...empty, lanes: [dense] } };
  await fixture.reload();
  await fixture.locator("#orbitLayout").waitFor();
  const denseTargets = fixture.locator("#orbitStage [data-orbit-node]");
  const firstPageCount = await denseTargets.count();
  assert.ok(firstPageCount > 0 && firstPageCount < many.length);
  assert.ok((await fixture.locator("#orbitCounter").innerText()).includes("1–" + firstPageCount + " of " + many.length));
  // The glow around a selected satellite must not capture clicks on its neighbor.
  await denseTargets.nth(1).press("Enter");
  await denseTargets.first().click();
  assert.equal(await denseTargets.first().getAttribute("aria-pressed"), "true");
  await fixture.locator('#orbitCounter [data-orbit-page="1"]').click();
  assert.ok((await fixture.locator("#orbitSelection").innerText()).includes(many[firstPageCount].instance));
  await fixture.locator("#orbitList").click();
  assert.equal(await denseTargets.count(), many.length);
  const last = many.at(-1).instance;
  await fixture.locator("#orbitSearch").fill(last);
  assert.equal(await denseTargets.count(), 1);
  await fixture.locator("#orbitSearch").press("Enter");
  assert.ok((await fixture.locator("#orbitSelection").innerText()).includes(last));
  assert.equal(await fixture.locator("#orbitMap").getAttribute("aria-pressed"), "true");

  response = { json: snap };
  await fixture.reload();
  await fixture.locator("#orbitLayout").waitFor();
  assert.equal(await fixture.locator("#orbitJobs [data-orbit-job]").count(), snap.active_jobs.length);
  response = { status: 503, json: { error: "QA fixture interrupted" } };
  await fixture.locator("#btnRefresh").click();
  await fixture.locator("#orbitMessage").filter({ hasText: /last known|stale/i }).waitFor();
  assert.ok(await fixture.locator("#orbitOpenLane").isDisabled());
  assert.ok(await fixture.locator("#orbitJobs [data-orbit-job]").first().isDisabled());
  assert.equal(await fixture.locator("#orbitStage .fo-motion").count(), 0);
  response = { json: snap };
  await fixture.locator("#btnRefresh").click();
  await fixture.locator("#orbitMessage").waitFor({ state: "hidden" });
  assert.ok(await fixture.locator("#orbitOpenLane").isEnabled());
  assert.ok(await fixture.locator("#orbitJobs [data-orbit-job]").first().isEnabled());

  assert.deepEqual(forbidden, [], "Only read-only requests to the isolated demo are allowed");
  assert.deepEqual(errors, [], "No browser runtime errors");
  console.log("Fleet Orbit E2E passed: Dispatch, deep link, map/list, search, filters, 61-target paging, responsive views, unavailable data and recovery.");
} finally {
  await browser?.close();
  if (server.pid && server.exitCode === null && server.signalCode === null) {
    const done = once(server, "exit");
    server.kill();
    await done;
  }
  await rm(home, { recursive: true, force: true });
}
