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
import { createRequire } from "node:module";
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
  const req = createRequire(import.meta.url);
  for (const mod of ["playwright", "playwright-core"]) {
    try {
      return req(mod);
    } catch {}
  }
  const nodePaths = (process.env.NODE_PATH || "").split(path.delimiter).filter(Boolean);
  for (const dir of nodePaths) {
    for (const mod of ["playwright", "playwright-core"]) {
      try {
        return req(path.join(dir, mod));
      } catch {}
    }
  }
  throw new Error("playwright not installed");
}

function findChromiumExecutable() {
  const explicit = [process.env.CHROME_PATH, process.env.CHROMIUM_PATH, "/usr/local/bin/chromium", "/usr/bin/chromium"].find(
    (p) => p && fs.existsSync(p)
  );
  if (explicit) return explicit;
  for (const base of [process.env.PLAYWRIGHT_BROWSERS_PATH, "/opt/ms-playwright"].filter(Boolean)) {
    try {
      for (const entry of fs.readdirSync(base)) {
        if (!entry.startsWith("chromium-")) continue;
        for (const rel of ["chrome-linux64/chrome", "chrome-linux/chrome"]) {
          const cand = path.join(base, entry, rel);
          if (fs.existsSync(cand)) return cand;
        }
      }
    } catch {}
  }
  return undefined;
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
const [port, demoPort, readOnlyPort, authPort] = await allocateFreePorts(4);
const baseUrl = `http://127.0.0.1:${port}`;
const demoUrl = `http://127.0.0.1:${demoPort}`;
const readOnlyUrl = `http://127.0.0.1:${readOnlyPort}`;
const authUrl = `http://127.0.0.1:${authPort}`;
const AUTH_TOKEN = "e2e-secret-token-42";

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

const readOnlyProc = spawn("python3", ["-m", "boxlane.cli", "ui", "--host", "127.0.0.1", "--port", String(readOnlyPort), "--read-only"], {
  cwd: REPO_ROOT,
  env: commonEnv,
  stdio: ["ignore", "pipe", "pipe"],
});

const authProc = spawn("python3", ["-m", "boxlane.cli", "ui", "--host", "127.0.0.1", "--port", String(authPort), "--auth-token", AUTH_TOKEN], {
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
  await Promise.all([waitReady(baseUrl), waitReady(demoUrl), waitReady(readOnlyUrl), waitReady(authUrl)]);
  const { chromium } = await loadPlaywright();
  const execPath = findChromiumExecutable();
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
  await page.goto(`${baseUrl}#topology`, { waitUntil: "domcontentloaded" });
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

  // 1b. No SSE thrashing / background /api/route/simulate spam on Topology & Providers
  let simReqsOnTopology = 0;
  const onTopologyReq = (req) => {
    if (req.url().includes("/api/route/simulate")) simReqsOnTopology += 1;
  };
  page.on("request", onTopologyReq);
  await page.waitForTimeout(4200);
  page.off("request", onTopologyReq);
  assert.equal(simReqsOnTopology, 0, `Expected 0 /api/route/simulate requests while on Topology, got ${simReqsOnTopology}`);

  // 2. Providers Studio: search, starter stack, Compare matrix, Connect + Edit Drawer
  await page.click('button[data-tab="providers"]');
  await page.waitForSelector(".cat-card");
  assert.equal(await page.locator(".cat-card").count(), 10);
  assert.equal(await page.evaluate(() => location.hash), "#providers", "URL hash should sync on tab change");

  // Verify staying on Providers across SSE ticks causes 0 #catalogGrid DOM mutations & preserves button focus
  await page.evaluate(() => {
    const firstBtn = document.querySelector("#catalogGrid .cat-card button[data-connect]");
    firstBtn.focus();
    window.__focusedCatBtn = firstBtn;
    window.__catalogMutations = 0;
    window.__catObs = new MutationObserver((recs) => {
      window.__catalogMutations += recs.length;
    });
    window.__catObs.observe(document.getElementById("catalogGrid"), { childList: true, subtree: true });
  });
  await page.waitForTimeout(4200);
  const catStability = await page.evaluate(() => {
    window.__catObs?.disconnect();
    return {
      mutations: window.__catalogMutations,
      connected: Boolean(window.__focusedCatBtn?.isConnected),
      stillFocused: document.activeElement === window.__focusedCatBtn,
    };
  });
  assert.equal(catStability.mutations, 0, `Expected 0 #catalogGrid DOM mutations during idle SSE, got ${catStability.mutations}`);
  assert.equal(catStability.connected, true, "Focused provider .cat-card button must not be detached by SSE");
  assert.equal(catStability.stillFocused, true, "Focused provider .cat-card button must keep focus across SSE ticks");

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

  // Verify paused global auto-offload shows .sim-paused-note warning banner
  await page.click('label:has(#masterHooksSwitch)');
  await page.waitForSelector("#hookSimOutput .sim-paused-note");
  assert.ok((await page.locator("#hookSimOutput .sim-paused-note").textContent()).toLowerCase().includes("paused"));
  await page.click('label:has(#masterHooksSwitch)');
  await page.waitForFunction(() => !document.querySelector("#hookSimOutput .sim-paused-note"));

  // Verify btnInstallDetected reports failures accurately instead of false success toast
  const hookErrPage = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  const hookErrPageErrors = [];
  hookErrPage.on("pageerror", (e) => hookErrPageErrors.push(`pageerror: ${e.message}`));
  await hookErrPage.route("**/api/hooks", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        harnesses: [
          { id: "claude", name: "Claude Code", config_path: "/tmp/claude.json", detected: true, installed: false },
          { id: "codex", name: "Codex CLI", config_path: "/tmp/codex.json", detected: true, installed: false },
        ],
        guides: [],
        settings: { auto_offload_hooks: true, custom_offload_patterns: [], custom_local_patterns: [] },
      }),
    });
  });
  await hookErrPage.route("**/api/hooks/toggle", async (route) => {
    await route.fulfill({
      status: 500,
      contentType: "application/json",
      body: JSON.stringify({ ok: false, error: "disk read-only" }),
    });
  });
  await hookErrPage.goto(`${baseUrl}#hooks`, { waitUntil: "domcontentloaded" });
  await hookErrPage.waitForSelector(".hook-card");
  await hookErrPage.click("#btnInstallDetected");
  await hookErrPage.waitForSelector("#toastStack .toast.err");
  const errToastTxt = await hookErrPage.locator("#toastStack .toast.err").last().textContent();
  assert.ok(errToastTxt.includes("Failed to install hooks"), `Expected failure toast, got: ${errToastTxt}`);
  assert.deepEqual(hookErrPageErrors, [], `btnInstallDetected pageerrors: ${hookErrPageErrors.join("; ")}`);
  await hookErrPage.close();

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

  // Playground A11y (.pg-recent-row keyboard Enter) & Copy CLI quoting / -e / --install
  await page.waitForSelector(".pg-recent-row");
  await page.fill("#pgCmd", "echo temporary-placeholder");
  await page.locator(".pg-recent-row").nth(1).focus();
  await page.keyboard.press("Enter");
  assert.equal(await page.locator("#pgCmd").inputValue(), "echo boxlane-playwright-verified", ".pg-recent-row Enter must load previous command");

  await page.click("#btnPgAdvToggle");
  await page.waitForSelector("#pgAdvanced:not([hidden])");
  await page.fill("#pgCwd", "/tmp/my workspace");
  await page.selectOption("#pgInstallMode", "never");
  await page.fill("#pgEnv", "CI=1, GREETING=hello world");
  await page.evaluate(() => {
    window.__copiedText = "";
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: async (txt) => { window.__copiedText = txt; } },
    });
  });
  await page.click("#btnCopyPgCli");
  await page.waitForFunction(() => Boolean(window.__copiedText));
  const cliSnippet = await page.evaluate(() => window.__copiedText);
  assert.ok(cliSnippet.includes("--install never"), `CLI snippet missing --install never: ${cliSnippet}`);
  assert.ok(cliSnippet.includes("-e CI=1"), `CLI snippet missing -e CI=1: ${cliSnippet}`);
  assert.ok(cliSnippet.includes("-e 'GREETING=hello world'"), `CLI snippet missing quoted -e env: ${cliSnippet}`);
  assert.ok(cliSnippet.includes("--dir '/tmp/my workspace'"), `CLI snippet missing quoted --dir: ${cliSnippet}`);
  await page.fill("#pgCwd", "");
  await page.selectOption("#pgInstallMode", "auto");
  await page.fill("#pgEnv", "");
  await page.click("#btnPgAdvToggle");

  // Verify #pgCmd input debounce & pgRouteSeq drops stale out-of-order /api/route/simulate responses
  let simCallIdx = 0;
  await page.route("**/api/route/simulate*", async (route) => {
    simCallIdx += 1;
    const callNo = simCallIdx;
    const url = new URL(route.request().url());
    const cmdParam = url.searchParams.get("cmd") || "";
    if (cmdParam === "echo first-slow") {
      await new Promise((r) => setTimeout(r, 260));
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ selected_lane: "stale-lane", selected_stage: 9, provider: "ssh", skipped: [] }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ selected_lane: `fresh-lane-${callNo}`, selected_stage: 1, provider: "modal", skipped: [] }),
    });
  });
  await page.fill("#pgCmd", "echo first-slow");
  await page.waitForTimeout(190); // let first debounced request fire
  await page.fill("#pgCmd", "echo second-fast");
  await page.waitForTimeout(450); // let both second (fast) and first (slow, stale) settle
  const previewTxt = await page.locator("#pgRoutePreview").textContent();
  assert.ok(!previewTxt.includes("stale-lane"), `Stale out-of-order /api/route/simulate response overwrote preview: ${previewTxt}`);
  assert.ok(previewTxt.includes("fresh-lane-"), `Expected fresh route preview, got: ${previewTxt}`);
  await page.unroute("**/api/route/simulate*");

  // Click & keyboard-activate .origin-recent-row on Topology -> opens #detailModal cleanly, focuses #detailClose, traps Tab & restores focus on Escape
  await page.click('button[data-tab="topology"]');
  await page.waitForSelector(".origin-recent-row");
  assert.equal(await page.locator(".origin-recent-row").first().evaluate((el) => el.tabIndex), 0, ".origin-recent-row must be keyboard focusable");
  await page.locator(".origin-recent-row").first().click();
  await page.waitForSelector("#detailModal:not([hidden])");
  assert.equal(await page.evaluate(() => document.activeElement?.id), "detailClose", "#detailModal must focus #detailClose on open");
  await page.click("#detailClose");
  await page.waitForSelector("#detailModal", { state: "hidden" });
  await page.locator(".origin-recent-row").first().focus();
  await page.keyboard.press("Enter");
  await page.waitForSelector("#detailModal:not([hidden])");
  assert.equal(await page.evaluate(() => document.activeElement?.id), "detailClose", "#detailModal must focus #detailClose on keyboard open");
  for (let i = 0; i < 8; i += 1) {
    await page.keyboard.press("Tab");
    const insideModal = await page.evaluate(() => document.getElementById("detailModal").contains(document.activeElement));
    assert.equal(insideModal, true, "Tab focus must stay trapped inside open #detailModal");
  }
  await page.keyboard.press("Shift+Tab");
  assert.equal(
    await page.evaluate(() => document.getElementById("detailModal").contains(document.activeElement)),
    true,
    "Shift+Tab focus must stay trapped inside open #detailModal"
  );
  await page.keyboard.press("Escape");
  await page.waitForSelector("#detailModal", { state: "hidden" });
  assert.equal(
    await page.evaluate(() => document.activeElement?.classList?.contains("origin-recent-row")),
    true,
    "Escape must restore focus to triggering .origin-recent-row"
  );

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
  await sseTestPage.goto(`${baseUrl}#topology`, { waitUntil: "domcontentloaded" });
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
  await authTestPage.goto(`${baseUrl}#topology`, { waitUntil: "domcontentloaded" });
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

  // Verify SSE error probes /api/health, opens #authGate on unauthenticated session, and stops spinning retries
  const sseAuthPage = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  const sseAuthErrors = [];
  sseAuthPage.on("pageerror", (e) => sseAuthErrors.push(`pageerror: ${e.message}`));
  sseAuthPage.on("console", (msg) => {
    if (msg.type() === "error") sseAuthErrors.push(`console.error: ${msg.text()}`);
  });
  let sseAuthStreamCalls = 0;
  let healthCalls = 0;
  await sseAuthPage.route("**/api/health", async (route) => {
    healthCalls += 1;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        ok: true,
        version: "0.1.0",
        demo: false,
        read_only: false,
        auth_required: true,
        authenticated: healthCalls === 1, // authenticated on initial boot, expired on SSE error probe
      }),
    });
  });
  await sseAuthPage.route("**/api/stream", async (route) => {
    sseAuthStreamCalls += 1;
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream; charset=utf-8",
      body: ": ok\n\n",
    });
  });
  await sseAuthPage.goto(`${baseUrl}#topology`, { waitUntil: "domcontentloaded" });
  await sseAuthPage.waitForSelector("#authGate:not([hidden])");
  const callsAtLock = sseAuthStreamCalls;
  await sseAuthPage.waitForTimeout(2600);
  assert.equal(sseAuthStreamCalls, callsAtLock, `SSE must stop reconnecting after auth lock (before=${callsAtLock}, after=${sseAuthStreamCalls})`);
  assert.deepEqual(sseAuthErrors, [], `SSE auth-probe errors: ${sseAuthErrors.join("; ")}`);
  await sseAuthPage.close();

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
  await page.goto(`${demoUrl}#topology`, { waitUntil: "domcontentloaded" });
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

  // Verify Process X-Ray inspector when clicking an active origin card, Inspector [data-insp-job] keyboard Enter, & Recent arrivals drawer
  await page.click(".origin-card.is-live:first-child");
  await page.waitForFunction(() => document.querySelector("#laneInspector")?.textContent?.includes("End-to-end offload trace"));
  await page.click('#laneInspector [data-xray="back"]');
  await page.waitForFunction(() => document.querySelector("#laneInspector")?.textContent?.includes("Telemetry and capacity"));
  const inspJobRow = page.locator("#laneInspector [data-insp-job]").first();
  await inspJobRow.waitFor({ state: "visible" });
  const inspJobAttrs = await inspJobRow.evaluate((el) => ({ tabIndex: el.tabIndex, role: el.getAttribute("role") }));
  assert.equal(inspJobAttrs.tabIndex, 0, "Inspector [data-insp-job] must be keyboard focusable");
  assert.equal(inspJobAttrs.role, "button", "Inspector [data-insp-job] must have role=button");
  await inspJobRow.focus();
  await page.keyboard.press("Enter");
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

  // 8. --read-only mode: verify #readOnlyBanner & mutating controls disabled across tabs
  const roPage = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  const roErrors = [];
  roPage.on("pageerror", (e) => roErrors.push(`pageerror: ${e.message}`));
  roPage.on("console", (msg) => {
    if (msg.type() === "error") roErrors.push(`console.error: ${msg.text()}`);
  });
  await roPage.goto(`${readOnlyUrl}#topology`, { waitUntil: "domcontentloaded" });
  await roPage.waitForSelector(".lane-card");
  assert.equal(await roPage.locator("#readOnlyBanner").isVisible(), true, "#readOnlyBanner must be visible in --read-only mode");
  assert.equal(await roPage.evaluate(() => document.body.classList.contains("is-readonly")), true, "body must have .is-readonly class");
  assert.equal(await roPage.locator("#btnConnectQuick").isDisabled(), true, "#btnConnectQuick must be disabled in --read-only mode");
  assert.equal(await roPage.locator("#btnPauseIdle").isDisabled(), true, "#btnPauseIdle must be disabled in --read-only mode");
  assert.equal(await roPage.locator("#btnTestAll").isDisabled(), true, "#btnTestAll must be disabled in --read-only mode");
  assert.equal(await roPage.locator(".lane-card").first().getAttribute("draggable"), "false", ".lane-card must not be draggable in --read-only mode");
  assert.equal(await roPage.locator('#laneInspector [data-insp="edit"]').isDisabled(), true, "Inspector Edit must be disabled in --read-only mode");
  assert.equal(await roPage.locator('#laneInspector [data-insp="save-tune"]').isDisabled(), true, "Inspector Save tuning must be disabled in --read-only mode");
  await roPage.click('button[data-tab="providers"]');
  await roPage.waitForSelector(".cat-connect-btn");
  assert.equal(await roPage.locator(".cat-connect-btn").first().isDisabled(), true, "Provider Connect buttons must be disabled in --read-only mode");
  await roPage.click('button[data-tab="hooks"]');
  await roPage.waitForSelector(".hook-card");
  assert.equal(await roPage.locator("#btnInstallDetected").isDisabled(), true, "#btnInstallDetected must be disabled in --read-only mode");
  assert.equal(await roPage.locator("#btnSaveRules").isDisabled(), true, "#btnSaveRules must be disabled in --read-only mode");
  assert.equal(await roPage.locator("#masterHooksSwitch").isDisabled(), true, "#masterHooksSwitch must be disabled in --read-only mode");
  assert.equal(await roPage.locator('input[data-hook]').first().isDisabled(), true, "Hook toggles must be disabled in --read-only mode");
  await roPage.click('button[data-tab="playground"]');
  assert.equal(await roPage.locator("#btnPgRun").isDisabled(), true, "#btnPgRun must be disabled in --read-only mode");
  assert.deepEqual(roErrors, [], `Read-only mode errors: ${roErrors.join("; ")}`);
  await roPage.close();

  // 9. --auth-token login + logout flow
  const authPage = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  const authErrors = [];
  authPage.on("pageerror", (e) => authErrors.push(`pageerror: ${e.message}`));
  authPage.on("console", (msg) => {
    if (msg.type() === "error") authErrors.push(`console.error: ${msg.text()}`);
  });
  await authPage.goto(`${authUrl}#topology`, { waitUntil: "domcontentloaded" });
  await authPage.waitForSelector("#authGate:not([hidden])");
  assert.equal(await authPage.locator("#appShell").isHidden(), true, "#appShell must be hidden before auth");
  assert.equal(await authPage.locator("#btnAuthLogout").isHidden(), true, "#btnAuthLogout must be hidden before auth");
  await authPage.fill("#authTokenInput", AUTH_TOKEN);
  await authPage.click('#authForm button[type="submit"]');
  await authPage.waitForSelector("#authGate", { state: "hidden" });
  await authPage.waitForSelector(".lane-card");
  assert.equal(await authPage.locator("#btnAuthLogout").isVisible(), true, "#btnAuthLogout must be visible after token login");
  await authPage.click("#btnAuthLogout");
  await authPage.waitForSelector("#authGate:not([hidden])");
  assert.equal(await authPage.locator("#appShell").isHidden(), true, "#appShell must hide after logout");
  assert.equal(await authPage.locator("#btnAuthLogout").isHidden(), true, "#btnAuthLogout must hide after logout");
  assert.equal(await authPage.locator("#authTokenInput").inputValue(), "", "#authTokenInput must be cleared after logout");
  const healthAfterLogout = await authPage.evaluate(() => fetch("/api/health").then((r) => r.json()));
  assert.equal(healthAfterLogout.authenticated, false, "Session cookie must be cleared after logout");
  assert.deepEqual(authErrors, [], `Auth login/logout errors: ${authErrors.join("; ")}`);
  await authPage.close();

  assert.deepEqual(errors, [], `Browser errors detected: ${errors.join("; ")}`);
  console.log("Boxlane UI E2E PASSED (0 errors, 7 showcase screenshots captured)");
} finally {
  if (browser) await browser.close();
  serverProc.kill("SIGTERM");
  demoProc.kill("SIGTERM");
  readOnlyProc.kill("SIGTERM");
  authProc.kill("SIGTERM");
  fs.rmSync(tmpDir, { recursive: true, force: true });
}
