/**
 * Round-3 Playwright E2E verification for Boxlane Control Plane Web UI (T-BOX-16).
 * Verifies:
 *  1. System Doctor drawer live `/api/doctor` diagnostics (warnings, credential perms,
 *     hooks JSON integrity, tripped circuit breakers) + per-breaker Reset & `--read-only` disable.
 *  2. Inspector per-instance breaker reason + cooldown badge & `topoSig` reactivity.
 *  3. Route failure `scen.reason` in `#scenarioSummary` and `sim.reason` in `#pgRoutePreview`.
 *  4. Non-destructive Playground Cancel preserving streamed stdout + `CANCELLED` pill,
 *     and bounded DOM chunk growth with truncation notice on huge streams.
 *  5. History `unrouted_runs` KPI & `none` / removed lane filter options.
 *  6. `--demo` Doctor drawer isolation + zero `pageerror`, zero `console.error`,
 *     and zero horizontal overflow on desktop (1280x800) and mobile (390x844).
 */
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import fs from "node:fs";
import { createRequire } from "node:module";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../..");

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
  const nodePaths = [
    ...(process.env.NODE_PATH || "").split(path.delimiter).filter(Boolean),
    path.join(os.tmpdir(), "boxlane-pw-core", "node_modules"),
    "/tmp/pw/node_modules",
  ];
  for (const dir of nodePaths) {
    for (const mod of ["playwright", "playwright-core"]) {
      try {
        return req(path.join(dir, mod));
      } catch {}
    }
  }
  const pwDir = path.join(os.tmpdir(), "boxlane-pw-core");
  fs.mkdirSync(pwDir, { recursive: true });
  execFileSync("npm", ["--prefix", pwDir, "install", "--no-save", "--no-audit", "--no-fund", "playwright-core"], {
    stdio: "ignore",
  });
  return req(path.join(pwDir, "node_modules", "playwright-core"));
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

async function checkNoHorizontalOverflow(page, label) {
  const overflow = await page.evaluate(() => {
    const sw = document.documentElement.scrollWidth;
    const iw = window.innerWidth;
    if (sw <= iw) return null;
    const offenders = Array.from(document.querySelectorAll("*"))
      .filter((el) => el.getBoundingClientRect().right > iw + 1)
      .slice(0, 6)
      .map((el) => `${el.tagName}.${el.className}#${el.id}:${Math.round(el.getBoundingClientRect().right)}`);
    return { sw, iw, offenders };
  });
  assert.equal(overflow, null, `Horizontal overflow on ${label}: ${JSON.stringify(overflow)}`);
}

const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "boxlane-e2e-r3-"));
const [port, roPort, demoPort] = await allocateFreePorts(3);
const baseUrl = `http://127.0.0.1:${port}`;
const roUrl = `http://127.0.0.1:${roPort}`;
const demoUrl = `http://127.0.0.1:${demoPort}`;

const cfgDir = path.join(tmpDir, "config");
const credsDir = path.join(cfgDir, "credentials");
const stateDir = path.join(tmpDir, "state");
const roStateDir = path.join(tmpDir, "state-ro");
const lockDir = path.join(tmpDir, "locks");
const roLockDir = path.join(tmpDir, "locks-ro");
const homeDir = path.join(tmpDir, "home");

fs.mkdirSync(credsDir, { recursive: true, mode: 0o700 });
fs.mkdirSync(stateDir, { recursive: true });
fs.mkdirSync(roStateDir, { recursive: true });
fs.mkdirSync(lockDir, { recursive: true });
fs.mkdirSync(roLockDir, { recursive: true });
fs.mkdirSync(path.join(homeDir, ".claude"), { recursive: true });

// Seed valid Claude settings JSON so Doctor drawer verifies agent hooks integrity
fs.writeFileSync(path.join(homeDir, ".claude", "settings.json"), JSON.stringify({ hooks: {} }, null, 2));

// Seed routing.json with 1 SSH lane (max_timeout_sec=600) + 1 local lane (max_timeout_sec=600)
fs.writeFileSync(
  path.join(cfgDir, "routing.json"),
  JSON.stringify({
    version: 1,
    lanes: [
      {
        id: "ssh-box",
        provider: "ssh",
        label: "Hetzner SSH Box",
        enabled: true,
        host: "10.10.0.42",
        user: "builder",
        max_timeout_sec: 600,
        supports_docker: true,
        supports_browser: false,
        browser_slots: 0,
        job_slots: 2,
      },
      {
        id: "local",
        provider: "local",
        label: "Local Host",
        enabled: true,
        max_timeout_sec: 600,
        supports_docker: false,
        supports_browser: true,
        browser_slots: 1,
        job_slots: 2,
        spillover_max_load: 99.0,
        min_free_ram_gib: 0.05,
      },
    ],
  })
);

// Seed a permissive credential file (0o644) to verify Doctor credential-permission warning audit
const credFile = path.join(credsDir, "ssh-ssh-box.json");
fs.writeFileSync(credFile, JSON.stringify({ host: "10.10.0.42", user: "builder" }));
fs.chmodSync(credFile, 0o644);

// Seed a tripped circuit breaker for ssh:ssh-box in both live & read-only isolated lock dirs
const nowSec = Math.floor(Date.now() / 1000);
const seededHealth = {
  "ssh:ssh-box": {
    ok: false,
    ts: nowSec,
    until: nowSec + 300,
    fails: 2,
    reason: "ssh handshake timeout",
  },
};
fs.writeFileSync(path.join(lockDir, "health.json"), JSON.stringify(seededHealth));
fs.writeFileSync(path.join(roLockDir, "health.json"), JSON.stringify(seededHealth));

// Seed one removed-lane historical event so #histLaneFilter also tests removed lanes
const seededEvent = {
  ts: nowSec - 60,
  ok: true,
  rc: 0,
  lane_id: "old-e2b",
  provider: "e2b",
  instance: "sbx-1",
  workload: "test",
  duration_sec: 2.5,
  wait_sec: 0.1,
  cmd: "pytest -q",
  cwd: "/tmp/demo-proj",
  project: "demo-proj",
  pinned: false,
  skipped: [],
  source: "router",
};
fs.writeFileSync(path.join(stateDir, "events.jsonl"), JSON.stringify(seededEvent) + "\n");

const baseEnv = {
  ...process.env,
  PYTHONPATH: path.join(REPO_ROOT, "src"),
  BOXLANE_CONFIG_DIR: cfgDir,
  BOXLANE_STATE_DIR: stateDir,
  BOXLANE_LOCK_DIR: lockDir,
  XDG_CONFIG_HOME: path.join(tmpDir, "xdg-cfg"),
  XDG_STATE_HOME: path.join(tmpDir, "xdg-state"),
  HOME: homeDir,
};

const roEnv = {
  ...baseEnv,
  BOXLANE_STATE_DIR: roStateDir,
  BOXLANE_LOCK_DIR: roLockDir,
};

const serverProc = spawn("python3", ["-m", "boxlane.cli", "ui", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: REPO_ROOT,
  env: baseEnv,
  stdio: ["ignore", "pipe", "pipe"],
});

const roProc = spawn("python3", ["-m", "boxlane.cli", "ui", "--host", "127.0.0.1", "--port", String(roPort), "--read-only"], {
  cwd: REPO_ROOT,
  env: roEnv,
  stdio: ["ignore", "pipe", "pipe"],
});

const demoProc = spawn("python3", ["-m", "boxlane.cli", "ui", "--host", "127.0.0.1", "--port", String(demoPort), "--demo"], {
  cwd: REPO_ROOT,
  env: baseEnv,
  stdio: ["ignore", "pipe", "pipe"],
});

let browser;
try {
  await Promise.all([waitReady(baseUrl), waitReady(roUrl), waitReady(demoUrl)]);
  const { chromium } = await loadPlaywright();
  const execPath = findChromiumExecutable();
  browser = await chromium.launch({
    headless: true,
    ...(execPath ? { executablePath: execPath } : {}),
  });

  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  page.on("console", (msg) => {
    if (msg.type() === "error") errors.push(`console.error: ${msg.text()}`);
  });

  // ------------------------------------------------------------------
  // 1. Inspector per-instance health (reason + cooldown) & scen.reason
  // ------------------------------------------------------------------
  await page.goto(`${baseUrl}#topology`, { waitUntil: "domcontentloaded" });
  await page.evaluate(() => document.fonts.ready);
  await page.waitForSelector('.lane-card[data-lane-id="ssh-box"]');

  // Select ssh-box lane and verify Inspector renders per-instance breaker reason + cooldown
  await page.click('.lane-card[data-lane-id="ssh-box"]');
  await page.waitForSelector("#laneInspector .instance-row.is-tripped");
  const inspText = await page.locator("#laneInspector").textContent();
  assert.ok(inspText.includes("ssh handshake timeout"), `Inspector missing instance breaker reason: ${inspText}`);
  assert.ok(/cooldown\s+\d+s/i.test(inspText), `Inspector missing instance cooldown badge: ${inspText}`);

  // Trigger 12m Long scenario (720s > 600s max on both lanes) -> verify scen.reason in #scenarioSummary
  await page.click('button[data-scen="long"]');
  await page.waitForFunction(() => (document.querySelector("#scenarioSummary")?.textContent || "").includes("No eligible lane"));
  const scenSummaryTxt = await page.locator("#scenarioSummary").textContent();
  assert.ok(
    scenSummaryTxt.includes("timeout 720s > 600s"),
    `Expected scen.reason in #scenarioSummary, got: ${scenSummaryTxt}`
  );
  await page.click("#btnLiveMode");

  // ------------------------------------------------------------------
  // 2. System Doctor Drawer: live /api/doctor warnings, creds, hooks, per-breaker Reset
  // ------------------------------------------------------------------
  await page.click("#hostPill");
  await page.waitForSelector("#detailModal:not([hidden])");
  await page.waitForSelector("#doctorWarnings");
  await page.waitForSelector("#doctorBreakers");
  await page.waitForSelector("#doctorCredentials");
  await page.waitForSelector("#doctorHooks");

  const docWarnTxt = await page.locator("#doctorWarnings").textContent();
  assert.ok(docWarnTxt.includes("ssh:ssh-box"), `Doctor warnings missing tripped breaker: ${docWarnTxt}`);
  assert.ok(docWarnTxt.includes("0o644") || docWarnTxt.includes("permissive mode"), `Doctor warnings missing permissive cred warning: ${docWarnTxt}`);

  const docCredTxt = await page.locator("#doctorCredentials").textContent();
  assert.ok(docCredTxt.includes("ssh-ssh-box.json") && docCredTxt.includes("0o644"), `Doctor credentials section missing 0o644 file: ${docCredTxt}`);

  const docHooksTxt = await page.locator("#doctorHooks").textContent();
  assert.ok(docHooksTxt.includes("Claude Code") && docHooksTxt.includes("Valid JSON"), `Doctor hooks section missing Claude Code JSON status: ${docHooksTxt}`);

  const breakerRow = page.locator('#doctorBreakers .doctor-breaker-row[data-breaker-key="ssh:ssh-box"]');
  await breakerRow.waitFor({ state: "visible" });
  const breakerTxt = await breakerRow.textContent();
  assert.ok(breakerTxt.includes("ssh handshake timeout"), `Breaker row missing reason: ${breakerTxt}`);
  assert.ok(/cooldown\s+\d+s/i.test(breakerTxt), `Breaker row missing cooldown: ${breakerTxt}`);

  // Desktop zero overflow with Doctor drawer open
  await checkNoHorizontalOverflow(page, "desktop-doctor");

  // Click per-breaker Reset button -> clears in both Doctor drawer and Topology/Inspector
  const resetBtn = page.locator('#doctorBreakers button[data-reset-breaker-lane="ssh-box"]');
  assert.equal(await resetBtn.isDisabled(), false, "Per-breaker Reset button should be enabled in live mode");
  await resetBtn.click();
  await page.waitForFunction(() => (document.querySelector("#doctorBreakers")?.textContent || "").includes("No tripped circuit breakers"));
  await page.click("#detailClose");
  await page.waitForSelector("#detailModal", { state: "hidden" });

  // Verify Topology & Inspector updated after breaker reset (no more tripped instance row)
  await page.waitForFunction(() => !document.querySelector("#laneInspector .instance-row.is-tripped"));

  // ------------------------------------------------------------------
  // 3. Playground route failure reason + unrouted rc=125 run + live Cancel preservation
  // ------------------------------------------------------------------
  await page.click('button[data-tab="playground"]');
  await page.waitForSelector("#pgCmd");

  // Trigger ineligible timeout (1200s > 600s max on all lanes) -> verify sim.reason in #pgRoutePreview
  await page.fill("#pgCmd", "echo unrouted-r3-check");
  await page.fill("#pgTimeout", "1200");
  await page.dispatchEvent("#pgTimeout", "change");
  await page.waitForFunction(() => (document.querySelector("#pgRoutePreview")?.textContent || "").includes("timeout 1200s > 600s"));
  const pgPreviewTxt = await page.locator("#pgRoutePreview").textContent();
  assert.ok(pgPreviewTxt.includes("No eligible lane"), `Expected No eligible lane in preview, got: ${pgPreviewTxt}`);
  assert.ok(pgPreviewTxt.includes("timeout 1200s > 600s"), `Expected sim.reason in preview, got: ${pgPreviewTxt}`);

  // Dispatch the ineligible command -> records an unrouted rc=125 run in History
  await page.click("#btnPgRun");
  await page.waitForFunction(() => (document.querySelector("#pgResult")?.textContent || "").includes("EXIT 125"));

  // Now run a live streaming command on local and Cancel mid-stream -> verify output preserved + CANCELLED pill
  await page.fill("#pgTimeout", "60");
  await page.selectOption("#pgLane", "local");
  await page.fill(
    "#pgCmd",
    `python3 -u -c 'import time; print("cancel-preserve-alpha", flush=True); print("cancel-preserve-beta", flush=True); time.sleep(25)'`
  );
  await page.click("#btnPgRun");
  await page.waitForFunction(() => (document.querySelector("#pgStdout")?.textContent || "").includes("cancel-preserve-beta"));
  await page.waitForSelector("#btnPgCancel:not([hidden])");
  await page.click("#btnPgCancel");
  await page.waitForSelector("#pgExecMeta .status-pill.warn");
  await page.waitForSelector("#btnPgCancel", { state: "hidden" });

  const cancelPillTxt = (await page.locator("#pgExecMeta .status-pill.warn").textContent()).trim();
  assert.equal(cancelPillTxt, "CANCELLED", `Expected CANCELLED pill, got: ${cancelPillTxt}`);
  const preservedStdout = await page.locator("#pgStdout").textContent();
  assert.ok(preservedStdout.includes("cancel-preserve-alpha"), `Streamed line 1 wiped on cancel: ${preservedStdout}`);
  assert.ok(preservedStdout.includes("cancel-preserve-beta"), `Streamed line 2 wiped on cancel: ${preservedStdout}`);
  assert.equal(await page.locator("#pgExecBody .pg-cancel-footer").isVisible(), true, "Cancellation footer must be visible");

  // Verify bounded DOM chunk cap (2000 nodes max + truncation notice) via synthetic 2,300-chunk stream
  await page.route("**/api/run/stream", async (route) => {
    const lines = [
      JSON.stringify({ type: "start", run_id: "pg_bound_test" }),
      JSON.stringify({ type: "phase", phase: "executing" }),
      JSON.stringify({ type: "meta", lane_id: "local", provider: "local", instance: "local", skipped: [] }),
    ];
    for (let i = 1; i <= 2300; i += 1) {
      lines.push(JSON.stringify({ type: "chunk", stream: "stdout", text: `\x1b[32mline-${i}\x1b[0m\n` }));
    }
    lines.push(JSON.stringify({ type: "phase", phase: "done" }));
    lines.push(JSON.stringify({ type: "done", ok: true, rc: 0, lane_id: "local", provider: "local", instance: "local", duration_sec: 0.2 }));
    await route.fulfill({
      status: 200,
      contentType: "application/x-ndjson; charset=utf-8",
      body: lines.join("\n") + "\n",
    });
  });
  await page.fill("#pgCmd", "echo bounded-chunks-test");
  await page.click("#btnPgRun");
  await page.waitForFunction(() => (document.querySelector("#pgStdout")?.textContent || "").includes("line-2300"));
  const boundCheck = await page.evaluate(() => {
    const el = document.getElementById("pgStdout");
    return {
      nodes: el ? el.childNodes.length : 0,
      hasNotice: Boolean(el?.querySelector(".pg-trunc-notice")),
      noticeText: el?.querySelector(".pg-trunc-notice")?.textContent || "",
      hasTail: (el?.textContent || "").includes("line-2300"),
    };
  });
  await page.unroute("**/api/run/stream");
  assert.ok(boundCheck.nodes <= 2000, `Expected #pgStdout childNodes <= 2000, got ${boundCheck.nodes}`);
  assert.equal(boundCheck.hasNotice, true, "Expected .pg-trunc-notice when stream exceeds 2000 nodes");
  assert.equal(boundCheck.hasTail, true, "Expected latest output line to remain visible after trimming");

  // ------------------------------------------------------------------
  // 4. History: unrouted_runs KPI & `none` / removed lane filter
  // ------------------------------------------------------------------
  await page.click('button[data-tab="history"]');
  await page.waitForSelector("#histUnroutedKpi");
  const unroutedKpiTxt = await page.locator("#histUnroutedKpi").textContent();
  assert.ok(unroutedKpiTxt.includes("Unrouted") && unroutedKpiTxt.includes("1"), `Unexpected #histUnroutedKpi text: ${unroutedKpiTxt}`);

  const filterOptions = await page.evaluate(() =>
    Array.from(document.querySelectorAll("#histLaneFilter option")).map((o) => ({ value: o.value, label: o.textContent }))
  );
  assert.ok(
    filterOptions.some((o) => o.value === "none" && o.label.includes("Unrouted")),
    `#histLaneFilter missing 'none' option: ${JSON.stringify(filterOptions)}`
  );
  assert.ok(
    filterOptions.some((o) => o.value === "old-e2b" && o.label.includes("(removed)")),
    `#histLaneFilter missing removed lane option: ${JSON.stringify(filterOptions)}`
  );

  // Filter by `none` -> only unrouted run remains in #histTableBody
  await page.selectOption("#histLaneFilter", "none");
  await page.waitForFunction(() => {
    const rows = document.querySelectorAll("#histTableBody tr[data-hist-idx]");
    return rows.length === 1 && (rows[0].textContent || "").includes("unrouted-r3-check");
  });
  assert.equal(await page.locator("#histLaneFilter").inputValue(), "none", "#histLaneFilter must preserve 'none' selection");

  // Check zero horizontal overflow on desktop (1280x800) and mobile (390x844) across tabs
  await checkNoHorizontalOverflow(page, "desktop-history");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(180);
  await checkNoHorizontalOverflow(page, "mobile-history");
  await page.click('.mob-nav-btn[data-tab="playground"]');
  await page.waitForTimeout(180);
  await checkNoHorizontalOverflow(page, "mobile-playground");
  await page.click('.mob-nav-btn[data-tab="topology"]');
  await page.waitForTimeout(180);
  await checkNoHorizontalOverflow(page, "mobile-topology");
  await page.keyboard.press("Control+k");
  await page.waitForSelector("#cmdPalette:not([hidden])");
  await page.fill("#cmdPaletteInput", "System Doctor");
  await page.keyboard.press("Enter");
  await page.waitForSelector("#detailModal:not([hidden])");
  await page.waitForTimeout(180);
  await checkNoHorizontalOverflow(page, "mobile-doctor");
  await page.click("#detailClose");
  await page.waitForSelector("#detailModal", { state: "hidden" });

  // ------------------------------------------------------------------
  // 5. Read-only mode: Doctor drawer per-breaker Reset button is disabled
  // ------------------------------------------------------------------
  const roPage = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const roErrors = [];
  roPage.on("pageerror", (e) => roErrors.push(`pageerror: ${e.message}`));
  roPage.on("console", (msg) => {
    if (msg.type() === "error") roErrors.push(`console.error: ${msg.text()}`);
  });
  await roPage.goto(`${roUrl}#topology`, { waitUntil: "domcontentloaded" });
  await roPage.waitForSelector('.lane-card[data-lane-id="ssh-box"]');
  await roPage.click("#hostPill");
  await roPage.waitForSelector('#doctorBreakers button[data-reset-breaker-lane="ssh-box"]');
  assert.equal(
    await roPage.locator('#doctorBreakers button[data-reset-breaker-lane="ssh-box"]').isDisabled(),
    true,
    "Per-breaker Reset button must be disabled in --read-only mode"
  );
  assert.equal(
    await roPage.locator("#btnResetAllBreakers").isDisabled(),
    true,
    "Reset all breakers button must be disabled in --read-only mode"
  );
  assert.deepEqual(roErrors, [], `Read-only Doctor errors: ${roErrors.join("; ")}`);
  await roPage.close();

  // ------------------------------------------------------------------
  // 6. Demo mode: Doctor drawer loads isolated /api/doctor cleanly
  // ------------------------------------------------------------------
  const demoPage = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  const demoErrors = [];
  demoPage.on("pageerror", (e) => demoErrors.push(`pageerror: ${e.message}`));
  demoPage.on("console", (msg) => {
    if (msg.type() === "error") demoErrors.push(`console.error: ${msg.text()}`);
  });
  await demoPage.goto(`${demoUrl}#topology`, { waitUntil: "domcontentloaded" });
  await demoPage.waitForSelector(".lane-card");
  await demoPage.click("#hostPill");
  await demoPage.waitForSelector("#doctorWarnings");
  const demoDocTxt = await demoPage.locator("#detailBody").textContent();
  assert.ok(demoDocTxt.includes("All system checks passed"), `Expected clean demo Doctor report, got: ${demoDocTxt}`);
  assert.ok(demoDocTxt.includes("0o600"), `Expected synthetic 0o600 demo credentials in Doctor drawer`);
  await checkNoHorizontalOverflow(demoPage, "desktop-demo-doctor");
  assert.deepEqual(demoErrors, [], `Demo Doctor errors: ${demoErrors.join("; ")}`);
  await demoPage.close();

  assert.deepEqual(errors, [], `Browser errors detected: ${errors.join("; ")}`);
  console.log("Boxlane Round-3 UI E2E PASSED (0 errors, all T-BOX-16 checks verified)");
} finally {
  if (browser) await browser.close();
  serverProc.kill("SIGTERM");
  roProc.kill("SIGTERM");
  demoProc.kill("SIGTERM");
  fs.rmSync(tmpDir, { recursive: true, force: true });
}
