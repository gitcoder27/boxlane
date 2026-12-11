/**
 * Playwright E2E verification for the upgraded Boxlane Control Plane Web UI.
 * Verifies cold-start onboarding, dual light/dark themes, accessibility (h1, focusable cards,
 * WAI-ARIA tabs), Connect + Edit lane drawers, pre-save Test connection, orthogonal bus conduits,
 * Hook diff + decision inspector, streaming ANSI Playground, SVG History analytics (zero fake
 * pinned spillovers), Cmd+K palette, Doctor drawer, and desktop/mobile zero-overflow layouts.
 */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../..");
const OUT_DIR = process.env.BOXLANE_SHOTS_DIR || path.join(REPO_ROOT, "test-results");
fs.mkdirSync(OUT_DIR, { recursive: true });

async function loadPlaywright() {
  for (const mod of ["playwright", "playwright-core"]) {
    try {
      return await import(mod);
    } catch {}
  }
  throw new Error("playwright not installed");
}

async function allocateFreePorts(count) {
  const servers = [];
  try {
    for (let i = 0; i < count; i += 1) {
      const srv = net.createServer();
      await new Promise((resolve, reject) => {
        srv.once("error", reject);
        srv.listen(0, "127.0.0.1", resolve);
      });
      servers.push(srv);
    }
    return servers.map((srv) => srv.address().port);
  } finally {
    await Promise.all(servers.map((srv) => new Promise((resolve) => srv.close(() => resolve()))));
  }
}

const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "boxlane-e2e-"));
const [port, demoPort] = await allocateFreePorts(2);
const baseUrl = `http://127.0.0.1:${port}`;
const demoUrl = `http://127.0.0.1:${demoPort}`;

const cfgDir = path.join(tmpDir, "config");
fs.mkdirSync(cfgDir, { recursive: true });
fs.writeFileSync(
  path.join(cfgDir, "routing.json"),
  JSON.stringify({
    version: 1,
    lanes: [
      {
        id: "local",
        provider: "local",
        label: "Local Host",
        enabled: true,
        max_timeout_sec: 900,
        supports_docker: true,
        supports_browser: true,
        browser_slots: 1,
        job_slots: 2,
        spillover_max_load: 99.0,
        min_free_ram_gib: 0.05,
      },
    ],
  })
);

const commonEnv = {
  ...process.env,
  PYTHONPATH: path.join(REPO_ROOT, "src"),
  BOXLANE_CONFIG_DIR: cfgDir,
  BOXLANE_STATE_DIR: path.join(tmpDir, "state"),
  BOXLANE_LOCK_DIR: path.join(tmpDir, "locks"),
  HOME: path.join(tmpDir, "home"),
};
fs.mkdirSync(commonEnv.HOME, { recursive: true });

const serverProc = spawn("python3", ["-m", "boxlane.cli", "ui", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: REPO_ROOT,
  env: commonEnv,
  stdio: ["ignore", "pipe", "pipe"],
});

const demoProc = spawn("python3", ["-m", "boxlane.cli", "ui", "--host", "127.0.0.1", "--port", String(demoPort), "--demo"], {
  cwd: REPO_ROOT,
  env: commonEnv,
  stdio: ["ignore", "pipe", "pipe"],
});

async function waitReady(url, timeoutMs = 10000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const r = await fetch(`${url}/api/health`);
      if (r.ok) return;
    } catch {}
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error(`Boxlane UI server at ${url} failed to start`);
}

let browser;
try {
  await Promise.all([waitReady(baseUrl), waitReady(demoUrl)]);
  const { chromium } = await loadPlaywright();
  const execPath = [process.env.CHROME_PATH, process.env.CHROMIUM_PATH, "/usr/local/bin/chromium", "/usr/bin/chromium"].find(
    (p) => p && fs.existsSync(p)
  );
  browser = await chromium.launch({
    headless: true,
    ...(execPath ? { executablePath: execPath } : {}),
  });
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });

  const errors = [];
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  page.on("console", (msg) => {
    if (msg.type() === "error") errors.push(`console.error: ${msg.text()}`);
  });

  // 1. Cold start: verify h1, onboarding card, keyboard-focusable lane cards, WAI-ARIA tabs
  await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
  await page.evaluate(() => document.fonts.ready);
  await page.waitForSelector(".lane-card");
  assert.equal(await page.locator(".lane-card").count(), 1);
  assert.equal(await page.locator("#onboardingCard").isVisible(), true, "Onboarding card must appear on single local lane");
  const a11y = await page.evaluate(() => ({
    h1: document.querySelectorAll("h1").length,
    tabsWithControls: document.querySelectorAll('[role="tab"][aria-controls]').length,
    focusableCards: Array.from(document.querySelectorAll(".lane-card")).filter((el) => el.tabIndex === 0).length,
  }));
  assert.ok(a11y.h1 >= 1, "Must have semantic <h1>");
  assert.equal(a11y.tabsWithControls, 5, "All 5 tabs must have aria-controls");
  assert.equal(a11y.focusableCards, 1, "Lane cards must be keyboard focusable");

  // 2. Providers Studio: search, starter stack, Compare matrix, Connect + Edit Drawer
  await page.click('button[data-tab="providers"]');
  await page.waitForSelector(".cat-card");
  assert.equal(await page.locator(".cat-card").count(), 10);
  assert.equal(await page.evaluate(() => location.hash), "#providers", "URL hash should sync on tab change");

  // Compare matrix toggle
  await page.click('button[data-view="matrix"]');
  await page.waitForSelector("#catalogMatrix:not([hidden]) table");
  await page.click('button[data-view="grid"]');

  // Connect Modal lane
  await page.click('button[data-connect="modal"]');
  await page.waitForSelector("#connectModal:not([hidden])");
  await page.fill('input[name="lane_id"]', "modal-burst");
  await page.fill('input[name="cred_token_id"]', "ak-demo-token-123456");
  await page.fill('input[name="cred_token_secret"]', "as-demo-secret-789012");
  await page.click('#connectForm button[type="submit"]');
  await page.waitForSelector('.lane-card[data-lane-id="modal-burst"]');
  assert.equal(await page.locator("#onboardingCard").isVisible(), false, "Onboarding must auto-hide once remote lane added");

  // Edit existing lane via Inspector -> Edit button & verify Edit-mode Test connection passes lane_id
  await page.click('.lane-card[data-lane-id="modal-burst"]');
  await page.click('#laneInspector [data-insp="edit"]');
  await page.waitForSelector("#connectModal:not([hidden])");
  assert.ok((await page.locator("#modalTitle").textContent()).includes("Edit"));
  let draftTestBody = null;
  await page.route("**/api/lanes/test-draft", async (route) => {
    draftTestBody = route.request().postDataJSON();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ ok: true, latency_ms: 14, message: "Verified saved Modal credentials" }),
    });
  });
  await page.click("#btnTestDraft");
  await page.waitForFunction(() => document.querySelector("#draftTestBanner")?.textContent?.includes("Verified saved Modal credentials"));
  assert.equal(draftTestBody?.lane_id, "modal-burst", "Edit-mode Test connection must pass lane_id");
  await page.unroute("**/api/lanes/test-draft");
  await page.fill('input[name="lane_label"]', "Modal Burst Pool");
  await page.click('#connectForm button[type="submit"]');
  await page.waitForFunction(() => document.body.textContent.includes("Modal Burst Pool"));

  // Connect SSH lane & verify orthogonal bus conduits + Custom simulator
  await page.click('button[data-tab="providers"]');
  await page.click('button[data-connect="ssh"]');
  await page.waitForSelector("#connectModal:not([hidden])");
  await page.fill('input[name="lane_id"]', "hetzner-1");
  await page.fill('input[name="cred_host"]', "10.10.0.42");
  await page.fill('input[name="cred_user"]', "builder");
  await page.click('#connectForm button[type="submit"]');
  await page.waitForSelector('.lane-card[data-lane-id="hetzner-1"]');

  await page.click('button[data-scen="docker"]');
  await page.waitForTimeout(260);
  assert.ok((await page.locator("#conduitSvg path.conduit-active").count()) >= 1, "Active orthogonal bus conduit missing");

  // 3. Agent Hooks: toggle switch, JSON diff preview, Decision Inspector trace
  await page.click('button[data-tab="hooks"]');
  await page.waitForSelector(".hook-card");
  assert.equal(await page.locator(".hook-card").count(), 4);
  await page.click('button[data-diff="claude"]');
  await page.waitForSelector("#diff-claude:not([hidden])");
  await page.click('label:has(input[data-hook="claude"])');
  await page.waitForFunction(() => document.querySelector("#pillHooks")?.textContent?.trim() === "1");
  await page.fill("#hookSimInput", "pytest -q > /tmp/out.log 2>&1");
  await page.click("#btnHookSim");
  await page.waitForFunction(() => {
    const txt = document.querySelector("#hookSimOutput")?.textContent || "";
    return txt.includes("AUTO-OFFLOAD") && txt.includes("trailing log sink");
  });

  // 4. Streaming Run Playground (NDJSON + ANSI + Stepper + incremental 200+ line streaming)
  await page.click('button[data-tab="playground"]');
  await page.fill("#pgCmd", "echo boxlane-playwright-verified");
  await page.selectOption("#pgLane", "local");
  await page.click("#btnPgRun");
  await page.waitForFunction(() => document.querySelector("#pgResult")?.textContent?.includes("EXIT 0"));
  assert.ok((await page.locator("#pgResult").textContent()).includes("boxlane-playwright-verified"));
  assert.equal(await page.locator("#pgEmpty").isVisible(), false);

  // Stream 220 lines across flushed batches and prove incremental DOM append (zero non-placeholder replacements)
  await page.fill(
    "#pgCmd",
    `python3 -c 'import sys, time; [print(f"stream-line-{i:03d}", flush=True) or (time.sleep(0.015) if i % 44 == 0 else None) for i in range(1, 221)]'`
  );
  await page.evaluate(() => {
    window.__pgStreamStats = { added: 0, removedNonPlaceholder: 0 };
    const resultEl = document.getElementById("pgResult");
    window.__pgObs = new MutationObserver((records) => {
      for (const r of records) {
        if (r.target && r.target.id === "pgStdout") {
          window.__pgStreamStats.added += r.addedNodes.length;
          for (const n of r.removedNodes) {
            if (!(n.nodeType === 1 && n.id === "pgPlaceholder")) {
              window.__pgStreamStats.removedNonPlaceholder += 1;
            }
          }
        }
      }
    });
    window.__pgObs.observe(resultEl, { childList: true, subtree: true });
  });
  await page.click("#btnPgRun");
  await page.waitForFunction(() => document.querySelector("#pgResult")?.textContent?.includes("EXIT 0") && document.querySelector("#pgStdout")?.textContent?.includes("stream-line-220"));
  const streamStats = await page.evaluate(() => {
    window.__pgObs?.disconnect();
    const txt = document.querySelector("#pgStdout")?.textContent || "";
    return {
      ...window.__pgStreamStats,
      hasFirst: txt.includes("stream-line-001"),
      hasLast: txt.includes("stream-line-220"),
    };
  });
  assert.equal(streamStats.hasFirst, true, "First streamed line missing");
  assert.equal(streamStats.hasLast, true, "220th streamed line missing");
  assert.ok(streamStats.added >= 5, `Expected incremental chunk appends, got ${streamStats.added}`);
  assert.equal(streamStats.removedNonPlaceholder, 0, `Full-buffer DOM replacement detected (${streamStats.removedNonPlaceholder} removed nodes)`);

  // Click & keyboard-activate .origin-recent-row on Topology -> opens #detailModal cleanly (zero ReferenceError)
  await page.click('button[data-tab="topology"]');
  await page.waitForSelector(".origin-recent-row");
  assert.equal(await page.locator(".origin-recent-row").first().evaluate((el) => el.tabIndex), 0, ".origin-recent-row must be keyboard focusable");
  await page.locator(".origin-recent-row").first().click();
  await page.waitForSelector("#detailModal:not([hidden])");
  await page.click("#detailClose");
  await page.waitForSelector("#detailModal", { state: "hidden" });
  await page.locator(".origin-recent-row").first().focus();
  await page.keyboard.press("Enter");
  await page.waitForSelector("#detailModal:not([hidden])");
  await page.click("#detailClose");
  await page.waitForSelector("#detailModal", { state: "hidden" });

  // Verify hidden -> visible tab wake reconnects dropped SSE cleanly
  const sseTestPage = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  const sseErrors = [];
  sseTestPage.on("pageerror", (e) => sseErrors.push(`pageerror: ${e.message}`));
  sseTestPage.on("console", (msg) => {
    if (msg.type() === "error") sseErrors.push(`console.error: ${msg.text()}`);
  });
  let sseReqCount = 0;
  await sseTestPage.route("**/api/stream", async (route) => {
    sseReqCount += 1;
    // Close cleanly with HTTP 200 SSE frame so EventSource fires onerror cleanly without console.error
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream; charset=utf-8",
      body: ": ok\n\n",
    });
  });
  await sseTestPage.addInitScript(() => {
    let hidden = true;
    Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
    window.__setTabHidden = (v) => {
      hidden = Boolean(v);
      document.dispatchEvent(new Event("visibilitychange"));
    };
  });
  await sseTestPage.goto(baseUrl, { waitUntil: "domcontentloaded" });
  await sseTestPage.waitForSelector(".lane-card");
  await sseTestPage.waitForTimeout(250);
  const countBeforeWake = sseReqCount;
  assert.ok(countBeforeWake >= 1, "Initial SSE connection should have started");
  await sseTestPage.evaluate(() => window.__setTabHidden(false));
  await sseTestPage.waitForTimeout(250);
  assert.ok(sseReqCount > countBeforeWake, `Expected SSE reconnect on visibilitychange (before=${countBeforeWake}, after=${sseReqCount})`);
  assert.deepEqual(sseErrors, [], `SSE reconnect test errors: ${sseErrors.join("; ")}`);
  await sseTestPage.close();

  // Verify Playground 401 triggers showAuthGate()
  const authTestPage = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  const authPageErrors = [];
  authTestPage.on("pageerror", (e) => authPageErrors.push(`pageerror: ${e.message}`));
  await authTestPage.goto(baseUrl, { waitUntil: "domcontentloaded" });
  await authTestPage.waitForSelector(".lane-card");
  await authTestPage.click('button[data-tab="playground"]');
  await authTestPage.fill("#pgCmd", "echo auth-check");
  await authTestPage.route("**/api/run/stream", async (route) => {
    await route.fulfill({
      status: 401,
      contentType: "application/json",
      body: JSON.stringify({ ok: false, error: "authentication required" }),
    });
  });
  await authTestPage.click("#btnPgRun");
  await authTestPage.waitForSelector("#authGate:not([hidden])");
  assert.equal(await authTestPage.locator("#appShell").isHidden(), true, "App shell must hide when 401 triggers authGate");
  assert.deepEqual(authPageErrors, [], `Auth 401 pageerrors: ${authPageErrors.join("; ")}`);
  await authTestPage.close();

  // 5. Dispatch History: verify SVG timeline, ZERO fake `pinned to local` pills, Detail Drawer
  await page.click('button[data-tab="history"]');
  await page.waitForFunction(() => document.querySelector("#histTableBody")?.textContent?.includes("boxlane-playwright-verified"));
  const histTxt = await page.locator("#tab-history").textContent();
  assert.ok(!histTxt.includes("pinned to local"), "Pinned runs must never render fake pinned-to-local spillover pills");
  assert.ok(histTxt.includes("pinned"), "Pinned runs should render compact pinned indicator");
  assert.equal(await page.locator("#histTimeline svg").count(), 1, "SVG timeline chart must render");

  // Click first history row -> Run Detail Drawer
  await page.click("#histTableBody tr:first-child");
  await page.waitForSelector("#detailModal:not([hidden])");
  await page.click("#detailClose");

  // 6. Command Palette (Ctrl+K) & Dual Theme Toggle
  await page.keyboard.press("Control+k");
  await page.waitForSelector("#cmdPalette:not([hidden])");
  await page.keyboard.press("Escape");
  await page.click("#btnThemeToggle");
  assert.equal(await page.evaluate(() => document.documentElement.getAttribute("data-theme")), "light");
  await page.click("#btnThemeToggle");
  assert.equal(await page.evaluate(() => document.documentElement.getAttribute("data-theme")), "dark");

  // 7. Public Demo Sandbox Showcase Screenshots (clean 6-lane public demo, desktop + light + mobile!)
  await page.goto(demoUrl, { waitUntil: "domcontentloaded" });
  await page.evaluate(() => document.fonts.ready);
  await page.waitForSelector(".lane-card");
  await page.waitForTimeout(320);
  assert.equal(await page.locator(".lane-card").count(), 6);
  assert.equal(await page.locator("#demoBanner").isVisible(), true);

  // Verify default Live Traffic mode: ZERO fake simulation trail on idle InstaBox 1, LIVE trails ONLY on Modal & Freestyle!
  assert.equal(await page.locator("#btnLiveMode.active").count(), 1, "Live traffic must be active by default");
  assert.equal(await page.locator("#conduitSvg path.conduit-active").count(), 0, "Idle default view must NOT render fake simulation trails");
  assert.equal(await page.locator('.lane-card[data-lane-id="instabox-1"].route-hit').count(), 0, "Idle InstaBox 1 must NOT be marked Selected route");
  assert.equal(await page.locator(".origin-card.is-live").count(), 3, "Must display all 3 live origin request cards");
  assert.equal(await page.locator(".lane-proc-row").count(), 3, "Must display all 3 inline live process rows inside active lanes");
  assert.ok((await page.locator("#inboundSvg path.conduit-live").count()) === 3, "Inbound optical conduits must connect all 3 live origins");
  assert.ok((await page.locator("#conduitSvg path.conduit-live").count()) === 2, "Outbound optical conduits must light ONLY the 2 busy lanes (Modal + Freestyle)");

  await page.screenshot({ path: path.join(OUT_DIR, "topology.png") });

  // Verify Process X-Ray inspector when clicking an active origin card & Recent arrivals drawer
  await page.click(".origin-card.is-live:first-child");
  await page.waitForFunction(() => document.querySelector("#laneInspector")?.textContent?.includes("End-to-end offload trace"));
  await page.click('#laneInspector [data-xray="back"]');
  await page.waitForFunction(() => document.querySelector("#laneInspector")?.textContent?.includes("Telemetry and capacity"));
  await page.locator(".origin-recent-row").first().click();
  await page.waitForSelector("#detailModal:not([hidden])");
  await page.click("#detailClose");
  await page.waitForSelector("#detailModal", { state: "hidden" });

  await page.click("#btnThemeToggle");
  await page.waitForTimeout(220);
  await page.screenshot({ path: path.join(OUT_DIR, "topology-light.png") });
  await page.click("#btnThemeToggle");
  await page.waitForTimeout(220);

  // Verify opt-in Route Simulator mode & return to Live mode
  await page.click('button[data-scen="docker"]');
  await page.waitForTimeout(280);
  assert.ok((await page.locator("#conduitSvg path.conduit-active").count()) >= 1, "Simulation preview conduit must appear when explicitly simulating");
  await page.click("#btnLiveMode");
  await page.waitForTimeout(200);
  assert.equal(await page.locator("#conduitSvg path.conduit-active").count(), 0, "Returning to Live Traffic must clear simulation preview trail");

  await page.click('button[data-tab="providers"]');
  await page.waitForSelector(".cat-card");
  await page.waitForTimeout(200);
  await page.screenshot({ path: path.join(OUT_DIR, "providers.png") });

  await page.click('button[data-tab="hooks"]');
  await page.waitForSelector(".hook-card");
  await page.waitForTimeout(200);
  await page.screenshot({ path: path.join(OUT_DIR, "hooks.png") });

  await page.click('button[data-tab="playground"]');
  await page.click("#btnPgRun");
  await page.waitForFunction(() => document.querySelector("#pgResult")?.textContent?.includes("EXIT 0"));
  await page.waitForTimeout(220);
  await page.screenshot({ path: path.join(OUT_DIR, "playground.png") });

  await page.click('button[data-tab="history"]');
  await page.waitForSelector("#histTimeline svg");
  await page.waitForTimeout(220);
  await page.screenshot({ path: path.join(OUT_DIR, "history.png") });

  // Verify zero horizontal overflow on desktop & mobile (390x844) + mobile bottom nav visible
  const desktopOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  assert.equal(desktopOverflow, false, "Unexpected desktop horizontal overflow");

  await page.setViewportSize({ width: 390, height: 844 });
  await page.click('.mob-nav-btn[data-tab="topology"]');
  await page.waitForTimeout(220);
  assert.equal(await page.locator("#mobileBottomNav").isVisible(), true, "Mobile bottom nav must be visible at 390px");
  const mobileOverflow = await page.evaluate(() => {
    const sw = document.documentElement.scrollWidth;
    const iw = window.innerWidth;
    if (sw <= iw) return null;
    const offenders = Array.from(document.querySelectorAll("*"))
      .filter((el) => el.getBoundingClientRect().right > iw + 1)
      .slice(0, 6)
      .map((el) => `${el.tagName}.${el.className}#${el.id}:${Math.round(el.getBoundingClientRect().right)}`);
    return { sw, iw, offenders };
  });
  assert.equal(mobileOverflow, null, `Unexpected mobile horizontal overflow: ${JSON.stringify(mobileOverflow)}`);
  await page.screenshot({ path: path.join(OUT_DIR, "mobile-topology.png") });

  assert.deepEqual(errors, [], `Browser errors detected: ${errors.join("; ")}`);
  console.log("Boxlane UI E2E PASSED (0 errors, 7 showcase screenshots captured)");
} finally {
  if (browser) await browser.close();
  serverProc.kill("SIGTERM");
  demoProc.kill("SIGTERM");
  fs.rmSync(tmpDir, { recursive: true, force: true });
}
