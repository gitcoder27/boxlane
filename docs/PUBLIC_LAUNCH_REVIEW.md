# Boxlane — Comprehensive Product, Frontend & Global Public Launch Review

**Review Scope:** Full-stack user-facing audit of the Boxlane Control Plane Web UI (`index.html`, `style.css`, `app.js`), REST API (`server.py`), routing/telemetry/hooks backend (`router.py`, `gate.py`, `ledger.py`, `config.py`, `slots.py`, `sync.py`, all 10 provider drivers), and public launch packaging (`README.md`, `pyproject.toml`, `deploy/`, `docs/screenshots/`).  
**Live Inspection:** Tested interactively on a real 10-lane production-scale fleet (with active jobs, budgets, hooks, and 50+ history runs) across Desktop (`1280×800`), Wide Desktop (`1400×900` reference captures), and Mobile (`390×844`) viewports.

---

## 1. Executive Summary & Readiness Scorecard

Boxlane already has a **genuinely strong technical core and disciplined visual foundation**. Unlike typical AI-generated dashboards, it avoided neon gradient clutter, shipped self-hosted `Geist` + `Geist Mono` typography, built bespoke 24×24 geometric SVG provider/agent marks, kept zero mandatory runtime dependencies, and backs the UI with real engineering (kernel `flock(2)` slot management, exclusive browser locks, circuit breakers, `chmod 600` credential vault, and `PreToolUse` command rewriting).

However, **between "solid internal power-user dashboard" and "best-in-class global public launch portal," there is a clear gap** across five areas:

1. **Real-world scale exposes severe layout & data bugs:** On a live 10-lane fleet, the Topology stage leaves an enormous dead-space chasm on the left, tangles Bezier conduits vertically, buries running jobs 1,450px below the fold, clips the Inspector off 800px viewports, and explodes Dispatch History to 6,073px tall with 9 bogus `pinned to local` spillover pills per row.
2. **Critical CRUD & workflow dead-ends:** Users cannot edit an existing lane's credentials/VMs/budget, cannot test a connection before saving, silently overwrite existing lanes when adding a second lane of the same provider, hit broken Inspector operations (`Pause VM` / `Prune cache` on drivers that don't implement them), and get synchronous blocking output in a Playground that promises "stream output."
3. **Cold-start experience is silent:** A brand-new public user lands on a 1-lane `Local Host` screen with zero guided setup, zero auto-detection of existing CLIs/tokens/SSH configs, zero free-tier starter stack blueprints, and no interactive online demo mode.
4. **Visually restrained to the point of feeling clinical:** Boxlane avoided AI slop so strictly that it over-corrected into monochrome rigidity—zero charts/sparklines, identical dark rectangles across all 10 providers, 5-second `innerHTML` wipes that reset SVG animations and hover states, and no light theme.
5. **Public online hosting & accessibility blockers:** Exposing `boxlane ui` beyond `127.0.0.1` currently exposes unauthenticated arbitrary shell execution (`POST /api/run`); keyboard users cannot select any lane card (`0` focusable cards, `0` `<h1>` headings); URL deep-linking doesn't exist; and mobile navigation silently clips `Playground` and `History` off-screen.

### Readiness Scorecard (Current State vs. Public Launch Target)

| Dimension | Current | Target | Key Gap |
|---|---:|---:|---|
| Core Routing Engine & Drivers | 8.5 / 10 | 9.5 / 10 | Missing `pause`/`prune` implementations, Altare/Modal driver mismatches |
| Visual Aesthetic & Brand Craft | 7.0 / 10 | 9.5 / 10 | Clean baseline, but monochrome/static; needs purposeful motion, charts & light theme |
| Multi-Lane Layout & Density | 5.0 / 10 | 9.5 / 10 | Designed for 3 lanes; breaks down visually at 8–10 lanes and on mobile |
| Workflow Completeness (CRUD/Ops) | 5.5 / 10 | 9.5 / 10 | No Edit Lane, no pre-save Test, blocking Playground, no History filters/drawer |
| First-Time Onboarding (FTUE) | 3.5 / 10 | 9.5 / 10 | No setup wizard, no starter stacks, no CLI/SDK readiness scanner, no `--demo` |
| Data Visualization & Insights | 4.5 / 10 | 9.5 / 10 | Flat bars only; no timelines, sparklines, offload savings, or unified spend view |
| Accessibility & Keyboard UX | 4.0 / 10 | 9.5 / 10 | No `<h1>`, non-focusable lane cards, low muted contrast, no focus trap or `⌘K` |
| Public Online Launch & Security | 4.5 / 10 | 9.5 / 10 | No auth/demo gate for remote bind, internal VPS artifacts in repo/screenshots |

---

## 2. Launch-Blocking Bugs & Backend–Frontend Mismatches (Fix First — P0)

Every item below was verified directly in the source code and/or live browser inspection:

| # | Severity | Issue & Evidence | Impact | Recommended Fix |
|---|---|---|---|---|
| 1 | **Critical** | **Fake Spillover Explosion on Pinned/Local Runs** (`src/boxlane/router.py:30-31,116-118`, `ledger.py:151-152`, `app.js:1194-1199`) | Every `boxlane slot test` or Playground pinned run appends `"pinned to local"` for all 9 higher lanes. In our live check, **30 of 50 runs were miscounted as spillovers**, inflating every local row to 154px tall (9 redundant pills) and the History page to 6,073px. | Do not push `"pinned to X"` into `skipped`. Record `pinned: true` separately; render a single compact `pinned` badge in History and exclude pinned runs from failover spillover counts. |
| 2 | **Critical** | **Broken Inspector Buttons for Unimplemented Driver Methods** (`providers/e2b.py:33-34`, `daytona.py:34`, `codespaces.py:45` vs. `base.py:141-145`) | `E2B` advertises `supports_pause=True, supports_prune=True`; `Daytona` and `Codespaces` advertise `supports_prune=True`—yet none implement those methods. Clicking `Pause VM` or `Prune cache` in the UI guaranteed-errors (`"does not support..."`). | Implement the missing methods (`e2b.pause/prune`, `daytona.prune`, `codespaces.prune`) or set metadata flags accurately to match implementation. |
| 3 | **High** | **Silent Lane Overwrite on "Add lane"** (`web/app.js:880`, `config.py:104-108`) | Clicking `Add lane` on an already-connected provider pre-fills `lane_id` with the existing default ID (e.g., `modal`, `ssh-box`, `local`). Submitting silently **overwrites** the existing lane via `upsert_lane()`. | Auto-generate unique next IDs (`ssh-box-2`, `modal-2`), validate uniqueness inline with a clear warning, and separate **Add Lane** from **Edit Lane**. |
| 4 | **High** | **`AltareProvider` Health Key & Provider Identity Bug** (`providers/altare.py:11-57` inheriting `ssh.py`) | `AltareProvider` inherits `SSHProvider.check_ready()` and `run()` with hardcoded `"ssh"` strings. Health records save under `ssh:{id}`, while `fleet_snapshot` and `reset_health` look up `altare:{id}`—so Altare circuit breakers never show or clear in the UI, and history logs Altare runs as `provider="ssh"`. | Replace hardcoded `"ssh"` in `SSHProvider` with `self.meta.kind`. |
| 5 | **High** | **False Green "Ready" Status on Overloaded Host** (`router.py:226-238`, `index.html:60`) | During live inspection, host load spiked to **5.10 on 4 cores** (far above `spillover_max_load: 3.0`), yet the topbar dot remained hardcoded green (`dot-ok`) and Lane #10 `Local` displayed green `ready` even though `LocalProvider.check_ready()` rejects jobs. | Run lightweight readiness evaluation in `fleet_snapshot()` to surface `throttled` / `low runway` / `busy` accurately, and color the topbar host telemetry dot dynamically (emerald / amber / coral). |
| 6 | **High** | **Modal Inline `Job slots` Tuning Silently Ignored** (`providers/modal.py:219,243` vs. `web/app.js:580,624`) | Inspector inline tuning patches `job_slots`, but `ModalProvider` reads `max_slots_per_profile` in `check_ready()` and `run()`, and `Modal.run()` sets `browser_slots=0` while the UI renders `0/16b`. Editing Modal slots in the UI changes display counts without changing runtime concurrency. | Unify `job_slots` / `max_slots_per_profile` in `ModalProvider` and make Inspector inline tuning schema-driven per provider. |
| 7 | **High** | **Synchronous `/api/fleet` Subprocess Blocking & Blank Initial Paint** (`providers/instabox.py:98-129`, `web/app.js:1344`) | Initial `/api/fleet` load stalled **3.5 seconds** (and stalled 1.8–3.4s every 30s on cache expiry) while running sequential `instabox get` subprocesses. Users see an empty blank KPI bar and `"Connecting..."` with zero skeleton loaders. | Move external provider probes to a background refresh thread (stale-while-revalidate), push updates over SSE (`/api/stream`), and render crisp skeleton placeholders on first paint. |
| 8 | **Medium** | **False `browser` Workload Classification** (`ledger.py:17-25,33-43`) | `echo boxlane-playwright-verified` is classified as `browser` in Dispatch History (visible even in `docs/screenshots/history.png`) because `BROWSER_RE` matches substrings anywhere in the command instead of command executables/scripts. | Reuse `gate.py`'s segment-aware command classifier instead of raw substring regexes. |
| 9 | **Medium** | **Misleading `100%` Success Rate with `0` Runs** (`ledger.py:164`) | On a clean install or empty window, History displays `Success rate: 100%` next to `0 succeeded · 0 failed`. | Return `null` when `total == 0` and render `—` in the UI. |
| 10 | **Medium** | **Dead `+ Connect` Button on Providers Tab** (`web/app.js:1231`) | Clicking `+ Connect` in the topbar while already on the Providers tab does nothing. | Open a Quick Connect Provider Picker (or `⌘K` modal) from any tab. |
| 11 | **Medium** | **Unused `settings.auto_offload_hooks` Config Flag** (`config.py:15`, `gate.py`) | `routing.json` initializes `"auto_offload_hooks": true`, but `gate.py` never checks it and the UI exposes no settings panel or toggle. | Wire `gate.py` to honor `settings.auto_offload_hooks` and expose a master pause/resume toggle on Agent Hooks & the topbar. |
| 12 | **Low** | **Hardcoded Version, Path Traversal Edge Case & Personal VPS Defaults** (`index.html:32`, `server.py:81`, `deploy/boxlane-ui.service:17-19`) | `v0.1` is hardcoded in HTML instead of reading `/api/health`; static path check uses `str.startswith()` instead of `Path.is_relative_to()`; `deploy/boxlane-ui.service` hardcodes `WorkingDirectory=%h/apps/boxlane-prod` and port `8796`; `docs/screenshots/*.png` contain `modal · 18c · 395.56G free` and `/tmp/boxlane-e2e-...` paths. | Dynamically inject version, switch to `is_relative_to()`, generalize systemd unit to standard paths & port `8795`, and regenerate public showcase screenshots. |

---

## 3. Screen-by-Screen Deep Review

### 3.1 Global Shell, Navigation & Topbar (`index.html:18-77`, `style.css:155-371`)

**What works:** Single-row floating sticky topbar with subtle blur, animated sliding tab indicator, compact tab counters, and high-contrast inverted primary CTA.

**What needs improvement:**
- **No `<h1>` anywhere in the DOM** (`h1Count: 0` across all 5 tabs). Topology doesn't even have a view heading. Add a clean semantic heading structure.
- **Zero URL hash / History API syncing:** Clicking tabs never updates `window.location.hash`; refreshing always drops the user back on Topology. Deep links like `#providers?cat=cloud-vm`, `#topology?lane=modal`, `#hooks`, `#history?range=24h&status=failed` should work natively with browser Back/Forward.
- **No silent-disconnect recovery:** When `loadFleet({ silent: true })` fails every 5s (e.g., server restarted or network dropped), errors are swallowed silently while the topbar keeps displaying stale metrics and a green dot. Show a clean non-intrusive `"Reconnecting…"` state with retry countdown.
- **Missing global utilities:** There is no **Command Palette (`⌘K`)**, no **Theme Switcher (Dark / Light / System)**, no **Diagnostics / `boxlane doctor` modal**, and no **Global Settings** drawer (default timeout, master hook toggle, polling/SSE status, config file path copy, export/import `routing.json`).
- **Mobile Topbar (`390px`) clips `Playground` and `History` completely off-screen:** As verified at `390×844`, the scrollable `.nav-tabs` bar shows `Topology | Providers | Agent Hooks` with zero right-edge fade gradient, chevron indicator, or bottom mobile tab bar—users on mobile cannot tell the last two tabs exist.

---

### 3.2 Screen 1 — Fleet Topology (`#tab-topology`)

**Live observation on 10 lanes (`1280×800` & `390×844`):**
This is Boxlane's hero screen, and on 3 lanes it looks sharp—but on a real 10-lane fleet it reveals major structural strain:

1. **The Left-Column Black Void & Conduit Spaghetti:**
   - `.hub-col` uses `justify-content: space-between` beside a 1,140px stack of 10 lane cards. Result: the `boxlane run` Dispatch Hub is pinned to the top, the 4-item legend is pushed 1,000px down to the bottom, and **70% of the left column is empty black space** while 10 Bezier curves collapse into a vertical bundle down the left edge of the cards.
   - **Solution:**
     - Make `.dispatch-hub` **sticky** inside the stage (or move the status legend into a compact horizontal key in the stage header!) and upgrade the SVG connector to a **clean machined vertical bus spine with smooth rounded-elbow orthogonal taps** (like a circuit board / audio patchbay), so 10–15 lanes look razor-sharp instead of stretched vertical spaghetti.
     - Add a **Compact / Detailed Density Toggle** (compact 52px single-row rack strips let all 10 lanes fit above the fold on a 1440px display!).
2. **Conduits Only Animate for Simulated Routes, Not REAL Active Jobs:**
   - In our live check, `InstaBox 1` was actively executing a build (`1/2j`), yet the optical pulse only followed the Route Simulator button!
   - **Solution:** Show **real-time traveling data packets** on *every* lane that currently has `active_jobs > 0` (distinct pulse cadence/color from the simulated route preview), so opening Topology immediately *feels alive* when agents are working!
3. **Active Jobs Are Buried 1,450px Below the Fold:**
   - The KPI ribbon says `Active jobs: 1`, but seeing *what* is running or clicking `Stop` requires scrolling past all 10 lane cards.
   - **Solution:** Promote a sleek **Live Running Strip** directly above the Topology Stage whenever `active_jobs.length > 0`, showing live ticking elapsed duration (`01:42`), repo/project name, lane emblem, command preview, **Tail Logs** button, and **Stop** button.
4. **Sticky Inspector Overflows 800px Viewports & Cannot Edit Lanes:**
   - At `1280×800`, the bottom Operations buttons (`Prune cache`, `Remove lane`) clip off the bottom of the screen, and the Inspector has no `max-height` / internal scroll.
   - `Hardware` wraps awkwardly right-aligned (`GiB /data` orphaned on line 2).
   - Multi-instance lanes (Modal's 2 profiles, Freestyle's 2 VMs, E2B's 2 sandboxes) are flattened into aggregate numbers with no per-instance breakdown, health, or per-VM pause/prune buttons.
   - **Missing "Edit Configuration & Credentials" button**—the single biggest daily-driver frustration.
   - On mobile (`<1140px`), tapping a lane card silently updates the Inspector 2,000px below the screen with zero feedback. **Fix:** render Inspector as a **slide-up bottom sheet / drawer** on narrow viewports.
5. **Card Copy Repetition & Visual Noise:**
   - Cards currently repeat the same word three times: `Modal` / `modal · modal · ready`, `Freestyle` / `freestyle · freestyle · ready`. Replace the subtitle with high-signal live context: e.g., `2 profiles · 4 vCPU / 8 GiB` or `fs-offload, fs-offload-2 · <400ms resume` or `10.10.0.42 (builder)`.
   - On `17m X-Long`, long `Skipped: timeout 1000s > 600s` badges wrap onto a second line, causing vertical card jitter. Shorten skip reasons visually (`Timeout >10m`, `No Docker`, `Busy`, `Capped`) with full detail on hover tooltip.
   - `Modal` has `0/16j` slots, but `.slot-pips` caps at 8 pips without showing `×2` or segmented capacity bar.
   - Route readout renders literal ASCII `xlong -> #4 freestyle (freestyle)` instead of formatted `17m X-Long → #4 Freestyle`.
6. **Upgrade Lane Reordering & Simulation Interactivity:**
   - Add **Pointer Drag-and-Drop reordering** with smooth FLIP spring animations (preserving accessible `↑`/`↓` buttons).
   - Expand the **Route Simulator** with a **"Custom…" pill** (toggle Browser + Docker + Timeout slider + CWD) and animate an **80ms/stage decision waterfall** down the cascade when switching scenarios so first-time users immediately grasp how failover works!
   - Add **5-second DOM diffing** instead of `innerHTML` replacement so SVG `animateMotion` pulses never stutter/restart every 5 seconds and user focus/hover is preserved!

---

### 3.3 Screen 2 — Provider Catalog (`#tab-providers`) & Connect Drawer (`#connectModal`)

**What works:** Clean 2-column grid, instant `/` search shortcut, bespoke geometric emblems, clear `chmod 600` trust callout, and well-proportioned slide-over drawer.

**What needs improvement:**
1. **No Onboarding Curations / Starter Blueprints:**
   - A new public user seeing 10 providers asks: *"Which ones should I connect first? Which are actually free?"*
   - **Solution:** Add a collapsible **"Recommended Starter Stacks"** strip at the top of Providers:
     - **Zero-Spend Free Stack ($0/mo):** InstaBox + Freestyle + GitHub Codespaces + Altare
     - **Parallel AI Burst Stack:** Modal ($30/mo credit, 8× burst) + Freestyle (Docker) + E2B ($100 starter credit)
     - **Self-Hosted Sovereign Stack:** Bring Your Own SSH Server (Hetzner / DigitalOcean / Homelab) + Local Fallback
2. **No Environment / Prerequisite Auto-Detection:**
   - Before a user clicks `Connect`, Boxlane should probe local readiness (`GET /api/preflight`) and display tiny honest badges on each card: `CLI detected`, `~/.modal.toml found`, `Needs gh CLI`, or `Needs pip install boxlane[e2b]` (with a 1-click copy command right inside the drawer!).
3. **Missing Filter Counts, Capability Chips & Compare View:**
   - Only `All 10` shows a count; add live counts to all categories (`Cloud VMs 3`, `Sandboxes 2`, etc.).
   - Add toggleable capability filter chips: `Free tier`, `Docker`, `Browser`, `Auto-pause`, `Connected`.
   - Add a **Card Grid / Comparison Matrix toggle** so developers can compare all 10 providers side-by-side (vCPU, RAM, Disk, Cold-Start, Docker, Browser, Auto-Pause, Free Tier, Pricing).
4. **Card Height & Spacing Polish:**
   - On `1280px`, `E2B` wraps its tagline onto 2 lines while `Daytona` stays 1 line, and `Daytona`'s footer (`Browser Auto-pause Provision` + `$100–$200 starter credit...`) nearly collides horizontally. Normalize tagline line-clamping (`2` lines or concise copy) and give the footer clean breathing room.
   - `Local Host` card shouldn't invite users to `"Add lane"` when a `local` lane already exists—change its CTA to `"Configure"` (opening Edit mode on the existing `local` lane!).
5. **Connect / Edit Drawer Overhaul (`#connectModal`):**
   - **Support Edit Mode** (`PATCH /api/lanes/:id`) so users can rotate an expired API key, add/remove Freestyle VMs or E2B sandboxes, change Codespaces repo, or tune budget caps without deleting the lane!
   - **Add "Test Connection" button inside the drawer** before saving, showing live diagnostic feedback (`✓ Authenticated · 2 profiles found · 184ms` or `✗ SSH permission denied — check key path`).
   - **Smart SSH Discovery:** Auto-parse `~/.ssh/config` hosts into a 1-click quick-fill selector and detect existing keys in `~/.ssh/`.
   - **Priority Placement Selector:** Let users choose `"Place at Stage #1 (highest priority)"`, `"Place before Local Host (default)"`, or custom stage.
   - **Guided Post-Save Provisioning:** For providers with `supports_provision=True` (Modal, E2B, Daytona, SSH), offer a seamless Step 2 inside the drawer: **"Provision pre-baked environment now"** with live streaming logs instead of dropping them back to Topology with an unbuilt image/template!
   - **Modal Hygiene:** Add keyboard focus trap, background scroll lock (`overflow: hidden` / `inert`), bottom scroll fade shadow so fields aren't abruptly sliced off (`Remote workspace root` was cut in half at `1280×800`), and unsaved-changes guard.

---

### 3.4 Screen 3 — Agent Hooks (`#tab-hooks`)

**What works:** Instant detection of installed harnesses, clean 2×2 card grid, and a super-useful live Hook Rewrite Simulator with realistic presets.

**What needs improvement:**
1. **Alarming Red `Uninstall` Buttons on Healthy Active Cards:**
   - Having 3 bright red `btn-danger` buttons across healthy installed hooks looks like 3 errors at first glance.
   - **Solution:** Replace with sleek **On/Off status toggle switches** (plus a quiet `Config diff` / `Remove` menu) and add an **"Install All Detected"** + **"Pause All Auto-Offload"** master toggle in the view header (wired to `settings.auto_offload_hooks`).
2. **Ambiguous Status Color for `Detected`:**
   - `OpenCode` shows an amber warning dot (`dot-warn`) for `"Detected"`, visually identical to degraded/capped errors. Use a neutral/ice-blue `"Ready to install"` dot instead.
3. **Trust & Transparency — Preview Config Diff Before Mutating Home Dotfiles:**
   - Security-conscious developers hesitate to let a web button edit `~/.claude/settings.json`. Add a **"Preview JSON diff"** collapsible viewer on each card showing the exact lines Boxlane adds/removes, plus automatic `.bak` backup notice.
4. **Expand Agent Ecosystem Beyond 4 Harnesses:**
   - For a global public launch, developers also use **Cursor**, **Windsurf**, **Gemini CLI**, **Cline / Roo Code**, **Aider**, and **Zed** (plus generic shell integration / `direnv` / shell aliases). Add cards or an "Other Agents & Manual Integration" tab with copy-paste snippets, and verify OpenCode's actual plugin/hook loading instructions (`gate.py:368` currently writes a Claude-schema JSON file to `~/.config/opencode/boxlane-hook.json`).
5. **Upgrade the Hook Rewrite Simulator to a Full "Decision Inspector":**
   - Show the **step-by-step classification trace** (e.g., `1. Preserved trailing sink > /tmp/out.log 2>&1` → `2. Matched HEAVY_OFFLOAD_CMD_RE (pytest)` → `3. No local-only exclusion triggered` → `4. Predicted live route: #1 InstaBox 1`).
   - Highlight the active preset chip, add a **"Test in Playground →"** action button, and add a **Custom Classification Rules** section so users can add custom always-offload commands (e.g., `nx run-many`, `bazel test`, `flutter test`) or always-local patterns directly from the UI!

---

### 3.5 Screen 4 — Run Playground (`#tab-playground`)

**What works:** Clean prompt bar, `Ctrl+Enter` shortcut, quick presets, clear exit code pill + copy output button.

**What needs improvement:**
1. **True Real-Time Streaming Output (SSE), Live Stopwatch & Cancel Button:**
   - The subtitle promises *"inspect lane selection, exit code, timing, and **stream output**"*—but `POST /api/run` blocks synchronously until completion with zero streaming and no way to cancel a stuck command!
   - **Solution:** Implement `POST /api/run/stream` (SSE/NDJSON) that streams every line of stdout/stderr live as it executes, displays an animated **Execution Pipeline Stepper** (`Routing → Syncing 38 files (142 KB) → Waking VM → Running 00:08.4 → Pulling artifacts → Auto-paused`), and wires a live **Cancel (SIGTERM)** button!
2. **ANSI Escape Sequence Color Rendering:**
   - Real tools (`pytest`, `vitest`, `playwright`, `cargo`, `next build`) emit ANSI color codes that currently print as raw `[32m`, `[1m` escape gibberish. Add a tiny, safe (~60 lines, zero-dep, XSS-safe) ANSI-to-HTML formatter + monospace search/wrap toggle inside the terminal viewport.
3. **Pre-Dispatch Route Preview Pill:**
   - Before clicking `Dispatch`, dynamically display which lane `Auto-route` will select based on current toggles (`Browser`, `Docker`, `Timeout`): e.g. `Predicted route: #4 Freestyle (Docker · ≤20m)`.
4. **Expose Full CLI Power (Collapsible Advanced Bar):**
   - `/api/run` already accepts `cwd`, and `boxlane run` supports `--env`, `--install`, `--include`, and `--pull`—none are exposed in Playground!
   - Add a sleek collapsible **Advanced** row: Working Directory (`cwd` with recent repo dropdown), Env Vars (`KEY=VAL`), Dependency Install Mode (`auto / always / never`), Artifact Pull (`--pull playwright-report:./report`), and **"Copy as CLI command"** (`boxlane run --browser --timeout 120 -- ...`).
   - When `--pull` retrieves images/HTML/logs, show **inline artifact thumbnails & download links** right beneath the terminal!
5. **Interactive Playground Utility & Fleet Benchmark Mode:**
   - Right now an empty Playground wastes 350px of empty dark void below the prompt. Populate that space with:
     - **Recent Playground Runs** sidebar/drawer (click to recall command & view output, ↑/↓ arrow history in prompt).
     - **"Fleet Benchmark" Mode**: 1-click button that fans out a quick probe across all ready lanes in parallel and renders a crisp latency + CPU + toolchain comparison table!
   - Detect OS for the shortcut hint (`⌘+Enter` on macOS, `Ctrl+Enter` on Linux/Windows).

---

### 3.6 Screen 5 — Dispatch History & Analytics (`#tab-history`)

**Live observation (`1280×800`, 50 real runs):**
This screen suffered the worst real-world visual degradation during our live test—and represents the biggest opportunity to deliver "wow-factor" visual polish!

1. **Immediate Fix — Clean Failover Provenance:**
   - Eliminating the 9× `pinned to local` pills immediately turns a broken 6,073px vertical wall into a tight, scannable ledger.
   - For genuine multi-hop spillovers (e.g., `#1 busy → #2 low runway → #3 Modal`), render a compact pill (`2 hops`) with an interactive hover/click cascade trace popover instead of wrapping 6 pills inside a table cell.
2. **Add Real Visual Analytics (Pure SVG, Zero Heavy Chart Bloat):**
   - **Dispatch Volume & Outcome Timeline:** Stacked vertical bar chart across the selected window (`1h / 6h / 24h / 7d / 30d`) showing Succeeded (emerald), Failed (coral), and Spillover (amber) runs per time bucket with crosshair hover tooltips.
   - **Hero Value Metric — "Offload Impact & Spend":** Show users the tangible ROI of Boxlane:
     - `% Offloaded to Cloud` (e.g., `64% offloaded · 28m 14s saved off local CPU`)
     - `Est. Spend This Month` aggregated across Modal / E2B / Daytona / Freestyle / Codespaces / Simular
   - **Upgrade Lane Distribution:** Give each lane its own subtle semantic color or provider icon, show `pass / fail` split inside each bar, plus median duration (`p50`) and total compute time formatted human-readably (`17m 43s` instead of `1062.8s`).
   - **Workload Mix Bar:** Horizontal segmented breakdown (`test` / `build` / `browser` / `docker` / `job`)—data already returned by `/api/history` (`by_workload`) and currently thrown away by `app.js`!
3. **Make the Dispatch Table Searchable, Filterable & Inspectable:**
   - Add **Timestamp** column (`3m ago` with exact timestamp tooltip), **Project** badge (already recorded in `events.jsonl`!), and **Source** indicator (`hook`, `cli`, `playground`).
   - Wire up search + facet filter chips (Lane, Status: `All / Failed`, Workload, Source)—backend `/api/history` already accepts `?provider=&lane=`!
   - **Click-to-Inspect Run Detail Drawer:** Clicking any row opens a clean side drawer showing full untruncated command, full `cwd`, `wait_sec`, instance name, complete visual failover chain, and **"Re-run in Playground"** / **"Copy Command"** actions.
   - Add **Export JSON / CSV** and pagination (`Showing 50 of 184 · Load more`).

---

## 4. Visual Design, Animations & Readability Upgrade (Zero AI Slop)

To deliver on *"super visually very pleasing to see, with a lot of visuals, animations, and readability, without any AI slop"*, Boxlane should evolve from **minimal monochrome utilitarian** into **Precision Instrument Craft** (think Linear, Raycast, Vercel Observability, Teenage Engineering, and Stripe Docs).

### 4.1 Explicit Anti-AI-Slop Guardrails
- **NEVER add:** neon purple/magenta/cyan background blobs, floating frosted-glass cards over mesh gradients, generic SaaS hero copy ("Supercharge your workflow with AI!"), icon-in-neon-circle feature checklists, bouncing emoji bursts, or fake animated 3D globes.
- **DO craft:** razor-sharp 1px hairlines, crisp tabular typography, restrained domain-authentic color coding, real physics-based spring motion, interactive telemetry visuals driven by *real data*, and effortless legibility.

### 4.2 High-Impact Visual & Motion Upgrades
1. **Dual-Theme System (Obsidian Dark + Daylight Paper Light):**
   - Keep Obsidian Dark (`#09090b`) as default, and build a genuine **Daylight Light Theme** (`#f7f7f9` warm paper background, `#ffffff` crisp cards, `#e4e4eb` hairlines, deep `#0f1014` ink, forest emerald `#0f8f66` accent) with instant toggle (`T`) and `system` preference support. Essential for a global public product used in bright offices, laptops outdoors, and embedded documentation.
2. **Typography & Contrast Calibration (WCAG AA Pass):**
   - Raise `--ink-3` from `#7d7d8a` to **`#9494a4`** (achieves >5.5:1 contrast on `#15151a` and >5.1:1 on `#1c1c22`).
   - Never fade skipped/disabled lane cards with raw `opacity: 0.45` (which crushes contrast to ~1.6:1). Instead, keep text legible (`--ink-2` / `--ink-3`) and mute only borders, icons, and accents.
   - Add optical breathing room to the KPI ribbon with subtle inline **micro-sparklines** (last 60 ticks of host load & free RAM) and **capacity arc/bar meters** for slots and monthly spend.
3. **Subtle, Disciplined Semantic Color Encoding:**
   - Right now every chart bar, active pill, and connected card is identical flat emerald. Introduce a restrained, high-taste semantic system:
     - **Emerald (`#2ec492`)**: Healthy, ready, passed, offloaded
     - **Sky/Ice (`#5ca8f6`)**: Active streaming execution / Docker capability accent
     - **Amber (`#e5a93c`)**: Throttled, warning load, approaching cap (>75%), local-slot gated
     - **Coral (`#e85d63`)**: Failed, circuit-breaker tripped, critical cap (>95%)
     - **Warm Sand (`#c7a474`)**: BYO SSH / Bare-metal identity accent
4. **Signature Purposeful Animations (All GPU-Accelerated & `prefers-reduced-motion` Safe):**
   - **Live Signal Bus on Topology:** Orthogonal/curved bus traces with smooth **speed-modulated light packets** on lanes with live running jobs, plus a **cascading 80ms/stage radar sweep** whenever you switch Route Simulator scenarios (amber deflection pulse on skipped lanes → emerald lock-on pulse on the winning lane!).
   - **FLIP Spring Transitions on Lane Reorder:** Moving lanes via drag-and-drop or `↑`/`↓` smoothly glides cards into place while morphing SVG bus paths continuously.
   - **Keyed DOM Reconciliation (Zero 5-Second Stutter):** Replace full `innerHTML` re-renders on `/api/fleet` refresh with keyed DOM updates + SSE push so SVG `animateMotion` pulses never reset every 5s and button clicks/hover transitions never drop mid-interaction.
   - **Live Execution Pipeline Beam:** In Playground & Active Jobs, animate a crisp segmented progress indicator across `Route → Sync → Wake → Execute → Pull → Auto-Pause` with real millisecond phase timings.
   - **Animated Tabular Number Transitions:** Smooth short-duration count interpolation when KPI metrics update.
   - **Opt-In Tactile Audio Feedback (Muted by Default):** Optional crisp Web Audio micro-tones (soft relay click on dispatch, subtle harmonic chime when a long suite passes/fails) toggleable in Settings—genuinely fun when running long remote test suites!

---

## 5. Out-of-the-Box Onboarding & Global Public Launch Readiness

### 5.1 First-Time User Experience (Cold Start — 1-Lane Local Host)
Today, a new user running `boxlane ui --open` sees an almost empty screen with just `01 Local Host` and zero instructions. Transform the first 60 seconds:

1. **Interactive "Launch Readiness" Onboarding Card (Auto-Collapses Once Complete):**
   - **Step 1 — Auto-Scan & Connect Your First Worker:** One button (`Scan this machine`) detects existing `~/.ssh/config` hosts, `~/.modal.toml`, `gh` CLI auth, `freestyle`/`instabox` CLIs, and env vars (`E2B_API_KEY`, `DAYTONA_API_KEY`)—or lets the user pick a **"Recommended $0/mo Starter Stack"** card.
   - **Step 2 — Enable Transparent Agent Hooks:** Auto-highlights detected AI coding agents on this machine with a single `"Enable for detected agents"` button + JSON diff preview.
   - **Step 3 — Fire Your First Offloaded Smoke Test:** One-click `"Run live test"` that dispatches `uname -a && nproc`, animates the packet across the Topology conduit live, and celebrates the first successful remote offload!
2. **In-App `boxlane doctor` & Setup Helper Drawer:**
   - Accessible from the topbar/footer: shows Python version, `rsync`/`ssh`/CLI readiness, installed optional SDK extras (`modal`, `e2b`, `daytona`), config paths, and 1-click copyable fix commands (`pip install "boxlane[all]"`).

### 5.2 Launching Online to the Global Public (Two Critical Modes)

Because Boxlane is planned to launch online to the global public, you MUST address **both** public discovery AND online portal security:

1. **CRITICAL SECURITY GATE — Never Expose Unauthenticated `POST /api/run` Online:**
   - Currently `boxlane ui --host 0.0.0.0` exposes **unauthenticated arbitrary shell execution** (`POST /api/run`), filesystem dotfile mutation (`POST /api/hooks/toggle`), and credential writes (`POST /api/lanes`) protected *only* by a trivial `X-Boxlane-CSRF: 1` header!
   - **Required before any online/remote deployment:**
     - **Loopback Guard:** Refuse binding to non-loopback interfaces unless `--auth-token` (or `BOXLANE_AUTH_TOKEN` / session cookie auth / reverse-proxy OIDC) OR `--demo` read-only sandbox mode is explicitly enabled.
     - **Login Screen + HttpOnly Session Cookie (`SameSite=Strict`) + CSRF Token:** Clean minimal unlock screen when accessed remotely over LAN, Tailscale, or public HTTPS.
     - **Role / Read-Only Mode (`--read-only`):** Allows team visibility into fleet status & history without permitting shell execution or credential edits.
2. **Public Interactive Sandbox Mode (`boxlane ui --demo` for `demo.boxlane.dev`):**
   - The single highest-converting asset for a public developer tool launch (Product Hunt / Hacker News / GitHub)!
   - Runs the exact Boxlane Control Plane UI online with a rich, realistic **6-lane simulated fleet** (with simulated live jobs, realistic budgets, interactive Route Simulator, interactive Hook Rewrite Simulator, simulated streaming Playground runs, and rich 7-day Analytics charts)—100% safe, zero real shell execution, paired with a slim top banner: **`Interactive Sandbox · Install locally in 30s: uv tool install boxlane`**.
3. **Public Marketing & Docs Portal (`boxlane.dev`):**
   - Above-the-fold **live interactive mini-Topology playground** (visitors click `Playwright`, `Docker`, `17m Build` and watch failover animate immediately—no signup wall!).
   - Instant copyable install tabs (`uv tool install boxlane`, `pipx install boxlane`, `brew install boxlane`, `pip install "boxlane[all]"`).
   - Transparent Provider Capability & Free-Tier Matrix + Security Model explainer ("Why your keys never leave `chmod 600` local disk").
4. **Distribution & Repo Polish Before Launch:**
   - Publish to **PyPI** + **Homebrew Tap** + clean GitHub Releases with checksums.
   - Add `project.urls` (`Homepage`, `Documentation`, `Repository`, `Issues`, `Changelog`) to `pyproject.toml`.
   - Regenerate `docs/screenshots/*.png` using a clean, realistic public showcase fixture (not `modal · 18c · 395.56G free` or `/tmp/boxlane-e2e-...`), and add a crisp 15-second looping video/WebM of live routing & streaming execution to `README.md`.
   - Keep `boxlane init --import-legacy` cleanly tucked in migration docs rather than leaking personal `vps-offload` conventions into public defaults.

---

## 6. High-Leverage New Features & Enhancements

Beyond fixing existing screens, these features will make Boxlane unmistakably **best in class**:

1. **Live External Agent Job Tailing (The "Magic Moment"):**
   - When Claude Code, Codex, or Antigravity runs an offloaded test suite in the background via `PreToolUse` hook, stream its live stdout/stderr to a ring log (`~/.local/state/boxlane/logs/<job_id>.log`) and let the user **click any Active Job in the web UI to tail its live ANSI-colored terminal output in real time!**
2. **Unified Spend & Budget Control Center:**
   - Combine USD (Modal, E2B, Daytona), vCPU-hrs (Freestyle), core-hrs (Codespaces), and credits (Simular) into one **Budgets & Guardrails** panel with daily burn-rate projections (*"At current pace, Freestyle lasts 21 more days"*), warning alerts at 75% / 90%, and a 1-click **"Pause All Idle Cloud VMs"** panic button.
3. **Fleet Health Sweep ("Test All Lanes") & Fleet Speed Benchmark:**
   - Test every configured lane in parallel and stamp live round-trip latency badges (`42ms`, `310ms`) onto lane cards.
   - One-click **Benchmark Fleet** runs a standardized CPU/toolchain check across all ready lanes and visualizes relative performance and cold-wake latency.
4. **Command Palette (`⌘K` / `Ctrl+K`):**
   - Instant keyboard launcher for every action: switch tabs, jump to any lane, `Test All Lanes`, `Pause All Idle VMs`, `Reset All Circuit Breakers`, `Toggle Hooks`, `Switch Theme`, `Open Doctor`, or `Connect Provider`.
5. **Routing Profiles & Shareable Stack Templates:**
   - Switch between saved lane presets in 1 click: e.g., `Default Balanced`, `Zero-Spend Free Only`, `Max Parallel Burst`, `Offline / Local Only`.
   - **Export / Import Sanitized Config** (automatically strips credentials) so teams and OSS users can share their `boxlane-stack.json`.
6. **Per-Project Routing Policies (`.boxlane.json`) + UI Rule Builder:**
   - Let users define declarative rules (e.g., *"Always route `playwright` in `frontend/` to Freestyle"*, *"Keep `db-migrate` local"*, *"Include `.env.test` in sync"*) editable via a friendly UI or repo `.boxlane.json`.
7. **Workspace Sync & Remote Cache Inspector:**
   - Visualize what `sync.py` uploads for a repo (file count, excluded heavy dirs, compressed tarball size) and let users inspect & prune remote cached project workspaces with disk sizes.
8. **Optional Desktop Notifications & Webhooks:**
   - Browser notifications when a long (>60s) offloaded build finishes/fails, a circuit breaker trips, or a budget crosses 80%. Optional Slack/Discord webhook for shared server setups.
9. **High-Demand Public Provider Drivers (Post-v0.1 Growth):**
   - **Fly.io Machines** (huge global developer audience, instant micro-VMs, Docker support)
   - **Remote Docker Engine / Buildx** (any remote `DOCKER_HOST`)
   - **GPU Sandbox Lanes** (Modal GPU / RunPod / Vast.ai for ML/eval agents)
   - **Custom Command / Plugin Driver** (let any developer plug in any internal cluster or custom CLI in 10 lines of config!)
10. **Future Cloud-Synced Team Mode (`boxlane agent`):**
    - Allow developers to connect multiple machines (MacBook + Linux VPS + team build box) to an authenticated remote Boxlane portal via outbound encrypted WebSocket—enabling a true hosted SaaS / team control plane without exposing inbound ports.

---

## 7. Accessibility, Performance & Frontend Architecture Audit

### Accessibility (WCAG 2.1 AA Gaps Found)
- **Keyboard Navigation:** `.lane-card` (`app.js:371`) is an `<article>` with `onclick` and **no `tabindex="0"`, `role="button"`, or `Enter`/`Space` handler** (`0` of `10` cards keyboard-focusable!). Fix immediately.
- **Heading Hierarchy:** Zero `<h1>` elements (`h1Count: 0`). Add semantic `<h1>` per active view (or visually structured shell heading) with ordered `<h2>` / `<h3>`.
- **WAI-ARIA Tabs:** Add `aria-controls="tab-..."` to all `role="tab"` buttons, `aria-labelledby` to `role="tabpanel"`, and `ArrowLeft`/`ArrowRight`/`Home`/`End` keyboard navigation.
- **Drawer Focus Management:** Trap Tab focus inside `#connectModal`, set `inert` on `.app-shell` while open, lock body scroll, and restore focus to the triggering button on close.
- **Color Contrast:** Lift `--ink-3` to `#9494a4`+, stop applying heavy `opacity` reductions to text containers on skipped/disabled cards, and verify all badges pass 4.5:1 in both dark and light themes.
- **Screen-Reader Announcements:** Add `aria-live="polite"` to `#scenarioSummary` and `#activeJobsCount` so dynamic route/job changes are announced cleanly.

### Performance & Frontend Architecture
- **Replace 5-Second Blind Polling with SSE + Visibility Pause:** Stop hammering `/api/fleet` while the browser tab is hidden (`document.hidden`). Stream state diffs over `GET /api/stream` (Server-Sent Events) with automatic reconnect and graceful fallback.
- **Eliminate Destructive `innerHTML` Re-Renders:** Refactor `app.js` (currently a single 1,345-line IIFE) into clean modular ES modules (`src/boxlane/web/js/{api,state,topology,providers,hooks,playground,history,charts,command-palette}.js`) with keyed DOM patching—still **zero mandatory build step** (or optional lightweight bundle committed as clean static assets so `pip install boxlane` remains 100% pure Python stdlib).
- **Split `style.css` (2,853 lines):** Break into `tokens.css`, `base.css`, `components.css`, and view partials (or clean CSS `@layer` structure) so dark/light theming and maintenance stay effortless.
- **Mobile Responsive Refinements (`<640px`):**
  - Replace horizontal-clipped top nav with a compact **sticky bottom navigation bar** (all 5 sections visible at a glance with icons!).
  - Render Route Simulator pills with scroll-fade edges or a clean native `<select>` + chip summary on narrow screens.
  - Collapse the Dispatch Hub on mobile into a compact 1-line summary bar (`boxlane run · Routing · 1 active`) so Lane #01 is immediately visible above the fold instead of pushed to `y = 840px`!
  - Render Dispatch History rows as **clean stacked cards** on mobile instead of a horizontally cramped 6-column table.

---

## 8. Prioritized Execution Roadmap

### Phase 0 — Fix Bugs, Honesty & Public Hygiene (Est. 1–2 Days)
- [ ] Fix `pinned to local` fake spillovers in `router.py`, `ledger.py`, and History UI.
- [ ] Implement or align `pause()` / `prune()` on `E2B`, `Daytona`, and `Codespaces`.
- [ ] Fix `AltareProvider` hardcoded `"ssh"` health/provider strings.
- [ ] Unify `ModalProvider` `job_slots` vs `max_slots_per_profile` & browser slot display.
- [ ] Prevent silent lane overwrite on `Add lane` (auto-suffix IDs + duplicate validation).
- [ ] Surface live `check_ready()` throttle states (host load/RAM, InstaBox runway) & dynamic topbar dot color.
- [ ] Move InstaBox/external metadata probes to a non-blocking background cache + add initial skeleton loaders.
- [ ] Fix `BROWSER_RE` false positives, `0 runs → —` success rate, dynamic version from `/api/health`, `Path.is_relative_to()`, `+ Connect` click on Providers, and clean `deploy/boxlane-ui.service`.

### Phase 1 — Core UX, Full CRUD, Streaming & Accessibility (Est. 4–5 Days)
- [ ] **Edit Lane Mode** in slide-over drawer + **Pre-Save "Test Connection"** + **CLI/SDK Readiness Preflight** + **SSH `~/.ssh/config` Import**.
- [ ] **10-Lane Topology Redesign:** Sticky Dispatch Hub, clean orthogonal bus conduits, promoted **Active Jobs** live strip, compact/detailed view toggle, drag-and-drop FLIP reordering, scrollable Inspector with per-instance breakdown, and mobile bottom-sheet Inspector.
- [ ] **SSE Live Stream (`/api/stream`)** + keyed DOM updates (zero 5s animation stutter) + offline/reconnecting banner.
- [ ] **Playground 2.0:** Real-time SSE stdout/stderr streaming, ANSI color rendering, live Cancel button, Execution Pipeline Stepper, pre-dispatch route preview, `cwd`/env/`--pull` advanced controls, and copyable CLI command.
- [ ] **History 2.0:** Timestamp, Project & Source columns, search & facet filters, compact spillover traces, and Click-to-Inspect Run Detail drawer with Re-run action.
- [ ] **Accessibility & Routing:** Semantic `<h1>`, keyboard-focusable lane cards, full WAI-ARIA tabs, drawer focus trap, WCAG AA contrast (`--ink-3`), URL hash deep-linking, and mobile bottom tab bar.

### Phase 2 — Visual Delight, Analytics & Out-of-the-Box Onboarding (Est. 1 Week)
- [ ] **60-Second Guided First-Run Onboarding** + Machine Auto-Scanner + **Recommended Starter Stacks** (`$0/mo Free Stack`, `Burst Stack`, `BYO SSH Stack`).
- [ ] **Dual Theme (Obsidian Dark + Daylight Paper Light)** with `T` shortcut & system sync.
- [ ] **Signature Visuals & Motion:** Live traffic packet conduits on actively executing lanes, animated 80ms/stage Route Simulator waterfall, KPI load/RAM micro-sparklines, SVG History Timeline & Workload charts, Offload ROI ("Local CPU Saved"), and Unified Spend/Budget Control Center.
- [ ] **Power-User Delight:** `⌘K` Command Palette, **Live External Agent Job Tailing**, **Test All Lanes / Fleet Benchmark**, In-App `boxlane doctor`, Master Auto-Offload Hook Switch, Hook JSON Diff Preview, Custom Gate Rules editor, and expanded agent harness guides (Cursor, Windsurf, Gemini CLI, Cline, Aider).

### Phase 3 — Global Public Launch Platform (Est. 1–2 Weeks)
- [ ] **Online Security Architecture:** Mandatory auth token / session cookie login for non-loopback `--host` binding + `--read-only` mode.
- [ ] **Interactive Public Sandbox (`boxlane ui --demo`):** Zero-risk simulated 6-lane fleet hosted at `demo.boxlane.dev` with 30-second local install CTA.
- [ ] **Public Launch Assets:** `boxlane.dev` landing page with embedded live Topology simulator, refreshed public screenshots + 15s product demo video, PyPI + `uv tool` + Homebrew distribution, `pyproject.toml` URLs, and top community providers (Fly.io, Remote Docker, GPU lanes, Custom Driver).

---

*Prepared from direct source inspection and live desktop/mobile testing of Boxlane v0.1.0.*
