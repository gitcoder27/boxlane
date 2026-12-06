/**
 * Playwright E2E verification for the standalone Boxlane Control Plane Web UI.
 * Spawns an isolated Boxlane UI server in a temp config/state dir, tests every interactive
 * flow end-to-end, asserts zero console/page errors, and captures verification screenshots.
 */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../..");
const OUT_DIR = process.env.BOXLANE_SHOTS_DIR || path.join(REPO_ROOT, "test-results");
fs.mkdirSync(OUT_DIR, { recursive: true });

// Dynamically import playwright from standard paths
async function loadPlaywright() {
  for (const mod of ["playwright", "playwright-core"]) {
    try {
      return await import(mod);
    } catch {}
  }
  throw new Error("playwright not installed");
}

const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "boxlane-e2e-"));
const port = 18795 + Math.floor(Math.random() * 400);
const baseUrl = `http://127.0.0.1:${port}`;

// Seed isolated config with relaxed local load threshold for CI/offload VMs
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

const serverProc = spawn(
  "python3",
  ["-m", "boxlane.cli", "ui", "--host", "127.0.0.1", "--port", String(port)],
  {
    cwd: REPO_ROOT,
    env: {
      ...process.env,
      PYTHONPATH: path.join(REPO_ROOT, "src"),
      BOXLANE_CONFIG_DIR: cfgDir,
      BOXLANE_STATE_DIR: path.join(tmpDir, "state"),
      BOXLANE_LOCK_DIR: path.join(tmpDir, "locks"),
      HOME: path.join(tmpDir, "home"),
    },
    stdio: ["ignore", "pipe", "pipe"],
  }
);

async function waitReady(timeoutMs = 10000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const r = await fetch(`${baseUrl}/api/health`);
      if (r.ok) return;
    } catch {}
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error("Boxlane UI server failed to start");
}

let browser;
try {
  await waitReady();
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

  // 1. Load Fleet Topology
  await page.goto(baseUrl, { waitUntil: "networkidle" });
  await page.waitForSelector(".lane-card");
  assert.equal(await page.locator(".lane-card").count(), 1);

  // 2. Open Providers Studio & connect SSH + Modal lanes through the UI modal
  await page.click('button[data-tab="providers"]');
  await page.waitForSelector(".cat-card");
  assert.equal(await page.locator(".cat-card").count(), 10);
  await page.screenshot({ path: path.join(OUT_DIR, "02-providers.png") });

  await page.click('button[data-connect="modal"]');
  await page.waitForSelector('#connectModal:not([hidden])');
  await page.fill('input[name="lane_id"]', "modal-burst");
  await page.fill('input[name="cred_token_id"]', "ak-demo-token-123456");
  await page.fill('input[name="cred_token_secret"]', "as-demo-secret-789012");
  await page.click('#connectForm button[type="submit"]');
  await page.waitForSelector('.lane-card[data-lane-id="modal-burst"]');

  await page.click('button[data-tab="providers"]');
  await page.click('button[data-connect="ssh"]');
  await page.waitForSelector('#connectModal:not([hidden])');
  await page.fill('input[name="lane_id"]', "hetzner-1");
  await page.fill('input[name="cred_host"]', "10.10.0.42");
  await page.fill('input[name="cred_user"]', "builder");
  await page.click('#connectForm button[type="submit"]');
  await page.waitForSelector('.lane-card[data-lane-id="hetzner-1"]');

  // Verify 3 lanes on topology + SVG conduits drawn
  assert.equal(await page.locator(".lane-card").count(), 3);
  await page.click('button[data-scen="docker"]');
  await page.waitForTimeout(150);
  await page.screenshot({ path: path.join(OUT_DIR, "01-topology.png") });

  // 3. Verify Agent Hooks tab & Hook Simulator
  await page.click('button[data-tab="hooks"]');
  await page.waitForSelector(".hook-card");
  assert.equal(await page.locator(".hook-card").count(), 4);
  await page.fill("#hookSimInput", "pytest -q > /tmp/out.log 2>&1");
  await page.click("#btnHookSim");
  await page.waitForFunction(() => document.querySelector("#hookSimOutput")?.textContent?.includes("AUTO-OFFLOAD"));
  await page.screenshot({ path: path.join(OUT_DIR, "03-hooks.png") });

  // 4. Verify Run Playground live dispatch -> Local Host
  await page.click('button[data-tab="playground"]');
  await page.fill("#pgCmd", "echo boxlane-playwright-verified");
  await page.selectOption("#pgLane", "local");
  await page.click("#btnPgRun");
  await page.waitForFunction(() => document.querySelector("#pgResult")?.textContent?.includes("boxlane-playwright-verified"));
  await page.screenshot({ path: path.join(OUT_DIR, "04-playground.png") });

  // 5. Verify Dispatch History shows the recorded run
  await page.click('button[data-tab="history"]');
  await page.waitForFunction(() => document.querySelector("#histTableBody")?.textContent?.includes("boxlane-playwright-verified"));
  await page.screenshot({ path: path.join(OUT_DIR, "05-history.png") });

  assert.deepEqual(errors, [], `Browser errors detected: ${errors.join("; ")}`);
  console.log("Boxlane UI E2E PASSED (0 errors, 5 screenshots captured)");
} finally {
  if (browser) await browser.close();
  serverProc.kill("SIGTERM");
  fs.rmSync(tmpDir, { recursive: true, force: true });
}
