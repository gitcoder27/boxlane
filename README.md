# Boxlane

**Multi-lane micro-VM & sandbox compute router for AI coding agents.**

Run 10+ parallel AI coding agents (Claude Code, Codex CLI, Antigravity, OpenCode) without melting your laptop or VPS on heavy builds, full test suites, Docker runs, and headless Playwright/WebGL checks.

Boxlane transparently intercepts heavy commands, syncs only your changed workspace files, routes each job across your prioritized cloud sandboxes / SSH servers / local fallback with hard spend caps and instant idle auto-pause, and gives you a live Control Plane Web UI to connect providers, tune lanes, and watch traffic flow in real time.

---

## Why Boxlane?

- **Transparent Agent Interception (`boxlane hooks install`):** Automatically rewrites heavy `pytest`, `vitest`, `cargo test`, `next build`, and `playwright test` commands from **Claude Code, Codex, Antigravity, and OpenCode** into remote fleet runs—while keeping fast single-file checks, localhost URLs, and database commands local, and preserving trailing log pipes (`> /tmp/out.log`, `| tee`).
- **10 Built-in Compute Drivers:** Mix and match **SSH / BYO Linux servers** (Hetzner, DigitalOcean, homelab), **Modal**, **E2B**, **Daytona**, **Freestyle**, **InstaBox**, **GitHub Codespaces**, **Simular Box**, **Altare**, and **Local Host** (`flock`-gated fallback).
- **Production-Hardened Load Balancer:**
  - Capability-aware routing (`browser`, `docker`, `max_timeout_sec`)
  - Exclusive browser locking (prevents concurrent unit tests from starving headless Chromium / SwiftShader)
  - Same-repo working-directory collision avoidance
  - Exponential-backoff circuit breaker (`EXIT 75` infra failover vs `EXIT 76` busy spillover)
  - Hard local spend / vCPU-hr / credit caps + Docker reserve budgets
  - Instant auto-pause / stop / hibernate when slots empty (`$0` idle)
- **Standalone Visual Control Plane (`boxlane ui`):** Zero-dependency web dashboard with Obsidian Dark & Daylight Paper Light themes, live SSE telemetry, orthogonal bus topology with active-job packet animation, Custom route simulator, 10-provider Connect & Edit Studio with pre-save connection testing, Hook JSON diff & decision inspector, live streaming ANSI Playground, SVG dispatch analytics, `⌘K` Command Palette, and a safe public interactive `--demo` sandbox mode.
- **Zero Mandatory Dependencies:** Core CLI, router, hooks, and Web UI run on pure Python 3.11+ stdlib on **Linux and macOS**.

---

## 60-Second Quickstart

```bash
# 1. Install (zero dependencies for core + SSH + UI)
pip install -e .
# Or with optional cloud SDK extras:
pip install -e ".[all]"

# 2. Initialize Boxlane config (~/.config/boxlane/routing.json)
boxlane init

# 3. Launch the Visual Control Plane UI to connect providers & install hooks
boxlane ui --open
# Opens http://127.0.0.1:8795

# Or preview the interactive 6-lane public sandbox (zero host shell execution):
boxlane ui --demo --open

# Or expose remotely with mandatory token authentication:
boxlane ui --host 0.0.0.0 --port 8795 --auth-token "$BOXLANE_AUTH_TOKEN"
```

Or connect your first remote worker directly from the terminal:

```bash
# Connect any spare Linux server / Hetzner box over SSH:
boxlane provider add ssh

# Or connect Modal / E2B / Daytona / Freestyle / InstaBox / Codespaces / Simular / Altare:
boxlane provider add modal
boxlane provider provision modal   # builds & deploys the pre-baked Node/Python/Playwright app

# Run any heavy suite across your fleet:
boxlane run -- pytest -q
boxlane run --browser --pull playwright-report:./report -- npx playwright test --workers=2
boxlane run --docker --timeout 1200 -- docker compose run --rm tests

# Install transparent PreToolUse hooks for your AI coding agents:
boxlane hooks install claude codex antigravity
```

---

## Supported Providers

| Provider | Kind | Specs | Docker | Browser | Auto-Pause | Auto-Provision |
|---|---|---|---|---|---|---|
| **SSH Server (BYO)** | `ssh` | Any Linux host | Yes | Yes | — | Yes |
| **Modal** | `modal` | 4 vCPU / 8 GiB serverless (8×/profile) | No | Yes | Instant | Yes (`modal deploy`) |
| **E2B** | `e2b` | 4 vCPU / 8 GiB Firecracker micro-VMs | No | Yes | Instant | Yes (Template build) |
| **Daytona** | `daytona` | 4 vCPU / 8 GiB warm persistent sandbox | No | Yes | Instant | Yes (Snapshot + sandbox) |
| **Freestyle** | `freestyle` | 4 vCPU EPYC / 8 GiB KVM (<400ms resume) | Yes | Yes | Instant | — |
| **InstaBox** | `instabox` | 4 vCPU EPYC / 8 GiB micro-VM | Yes | Yes | Idle | — |
| **GitHub Codespaces** | `codespaces` | 4 vCPU / 16 GiB RAM / 32 GiB disk | Yes | Yes | Auto-delete | — |
| **Simular Box** | `simular` | 4 vCPU Zen 4 / 8 GiB / Node 24 + Chrome | No | Yes | Instant | — |
| **Altare** | `altare` | 1.25 vCPU / 4 GiB always-on SSH | No | No | — | Yes |
| **Local Host** | `local` | Local machine (`flock` + `nice`/`ionice`) | Yes | Yes | — | — |

---

## Architecture

```text
AI Agent (Claude Code / Codex / Antigravity / OpenCode)
   │  PreToolUse hook (`boxlane gate`)
   ├── Fast single-file test / localhost / DB  ──▶ Local `boxlane slot` (flock + nice)
   └── Full suite / build / Playwright / Docker ──▶ `boxlane run` Router
                                                       │
               ┌───────────────────────────────────────┴───────────────────────────────┐
               ▼                                                                       ▼
     Capability & Budget Filter                                           Live Control Plane (`boxlane ui`)
     • browser / docker / timeout                                         • SVG Topology & Route Simulator
     • exclusive browser lock                                             • 10-Provider Connect Studio
     • same-repo CWD collision check                                      • One-Click Hook Manager
     • circuit breaker (EXIT 75 / 76)                                     • Run Playground & History
               │
               ▼  Cascades across prioritized lanes in ~/.config/boxlane/routing.json
     [Lane 1] → [Lane 2] → ... → [Local Host Fallback]
```

---

## Security & Credential Storage

- All provider API keys and tokens are stored locally in `~/.config/boxlane/credentials/*.json` with mode **`0600`** (`0700` directory).
- Secrets are **never echoed back** to the Web UI (only masked previews like `e2b_••••9a2f`), and all command logs / dispatch history / API responses pass through `boxlane.security.redact()`.
- `boxlane ui` binds exclusively to `127.0.0.1` by default and requires an `X-Boxlane-CSRF: 1` header on all mutating endpoints.

---

## Development & Testing

```bash
# Run full Python unit & API integration suite
pytest

# Run Playwright browser E2E against the standalone Web UI
node tests/browser/ui_e2e.mjs
```

## License

MIT — see [LICENSE](LICENSE).
