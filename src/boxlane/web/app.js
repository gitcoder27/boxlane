(() => {
  "use strict";

  const state = {
    fleet: null,
    dispatchFleetOffline: false,
    preflight: null,
    doctor: null,
    hooks: [],
    hookGuides: [],
    history: null,
    seenHistoryLanes: new Set(),
    tab: "dispatch",
    scenario: "live",
    laneFilter: "all",
    selectedJobSlotId: null,
    customSim: { browser: false, docker: false, timeout: 300, result: null },
    density: localStorage.getItem("boxlane.density") || "detailed",
    theme: localStorage.getItem("boxlane.theme") || "dark",
    onboardingDismissed: localStorage.getItem("boxlane.onboarding.dismissed") === "1",
    selectedLaneId: null,
    userPickedLane: false,
    latencies: {},
    loadHistory: [],
    ramHistory: [],
    providerCat: "all",
    providerCap: "any",
    providerStack: null,
    providerQuery: "",
    catalogView: "grid",
    historyRange: 21600,
    histFilters: { q: "", lane: "", status: "", workload: "" },
    confirmDeleteLaneId: null,
    hookSimSeq: 0,
    pgSessionRuns: [],
    pgHistoryIdx: -1,
    activeRunId: null,
    activeRunController: null,
    activeRunCancelled: false,
    lastFleetTopologySig: "",
    lastOriginsSig: "",
    lastCatalogSig: "",
    lastPgLanesSig: "",
    lastPgTopoSig: "",
    pgRouteSeq: 0,
    pgRouteTimer: null,
    sse: null,
    sseReconnectTimer: null,
    sseBackoffMs: 2000,
    fallbackTimerId: null,
    offline: false,
    readOnly: false,
    authRequired: false,
    authenticated: false,
    paletteIdx: 0,
    lastFocusedEl: null,
  };

  const SCENARIOS = [
    ["job", "Unit · Build"],
    ["browser", "Browser"],
    ["docker", "Docker"],
    ["long", "12m Long"],
    ["xlong", "17m X-Long"],
    ["custom", "Custom"],
  ];

  const SCENARIO_LABELS = { live: "Live traffic", ...Object.fromEntries(SCENARIOS) };
  const isSimMode = () => state.scenario !== "live";

  const STARTER_STACKS = {
    free: ["instabox", "freestyle", "codespaces", "altare"],
    burst: ["modal", "freestyle", "e2b"],
    byo: ["ssh", "local"],
  };

  const CATEGORY_LABELS = {
    "cloud-vm": "Cloud VM",
    sandbox: "Sandbox",
    serverless: "Serverless",
    ssh: "SSH / BYO",
    local: "Local",
  };

  // Bespoke 24x24 geometric SVG emblems for all 10 providers
  const PROVIDER_ICONS = {
    ssh: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <rect x="3" y="4.5" width="18" height="15" rx="2.5" stroke="currentColor" stroke-width="1.5"/>
      <path d="M7.25 9.75L10.25 12L7.25 14.25" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
      <path d="M12.25 14.25H16.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
      <circle cx="17.25" cy="8.25" r="0.9" fill="currentColor"/>
    </svg>`,
    modal: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M4.5 18.5V6.5L10 12.25L15.5 6.5V18.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
      <path d="M19.5 6.5V18.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
      <circle cx="19.5" cy="18.5" r="1.15" fill="currentColor"/>
    </svg>`,
    e2b: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M12 3L19.5 7.25V16.75L12 21L4.5 16.75V7.25L12 3Z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>
      <path d="M12 8.25L15.25 12L12 15.75L8.75 12L12 8.25Z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>
    </svg>`,
    daytona: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <circle cx="12" cy="12" r="8.25" stroke="currentColor" stroke-width="1.5" stroke-dasharray="38 14"/>
      <path d="M9.5 8.5H12.25C14.32 8.5 16 10.07 16 12C16 13.93 14.32 15.5 12.25 15.5H9.5V8.5Z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>
      <circle cx="18.25" cy="6.25" r="1.25" fill="currentColor"/>
    </svg>`,
    freestyle: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M5 7.5H19M5 12H13.5M5 16.5H11" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
      <path d="M16.5 10.25L14 14.5H17.25L15.5 18.75" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>`,
    instabox: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M4.5 8.25L12 4L19.5 8.25V15.75L12 20L4.5 15.75V8.25Z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>
      <path d="M4.5 8.25L12 12.25L19.5 8.25M12 12.25V20" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>
      <circle cx="12" cy="8.2" r="1.1" fill="currentColor"/>
    </svg>`,
    codespaces: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M7.5 18.25H16.75C19.1 18.25 21 16.45 21 14.15C21 12.05 19.45 10.35 17.4 10.1C16.75 7.15 14.15 5 11 5C7.4 5 4.5 7.85 4.5 11.4C3.6 12.1 3 13.2 3 14.45C3 16.55 4.85 18.25 7.5 18.25Z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>
      <path d="M9.75 11.75L7.75 13.5L9.75 15.25M14.25 11.75L16.25 13.5L14.25 15.25" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>`,
    simular: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <rect x="3.25" y="4.5" width="17.5" height="12" rx="2.25" stroke="currentColor" stroke-width="1.5"/>
      <path d="M8.5 19.75H15.5M12 16.5V19.75" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
      <circle cx="12" cy="10.5" r="2.25" stroke="currentColor" stroke-width="1.4"/>
      <path d="M12 7V8.25M12 12.75V14M8.5 10.5H9.75M14.25 10.5H15.5" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/>
    </svg>`,
    altare: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M12 4.25L19.75 18.5H4.25L12 4.25Z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>
      <path d="M8.5 14.5H15.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
      <circle cx="12" cy="10.5" r="1.15" fill="currentColor"/>
    </svg>`,
    local: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <rect x="6.5" y="6.5" width="11" height="11" rx="2" stroke="currentColor" stroke-width="1.5"/>
      <rect x="9.75" y="9.75" width="4.5" height="4.5" rx="0.75" stroke="currentColor" stroke-width="1.4"/>
      <path d="M9.5 3.5V6.5M14.5 3.5V6.5M9.5 17.5V20.5M14.5 17.5V20.5M3.5 9.5H6.5M3.5 14.5H6.5M17.5 9.5H20.5M17.5 14.5H20.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
    </svg>`,
  };

  const HARNESS_ICONS = {
    claude: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M12 3.5V20.5M3.5 12H20.5M6 6L18 18M18 6L6 18" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
      <circle cx="12" cy="12" r="2.25" fill="var(--surface-1)" stroke="currentColor" stroke-width="1.5"/>
    </svg>`,
    codex: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <rect x="3.5" y="4.5" width="17" height="15" rx="2.5" stroke="currentColor" stroke-width="1.5"/>
      <path d="M8 9.75L11 12L8 14.25M13 14.25H16.25" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>`,
    antigravity: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M12 4.5L17.75 18.25L12 15L6.25 18.25L12 4.5Z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>
      <path d="M4.5 13.5C6.8 11.4 17.2 11.4 19.5 13.5" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" opacity="0.6"/>
    </svg>`,
    opencode: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M8.5 7.25L4 12L8.5 16.75M15.5 7.25L20 12L15.5 16.75" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
      <path d="M13.5 6.5L10.5 17.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
    </svg>`,
    t3: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <rect x="3.5" y="4" width="17" height="16" rx="2.5" stroke="currentColor" stroke-width="1.5"/>
      <path d="M7.5 9h5M10 9v6.5M14.5 9.5h2.25a1.5 1.5 0 0 1 0 3H15h1.85a1.65 1.65 0 0 1 0 3.3H14.5" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>`,
    playground: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <polygon points="8,5.5 18.5,12 8,18.5" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>
    </svg>`,
    cli: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M5 7.5L10 12L5 16.5M11.5 16.5H19" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>`,
  };

  const ICONS = {
    browser: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="2" y="2.75" width="12" height="10.5" rx="1.75" stroke="currentColor" stroke-width="1.35"/><path d="M2 5.75h12" stroke="currentColor" stroke-width="1.35"/></svg>`,
    docker: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="2.25" y="7.25" width="11.5" height="6" rx="1.25" stroke="currentColor" stroke-width="1.35"/><path d="M4.75 7.25V4.5h3v2.75M8.25 7.25V4.5h3v2.75" stroke="currentColor" stroke-width="1.35"/></svg>`,
    clock: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><circle cx="8" cy="8" r="5.5" stroke="currentColor" stroke-width="1.35"/><path d="M8 5.25V8l2 1.25" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    pause: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="4.25" y="3.5" width="2.5" height="9" rx="0.75" stroke="currentColor" stroke-width="1.35"/><rect x="9.25" y="3.5" width="2.5" height="9" rx="0.75" stroke="currentColor" stroke-width="1.35"/></svg>`,
    bolt: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8.75 2.25L4 8.75h4L7.25 13.75L12 7.25H8l.75-5z" stroke="currentColor" stroke-width="1.35" stroke-linejoin="round"/></svg>`,
    arrowUpRight: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M5.25 4.25h6.5v6.5M11.5 4.5l-7 7" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    chevUp: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M4.25 10L8 6.25L11.75 10" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    chevDown: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M4.25 6L8 9.75L11.75 6" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    grip: `<svg viewBox="0 0 12 16" fill="none" aria-hidden="true"><circle cx="4" cy="4.5" r="1" fill="currentColor"/><circle cx="8" cy="4.5" r="1" fill="currentColor"/><circle cx="4" cy="8" r="1" fill="currentColor"/><circle cx="8" cy="8" r="1" fill="currentColor"/><circle cx="4" cy="11.5" r="1" fill="currentColor"/><circle cx="8" cy="11.5" r="1" fill="currentColor"/></svg>`,
    test: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M2.5 8h2.25l1.5-3.5L9 11.5l1.75-3.5H13.5" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    reset: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M13 8a5 5 0 1 1-1.35-3.4" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/><path d="M13 3.25v2.25h-2.25" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    prune: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M3 4.5h10M6 4.5V3.25h4V4.5M5 4.5l.5 8.25h5L11 4.5" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    edit: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M11.2 2.8l2 2-7.4 7.4-2.6.6.6-2.6 7.4-7.4z" stroke="currentColor" stroke-width="1.35" stroke-linejoin="round"/></svg>`,
    lock: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="3.25" y="7.25" width="9.5" height="6.5" rx="1.75" stroke="currentColor" stroke-width="1.4"/><path d="M5.5 7.25V5.25a2.5 2.5 0 0 1 5 0v2" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>`,
    copy: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="5.5" y="5.5" width="7.5" height="7.5" rx="1.5" stroke="currentColor" stroke-width="1.35"/><path d="M10.5 5.5V4a1.5 1.5 0 0 0-1.5-1.5H4A1.5 1.5 0 0 0 2.5 4v5A1.5 1.5 0 0 0 4 10.5h1.5" stroke="currentColor" stroke-width="1.35"/></svg>`,
    eye: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M2 8s2.25-3.75 6-3.75S14 8 14 8s-2.25 3.75-6 3.75S2 8 2 8z" stroke="currentColor" stroke-width="1.35"/><circle cx="8" cy="8" r="1.75" stroke="currentColor" stroke-width="1.35"/></svg>`,
    play: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M5 3.5l7.5 4.5L5 12.5V3.5z" fill="currentColor"/></svg>`,
    stop: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="4" y="4" width="8" height="8" rx="1.5" fill="currentColor"/></svg>`,
  };

  const $ = (id) => document.getElementById(id);
  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const formatInlineCode = (s) => esc(s).replace(/`([^`]+)`/g, "<code>$1</code>");
  const providerIcon = (kind) => PROVIDER_ICONS[kind] || PROVIDER_ICONS.ssh;
  const harnessIcon = (id) => HARNESS_ICONS[id] || HARNESS_ICONS.cli;

  function dotClass(st) {
    if (st === "ready") return "dot-ok";
    if (st === "busy") return "dot-info dot-pulse";
    if (st === "capped" || st === "throttled") return "dot-warn";
    if (st === "degraded") return "dot-danger";
    return "dot-muted";
  }

  function formatDuration(sec) {
    const s = Math.max(0, Number(sec) || 0);
    if (s < 60) return `${s.toFixed(s < 10 ? 2 : 1)}s`;
    const mins = Math.floor(s / 60);
    const rem = Math.round(s % 60);
    if (mins < 60) return `${mins}m ${rem}s`;
    const hrs = Math.floor(mins / 60);
    return `${hrs}h ${mins % 60}m`;
  }

  function formatRelativeTime(ts) {
    if (!ts) return "just now";
    const diff = Math.max(0, Math.floor(Date.now() / 1000 - Number(ts)));
    if (diff < 10) return "just now";
    if (diff < 60) return `${diff}s ago`;
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return `${Math.floor(diff / 86400)}d ago`;
  }

  function shortSkipReason(reason) {
    const r = String(reason || "");
    const m = r.match(/timeout\s+(\d+)s\s*>\s*(\d+)s/i);
    if (m) return `Timeout >${Math.round(Number(m[2]) / 60)}m`;
    if (/no docker/i.test(r)) return "No Docker";
    if (/no browser/i.test(r)) return "No browser";
    if (/not configured|missing|not installed/i.test(r)) return "Unconfigured";
    if (/low runway/i.test(r)) return "Low runway";
    if (/high host load/i.test(r)) return "Host load high";
    if (/low free ram/i.test(r)) return "Low RAM";
    if (/cap reached|reserved/i.test(r)) return "Budget capped";
    if (/busy/i.test(r)) return "Slots busy";
    if (/disabled/i.test(r)) return "Disabled";
    return r.length > 22 ? r.slice(0, 21) + "…" : r;
  }

  // Safe, XSS-proof ANSI SGR to HTML renderer
  function ansiToHtml(raw, active = new Set()) {
    const text = String(raw || "");
    const parts = text.split(/(\x1b\[[0-9;]*m)/g);
    let out = "";
    const colorMap = {
      "31": "ansi-red", "91": "ansi-red",
      "32": "ansi-green", "92": "ansi-green",
      "33": "ansi-yellow", "93": "ansi-yellow",
      "34": "ansi-blue", "94": "ansi-blue",
      "35": "ansi-magenta", "95": "ansi-magenta",
      "36": "ansi-cyan", "96": "ansi-cyan",
    };
    for (const part of parts) {
      const m = part.match(/^\x1b\[([0-9;]*)m$/);
      if (m) {
        const codes = (m[1] || "0").split(";");
        for (const c of codes) {
          if (c === "0" || c === "") active.clear();
          else if (c === "1") active.add("ansi-bold");
          else if (c === "2") active.add("ansi-dim");
          else if (colorMap[c]) {
            Object.values(colorMap).forEach((cls) => active.delete(cls));
            active.add(colorMap[c]);
          }
        }
        continue;
      }
      if (!part) continue;
      const safe = esc(part);
      out += active.size ? `<span class="${Array.from(active).join(" ")}">${safe}</span>` : safe;
    }
    return out;
  }

  function renderSparkline(values, strokeColor = "var(--accent)") {
    if (!values || values.length < 2) return "";
    const w = 64;
    const h = 18;
    const min = Math.min(...values);
    const max = Math.max(...values);
    const span = max - min || 1;
    const pts = values
      .map((v, i) => {
        const x = (i / (values.length - 1)) * w;
        const y = h - 2 - ((v - min) / span) * (h - 4);
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");
    return `<svg class="metric-spark" viewBox="0 0 ${w} ${h}" aria-hidden="true">
      <polyline fill="none" stroke="${strokeColor}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" points="${pts}"/>
    </svg>`;
  }

  function toast(msg, kind = "ok") {
    const stack = $("toastStack");
    if (!stack) return;
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.title = "Click to dismiss";
    el.innerHTML = `<span class="status-dot ${kind === "err" ? "dot-danger" : kind === "warn" ? "dot-warn" : "dot-ok"}"></span><span>${esc(msg)}</span>`;
    el.onclick = () => el.remove();
    stack.appendChild(el);
    while (stack.children.length > 3) stack.firstElementChild.remove();
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transform = "translateY(4px)";
      el.style.transition = "opacity 180ms ease, transform 180ms ease";
      setTimeout(() => el.remove(), 200);
    }, 3600);
  }

  async function copyText(text, label = "Copied to clipboard") {
    try {
      await navigator.clipboard.writeText(text);
      toast(label);
    } catch {
      toast("Clipboard unavailable in this browser context", "err");
    }
  }

  function setOffline(isOffline, msg) {
    state.offline = isOffline;
    const banner = $("offlineBanner");
    if (banner) banner.hidden = !isOffline;
    if (msg && $("offlineMsg")) $("offlineMsg").textContent = msg;
    if (state.tab === "dispatch") runway.update(state.fleet, state.dispatchFleetOffline);
    if (isOffline && $("hostDot")) {
      $("hostDot").className = "status-dot dot-danger";
      $("hostText").textContent = "Disconnected";
    }
  }

  async function api(path, opts = {}) {
    const headers = { ...(opts.headers || {}) };
    if (opts.method && opts.method !== "GET") {
      headers["X-Boxlane-CSRF"] = "1";
      headers["Content-Type"] = "application/json";
    }
    const res = await fetch(path, { ...opts, headers });
    if (res.status === 401) {
      showAuthGate();
      throw new Error("Authentication required");
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || data.message || `HTTP ${res.status}`);
    if (state.offline) setOffline(false);
    return data;
  }

  // ---------- THEME ----------
  function applyTheme(theme) {
    state.theme = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", state.theme);
    localStorage.setItem("boxlane.theme", state.theme);
    const icon = $("themeIcon");
    if (icon) {
      icon.innerHTML =
        state.theme === "light"
          ? `<path d="M13.75 11.25A5.75 5.75 0 0 1 6.75 4.25a5.75 5.75 0 1 0 7 7z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>`
          : `<circle cx="9" cy="9" r="3.5" stroke="currentColor" stroke-width="1.5"/><path d="M9 2.25v1.5M9 14.25v1.5M2.25 9h1.5M14.25 9h1.5M4.22 4.22l1.06 1.06M12.72 12.72l1.06 1.06M13.78 4.22l-1.06 1.06M5.28 12.72l-1.06 1.06" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>`;
    }
  }

  // ---------- MODAL FOCUS, FOCUS TRAP & SCROLL LOCK ----------
  const READ_ONLY_TIP = "Disabled in read-only mode";
  const FOCUSABLE_SELECTOR =
    'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

  function getActiveModal() {
    for (const id of ["authGate", "cmdPalette", "connectModal", "detailModal"]) {
      const el = $(id);
      if (el && !el.hidden) return el;
    }
    return null;
  }

  function getModalFocusable(modalEl) {
    return Array.from(modalEl.querySelectorAll(FOCUSABLE_SELECTOR)).filter(
      (el) => !el.hidden && el.offsetParent !== null && getComputedStyle(el).visibility !== "hidden"
    );
  }

  function lockBodyForModal(modalEl, initialFocusEl = null) {
    if (!modalEl) return;
    if (modalEl.hidden) {
      state.lastFocusedEl = document.activeElement;
    }
    document.body.style.overflow = "hidden";
    modalEl.hidden = false;
    const focusTarget = initialFocusEl || (modalEl.id === "detailModal" ? $("detailClose") : null);
    if (focusTarget && typeof focusTarget.focus === "function") {
      try { focusTarget.focus(); } catch {}
    }
  }

  function unlockBodyForModal(modalEl) {
    if (!modalEl) return;
    modalEl.hidden = true;
    if ($("connectModal").hidden && $("detailModal").hidden && $("cmdPalette").hidden) {
      document.body.style.overflow = "";
      const prev = state.lastFocusedEl;
      state.lastFocusedEl = null;
      if (prev && prev.isConnected && typeof prev.focus === "function") {
        try { prev.focus(); } catch {}
      }
    }
  }

  // ---------- MODE FLAGS (READ-ONLY & AUTH) ----------
  function setReadOnlyControl(el, readOnly, tip = READ_ONLY_TIP) {
    if (!el) return;
    if (el.dataset.origTitle === undefined) {
      el.dataset.origTitle = el.getAttribute("title") || "";
    }
    el.disabled = Boolean(readOnly);
    if (readOnly) {
      el.setAttribute("title", tip);
    } else if (el.dataset.origTitle) {
      el.setAttribute("title", el.dataset.origTitle);
    } else {
      el.removeAttribute("title");
    }
  }

  function applyModeFlags({ readOnly, authRequired, authenticated } = {}) {
    const prevReadOnly = state.readOnly;
    if (readOnly !== undefined) state.readOnly = Boolean(readOnly);
    if (authRequired !== undefined) state.authRequired = Boolean(authRequired);
    if (authenticated !== undefined) state.authenticated = Boolean(authenticated);

    const roBanner = $("readOnlyBanner");
    if (roBanner) roBanner.hidden = !state.readOnly;
    document.body.classList.toggle("is-readonly", state.readOnly);

    const logoutBtn = $("btnAuthLogout");
    if (logoutBtn) logoutBtn.hidden = !(state.authRequired && state.authenticated);

    setReadOnlyControl($("btnConnectQuick"), state.readOnly);
    setReadOnlyControl($("btnPauseIdle"), state.readOnly);
    setReadOnlyControl($("btnTestAll"), state.readOnly);
    setReadOnlyControl($("btnPgRun"), state.readOnly || Boolean(state.activeRunId));
    setReadOnlyControl($("btnInstallDetected"), state.readOnly);
    setReadOnlyControl($("btnSaveRules"), state.readOnly);
    setReadOnlyControl($("masterHooksSwitch"), state.readOnly);
    const masterLabel = $("masterHooksSwitch")?.closest(".switch-label");
    if (masterLabel) {
      if (masterLabel.dataset.origTitle === undefined) {
        masterLabel.dataset.origTitle = masterLabel.getAttribute("title") || "";
      }
      masterLabel.setAttribute("title", state.readOnly ? READ_ONLY_TIP : masterLabel.dataset.origTitle);
    }
    if ($("rulesOffload")) $("rulesOffload").disabled = state.readOnly;
    if ($("rulesLocal")) $("rulesLocal").disabled = state.readOnly;

    if (prevReadOnly !== state.readOnly && state.fleet) {
      renderTopology({ forceLanes: true });
      renderCatalog();
      if (state.hooks.length) renderHooks();
    }
  }

  // ---------- AUTH GATE ----------
  function stopSSEReconnectTimer() {
    if (state.sseReconnectTimer) {
      clearTimeout(state.sseReconnectTimer);
      state.sseReconnectTimer = null;
    }
  }

  function showAuthGate() {
    stopSSEReconnectTimer();
    if (state.sse) {
      try { state.sse.close(); } catch {}
      state.sse = null;
    }
    applyModeFlags({ authenticated: false });
    $("authGate").hidden = false;
    $("appShell").hidden = true;
    $("authTokenInput")?.focus();
  }

  function hideAuthGate() {
    $("authGate").hidden = true;
    $("appShell").hidden = false;
  }

  // ---------- SLIDING NAV INDICATOR & URL HASH ROUTING ----------
  function updateNavIndicator() {
    const nav = $("navTabs");
    const ind = $("navIndicator");
    if (!nav || !ind || nav.offsetParent === null) return;
    const active = nav.querySelector(".tab.active");
    if (!active) return;
    ind.style.width = `${active.offsetWidth}px`;
    ind.style.transform = `translate3d(${active.offsetLeft}px, 0, 0)`;
    ind.style.opacity = "1";
  }

  const VALID_TABS = new Set(["dispatch", "topology", "providers", "hooks", "playground", "history"]);

  function setTab(name, { updateHash = true } = {}) {
    if (!VALID_TABS.has(name)) name = "dispatch";
    state.tab = name;
    document.body.classList.toggle("rw-shell", name === "dispatch" || name === "topology");
    document.querySelectorAll(".tab").forEach((b) => {
      const isAct = b.dataset.tab === name;
      b.classList.toggle("active", isAct);
      b.setAttribute("aria-selected", String(isAct));
      b.tabIndex = isAct ? 0 : -1;
    });
    document.querySelectorAll(".mob-nav-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === name);
      if (b.dataset.tab === name) b.setAttribute("aria-current", "page");
      else b.removeAttribute("aria-current");
    });
    document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${name}`));
    if (updateHash && location.hash !== `#${name}`) {
      history.replaceState(null, "", `#${name}`);
    }
    requestAnimationFrame(updateNavIndicator);
    if (name === "dispatch") runway.update(state.fleet, state.dispatchFleetOffline);
    if (name === "hooks") loadHooks();
    if (name === "history") loadHistory();
    if (name === "playground") updatePgRoutePreview();
    if (name === "topology") {
      orbit.update(state.fleet, state.dispatchFleetOffline);
      requestAnimationFrame(() => requestAnimationFrame(drawConduits));
    }
  }

  // ---------- DATA LOADERS & SSE ----------
  function applyFleetSnapshot(snap, { preserveInspectorFocus = false } = {}) {
    if (!snap.catalog && state.fleet && state.fleet.catalog) {
      snap.catalog = state.fleet.catalog;
    }
    state.fleet = snap;
    state.dispatchFleetOffline = false;
    if (snap.demo) $("demoBanner").hidden = false;
    if (snap.read_only !== undefined) applyModeFlags({ readOnly: snap.read_only });
    if (snap.version && $("brandVer")) $("brandVer").textContent = `v${snap.version}`;

    const l1 = Number((snap.host && snap.host.load && snap.host.load[0]) || 0);
    const ram = Number((snap.host && snap.host.mem_available_gib) || 0);
    state.loadHistory.push(l1);
    if (state.loadHistory.length > 24) state.loadHistory.shift();
    state.ramHistory.push(ram);
    if (state.ramHistory.length > 24) state.ramHistory.shift();

    const pgTopoSig = JSON.stringify(
      (snap.lanes || []).map((l) => [
        l.id, l.stage, l.label, l.provider, l.enabled, l.state,
        l.slots?.job_busy, l.slots?.job_total, l.slots?.browser_busy, l.slots?.browser_total,
        l.ready_reason,
      ])
    );
    const pgTopoChanged = pgTopoSig !== state.lastPgTopoSig;
    state.lastPgTopoSig = pgTopoSig;

    renderTopbar();
    if (state.tab === "dispatch") runway.update(state.fleet, state.dispatchFleetOffline);
    if (state.tab === "topology") orbit.update(state.fleet, false);
    renderTopology({ preserveInspectorFocus });
    renderCatalog();
    renderPlaygroundLanes();
    if (state.tab === "playground" && pgTopoChanged) {
      updatePgRoutePreview();
    }
  }

  async function loadFleet({ silent = false } = {}) {
    try {
      const snap = await api("/api/fleet");
      applyFleetSnapshot(snap, { preserveInspectorFocus: silent });
    } catch (e) {
      if (e.message !== "Authentication required") {
        state.dispatchFleetOffline = true;
        if (state.tab === "dispatch") runway.update(state.fleet, true);
        if (state.tab === "topology") orbit.update(state.fleet, true);
        setOffline(true, `Unable to reach Boxlane server (${e.message}). Retrying...`);
        if (!silent) toast(`Failed to load fleet: ${e.message}`, "err");
      }
    }
  }

  async function loadPreflight() {
    try {
      state.preflight = await api("/api/preflight");
      renderCatalog();
    } catch {}
  }

  async function loadHooks() {
    try {
      const res = await api("/api/hooks");
      state.hooks = res.harnesses || [];
      state.hookGuides = res.guides || [];
      $("pillHooks").textContent = String(state.hooks.filter((h) => h.installed).length);
      const settings = res.settings || {};
      const sw = $("masterHooksSwitch");
      if (sw) {
        sw.checked = settings.auto_offload_hooks !== false;
        $("masterHooksLabel").textContent = sw.checked ? "Auto-offload active" : "Auto-offload paused";
      }
      if ($("rulesOffload") && document.activeElement !== $("rulesOffload")) {
        $("rulesOffload").value = (settings.custom_offload_patterns || []).join("\n");
      }
      if ($("rulesLocal") && document.activeElement !== $("rulesLocal")) {
        $("rulesLocal").value = (settings.custom_local_patterns || []).join("\n");
      }
      renderHooks();
      renderHookGuides();
      requestAnimationFrame(updateNavIndicator);
    } catch (e) {
      if (e.message !== "Authentication required") toast(`Failed to load hooks: ${e.message}`, "err");
    }
  }

  async function loadHistory() {
    try {
      const qs = new URLSearchParams({
        range: String(state.historyRange),
        limit: "120",
      });
      if (state.histFilters.q) qs.set("q", state.histFilters.q);
      if (state.histFilters.lane) qs.set("lane", state.histFilters.lane);
      if (state.histFilters.status) qs.set("status", state.histFilters.status);
      if (state.histFilters.workload) qs.set("workload", state.histFilters.workload);
      state.history = await api(`/api/history?${qs.toString()}`);
      renderHistory();
    } catch (e) {
      if (e.message !== "Authentication required") toast(`Failed to load history: ${e.message}`, "err");
    }
  }

  function startSSE() {
    if (typeof EventSource === "undefined") return;
    stopSSEReconnectTimer();
    if (state.sse) {
      try { state.sse.close(); } catch {}
      state.sse = null;
    }
    const es = new EventSource("/api/stream");
    state.sse = es;
    es.addEventListener("fleet", (ev) => {
      state.sseBackoffMs = 2000;
      try {
        const snap = JSON.parse(ev.data);
        if (state.offline) setOffline(false);
        applyFleetSnapshot(snap, { preserveInspectorFocus: true });
      } catch {}
    });
    es.onerror = async () => {
      if (state.sse !== es) return;
      es.close();
      state.sse = null;
      state.dispatchFleetOffline = true;
      if (state.tab === "dispatch") runway.update(state.fleet, true);
      if (state.tab === "topology") orbit.update(state.fleet, true);
      stopSSEReconnectTimer();
      if (!$("authGate").hidden) return;
      try {
        const r = await fetch("/api/health");
        if (r.ok) {
          const h = await r.json();
          applyModeFlags({
            readOnly: h.read_only,
            authRequired: h.auth_required,
            authenticated: h.authenticated,
          });
          if (h.auth_required && !h.authenticated) {
            showAuthGate();
            return;
          }
        }
      } catch {}
      if (!document.hidden && $("authGate").hidden && !state.sse) {
        const delay = Math.min(15000, Math.max(2000, state.sseBackoffMs || 2000));
        state.sseBackoffMs = Math.min(15000, delay * 2);
        state.sseReconnectTimer = setTimeout(() => {
          state.sseReconnectTimer = null;
          if (!document.hidden && !state.sse && $("authGate").hidden) startSSE();
        }, delay);
      }
    };
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && $("authGate").hidden) {
      const closed = !state.sse || (typeof EventSource !== "undefined" && state.sse.readyState === EventSource.CLOSED);
      if (closed) {
        state.sseBackoffMs = 2000;
        stopSSEReconnectTimer();
        startSSE();
        loadFleet({ silent: true });
      }
    }
  });

  // ---------- RENDER TOPBAR ----------
  function renderTopbar() {
    const f = state.fleet;
    if (!f) return;
    const h = f.host;
    $("hostText").textContent = `${h.hostname} · ${h.cores}c · ${h.load[0]} load · ${h.mem_available_gib}G free`;
    const dot = $("hostDot");
    if (dot) {
      const st = h.load_status || "ok";
      dot.className = `status-dot ${st === "danger" ? "dot-danger" : st === "warn" ? "dot-warn" : "dot-ok"}`;
    }
    $("hostPill").title = `${h.hostname} (${h.os}/${h.arch}) · Load 1m/5m/15m: ${h.load.join(" / ")} · Click for system doctor`;
    $("pillLanes").textContent = String(f.lanes.length);
    $("pillLanes").title = f.lanes.length === 1 ? "1 lane" : f.lanes.length + " lanes";
    $("nav-topology").setAttribute("aria-label", "Topology, " + $("pillLanes").title);
    if (f.catalog) $("pillProviders").textContent = String(f.catalog.length);
    requestAnimationFrame(updateNavIndicator);
  }

  // ---------- RENDER ONBOARDING ----------
  function renderOnboarding() {
    const card = $("onboardingCard");
    const f = state.fleet;
    if (!card || !f) return;
    const remoteCount = f.lanes.filter((l) => l.provider !== "local").length;
    if (remoteCount > 0 || state.onboardingDismissed || f.demo) {
      card.hidden = true;
      return;
    }
    const hooksInstalled = state.hooks.filter((h) => h.installed).length;
    card.hidden = false;
    card.innerHTML = `
      <div class="onboard-head">
        <div>
          <h2 class="onboard-title">Get your compute fleet running in 60 seconds</h2>
          <p class="onboard-sub">Right now only Local Host is active. Connect a free cloud VM or SSH worker to offload heavy builds and Playwright suites.</p>
        </div>
        <button class="btn btn-sm btn-ghost" id="btnDismissOnboard" type="button">Dismiss</button>
      </div>
      <div class="onboard-steps">
        <div class="onboard-step ${remoteCount > 0 ? "done" : ""}">
          <div class="onboard-step-head"><span>1. Connect a remote worker</span><span class="meta-mono">${remoteCount > 0 ? "Done" : "Step 1"}</span></div>
          <div class="onboard-step-desc">Start with our $0/mo free starter stack (InstaBox, Freestyle, Codespaces, Altare) or plug in any SSH server.</div>
          <button class="btn btn-sm btn-primary" id="btnOnboardProviders" type="button">Browse starter stack</button>
        </div>
        <div class="onboard-step ${hooksInstalled > 0 ? "done" : ""}">
          <div class="onboard-step-head"><span>2. Enable agent hooks</span><span class="meta-mono">${hooksInstalled > 0 ? `${hooksInstalled} active` : "Step 2"}</span></div>
          <div class="onboard-step-desc">Install PreToolUse interception so Claude Code, Codex, and Antigravity offload heavy suites automatically.</div>
          <button class="btn btn-sm" id="btnOnboardHooks" type="button">Configure hooks</button>
        </div>
        <div class="onboard-step">
          <div class="onboard-step-head"><span>3. Run a live smoke test</span><span class="meta-mono">Step 3</span></div>
          <div class="onboard-step-desc">Verify routing, workspace sync, and streaming terminal output directly from the Playground.</div>
          <button class="btn btn-sm" id="btnOnboardRun" type="button">Open playground</button>
        </div>
      </div>
    `;
    $("btnDismissOnboard").onclick = () => {
      state.onboardingDismissed = true;
      localStorage.setItem("boxlane.onboarding.dismissed", "1");
      card.hidden = true;
    };
    $("btnOnboardProviders").onclick = () => {
      state.providerStack = "free";
      setTab("providers");
      renderCatalog();
    };
    $("btnOnboardHooks").onclick = () => setTab("hooks");
    $("btnOnboardRun").onclick = () => setTab("playground");
  }

  // ---------- RENDER TOPOLOGY (3-STAGE LIVE FLOW + OPT-IN SIMULATOR) ----------
  function getActiveScenarioResult() {
    const f = state.fleet;
    if (!f || !isSimMode()) return { selected_lane: null, skipped: [] };
    if (state.scenario === "custom") {
      return state.customSim.result || f.scenarios.job || { selected_lane: null, skipped: [] };
    }
    return f.scenarios[state.scenario] || { selected_lane: null, skipped: [] };
  }

  async function refreshCustomSimulation() {
    try {
      const qs = new URLSearchParams({
        browser: state.customSim.browser ? "1" : "0",
        docker: state.customSim.docker ? "1" : "0",
        timeout: String(state.customSim.timeout),
      });
      state.customSim.result = await api(`/api/route/simulate?${qs.toString()}`);
      renderTopology({ forceLanes: true, animateWaterfall: true });
    } catch {}
  }

  function laneSubtitle(l) {
    const parts = [];
    if (l.instances && l.instances.length > 1) {
      parts.push(`${l.instances.length} instances`);
    } else if (l.config && l.config.host) {
      parts.push(l.config.host);
    } else if (l.config && l.config.repo) {
      parts.push(l.config.repo);
    } else if (l.config && l.config.box) {
      parts.push(l.config.box);
    } else if (l.id !== l.provider) {
      parts.push(l.id);
    }
    if (l.ready_reason) {
      parts.push(shortSkipReason(l.ready_reason));
    } else {
      parts.push(l.state);
    }
    return parts.join(" · ");
  }

  function primaryLaneWorkload(lane) {
    const jobs = lane.active_jobs || [];
    if (jobs.some((j) => j.workload === "browser" || j.kind === "browser")) return "browser";
    if (jobs.some((j) => j.workload === "docker")) return "docker";
    if (jobs.some((j) => j.workload === "build")) return "build";
    return "test";
  }

  function setHoverTrace(laneId = null, slotId = null) {
    const stage = $("topologyStage");
    if (!stage) return;
    const active = Boolean(laneId || slotId);
    stage.classList.toggle("is-tracing", active);
    stage.querySelectorAll(".conduit-group").forEach((g) => {
      const match = (slotId && g.dataset.slotId === slotId) || (laneId && g.dataset.laneId === laneId);
      g.classList.toggle("is-traced", Boolean(active && match));
    });
    stage.querySelectorAll(".origin-card").forEach((el) => {
      const match = (slotId && el.dataset.slotId === slotId) || (!slotId && laneId && el.dataset.laneId === laneId);
      el.classList.toggle("is-traced", Boolean(active && match));
    });
    stage.querySelectorAll(".lane-card").forEach((el) => {
      el.classList.toggle("is-traced", Boolean(active && laneId && el.dataset.laneId === laneId));
    });
    stage.querySelectorAll(".lane-proc-row").forEach((el) => {
      const match = (slotId && el.dataset.slotId === slotId) || (!slotId && laneId && el.dataset.laneId === laneId);
      el.classList.toggle("is-traced", Boolean(active && match));
    });
  }

  async function stopSlotJob(slotId) {
    try {
      const res = await api("/api/action", {
        method: "POST",
        body: JSON.stringify({ action: "kill_slot", slot_id: slotId }),
      });
      if (state.selectedJobSlotId === slotId) state.selectedJobSlotId = null;
      toast(res.message || "Stopped running job");
      await loadFleet();
    } catch (e) {
      toast(e.message, "err");
    }
  }

  function selectActiveJob(slotId, laneId) {
    state.selectedJobSlotId = slotId;
    if (laneId) {
      state.selectedLaneId = laneId;
      state.userPickedLane = true;
    }
    renderTopology({ forceLanes: true });
    if (window.innerWidth <= 1160) {
      openMobileJobSheet(slotId);
    }
  }

  function renderOrigins(f) {
    const list = $("originsList");
    const countEl = $("originsCount");
    if (!list || !f) return;

    const jobs = f.active_jobs || [];
    const recent = f.recent_events || [];
    const hooks = f.hooks_summary || [];

    if (countEl) {
      countEl.textContent = jobs.length > 0 ? `${jobs.length} live` : "Listening";
      countEl.style.color = jobs.length > 0 ? "var(--info)" : "";
    }

    const origSig = JSON.stringify({
      selJob: state.selectedJobSlotId,
      jobs: jobs.map((j) => [j.slot_id, j.lane_id, j.project, j.origin_id, j.workload, j.summary, j.skipped?.length || 0]),
      recent: recent.slice(0, 4).map((e) => [e.ts, e.lane_id, e.ok, e.project, e.duration_sec]),
      hooks: hooks.map((h) => [h.id, h.installed, h.detected]),
    });
    if (origSig === state.lastOriginsSig) return;
    state.lastOriginsSig = origSig;

    const nowSec = Date.now() / 1000;
    const laneNameById = Object.fromEntries((f.lanes || []).map((l) => [l.id, l.label]));
    const html = [];

    if (jobs.length > 0) {
      jobs.forEach((j) => {
        const elapsed = j.started_epoch ? Math.max(0, Math.floor(nowSec - Number(j.started_epoch))) : 0;
        const wl = j.workload || (j.kind === "browser" ? "browser" : "job");
        const proj = j.project || "workspace";
        const caller = j.origin_label || "Local CLI";
        const targetLabel = j.lane_label || laneNameById[j.lane_id] || j.lane_id;
        const hops = (j.skipped || []).length;
        const isSel = state.selectedJobSlotId === j.slot_id;
        html.push(`
          <div class="origin-card is-live ${isSel ? "is-selected" : ""}" data-slot-id="${esc(j.slot_id)}" data-lane-id="${esc(j.lane_id)}" data-wl="${esc(wl)}" tabindex="0" role="button" aria-label="Running ${esc(wl)} from ${esc(proj)} on ${esc(targetLabel)}">
            <div class="origin-top">
              <span class="origin-who">
                <span class="origin-agent-icon">${harnessIcon(j.origin_id)}</span>
                <span class="origin-project" title="${esc(j.cwd || proj)}">${esc(proj)}</span>
              </span>
              <span class="origin-timer job-elapsed" data-started="${j.started_epoch || ""}">${formatDuration(elapsed)}</span>
            </div>
            <div class="origin-sub">
              <span class="origin-caller">${esc(caller)}</span>
              <span class="wl-tag wl-${esc(wl)}">${esc(wl)}</span>
            </div>
            <div class="origin-cmd" title="${esc(j.cmd || "")}">${esc(j.summary || j.cmd || "")}</div>
            <div class="origin-dest">
              <span class="origin-dest-target">→ #${j.stage || "?"} ${esc(targetLabel)}</span>
              ${hops > 0 ? `<span class="origin-hop" title="Spilled over past ${hops} lane(s)">${hops} hop${hops > 1 ? "s" : ""}</span>` : `<span class="meta-mono">${esc(j.instance || "")}</span>`}
            </div>
            <span class="origin-port" aria-hidden="true"></span>
          </div>
        `);
      });

      if (recent.length > 0) {
        html.push(`<div class="origin-section-label"><span>Recent arrivals</span><span>${Math.min(3, recent.length)}</span></div>`);
        recent.slice(0, 3).forEach((ev, idx) => {
          const targetLabel = laneNameById[ev.lane_id] || ev.lane_id;
          html.push(`
            <div class="origin-recent-row" data-recent-idx="${idx}" data-lane-id="${esc(ev.lane_id)}" tabindex="0" role="button" title="${esc(ev.cmd || "")}">
              <div class="origin-recent-top">
                <span class="origin-recent-proj">
                  <span class="status-dot ${ev.ok ? "dot-ok" : "dot-danger"}"></span>
                  <span>${esc(ev.project || ev.origin_label || "job")}</span>
                </span>
                <span class="meta-mono">${formatDuration(ev.duration_sec)}</span>
              </div>
              <div class="origin-recent-meta">
                <span>→ ${esc(targetLabel)}</span>
                <span>${formatRelativeTime(ev.ts)}</span>
              </div>
            </div>
          `);
        });
      }
    } else {
      const readySources = hooks.filter((h) => h.installed || h.detected).slice(0, 4);
      html.push(`<div class="origin-section-label"><span>Connected sources</span><span>Ready</span></div>`);
      if (readySources.length) {
        readySources.forEach((h) => {
          html.push(`
            <div class="origin-source-node" data-source-id="${esc(h.id)}">
              <span class="origin-source-left">
                ${harnessIcon(h.id)}
                <span class="origin-source-name">${esc(h.name)}</span>
              </span>
              <span class="status-dot ${h.installed ? "dot-ok" : "dot-muted"}" title="${h.installed ? "Auto-offload hook active" : "Detected (hook not installed)"}"></span>
              <span class="origin-port" aria-hidden="true"></span>
            </div>
          `);
        });
      }
      html.push(`
        <div class="origin-source-node" data-source-id="cli">
          <span class="origin-source-left">
            ${harnessIcon("cli")}
            <span class="origin-source-name">Local CLI · boxlane run</span>
          </span>
          <span class="status-dot dot-ok" title="CLI router ready"></span>
          <span class="origin-port" aria-hidden="true"></span>
        </div>
      `);

      if (recent.length > 0) {
        html.push(`<div class="origin-section-label"><span>Recent offloads</span><span>${Math.min(4, recent.length)}</span></div>`);
        recent.slice(0, 4).forEach((ev, idx) => {
          const targetLabel = laneNameById[ev.lane_id] || ev.lane_id;
          html.push(`
            <div class="origin-recent-row" data-recent-idx="${idx}" data-lane-id="${esc(ev.lane_id)}" tabindex="0" role="button" title="${esc(ev.cmd || "")}">
              <div class="origin-recent-top">
                <span class="origin-recent-proj">
                  <span class="status-dot ${ev.ok ? "dot-ok" : "dot-danger"}"></span>
                  <span>${esc(ev.project || ev.origin_label || "job")}</span>
                </span>
                <span class="meta-mono">${formatDuration(ev.duration_sec)}</span>
              </div>
              <div class="origin-recent-meta">
                <span>${esc(ev.origin_label || "CLI")} → ${esc(targetLabel)}</span>
                <span>${formatRelativeTime(ev.ts)}</span>
              </div>
            </div>
          `);
        });
      }
    }

    list.innerHTML = html.join("");

    list.querySelectorAll(".origin-card.is-live").forEach((el) => {
      el.onmouseenter = () => setHoverTrace(el.dataset.laneId, el.dataset.slotId);
      el.onmouseleave = () => setHoverTrace(null, null);
      const openJob = () => {
        selectActiveJob(el.dataset.slotId, el.dataset.laneId);
        const targetCard = document.querySelector(`.lane-card[data-lane-id="${CSS.escape(el.dataset.laneId)}"]`);
        if (targetCard) targetCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
      };
      el.onclick = openJob;
      el.onkeydown = (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          openJob();
        }
      };
    });

    list.querySelectorAll(".origin-recent-row").forEach((el) => {
      el.onmouseenter = () => setHoverTrace(el.dataset.laneId, null);
      el.onmouseleave = () => setHoverTrace(null, null);
      const openRecent = () => {
        const evObj = recent[Number(el.dataset.recentIdx)];
        if (evObj) openHistoryDetail(evObj);
      };
      el.onclick = openRecent;
      el.onkeydown = (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          openRecent();
        }
      };
    });
  }

  function renderTopology({ preserveInspectorFocus = false, forceLanes = false, animateWaterfall = false } = {}) {
    const f = state.fleet;
    if (!f) return;
    renderOnboarding();

    const lanes = f.lanes;
    const jobs = f.active_jobs || [];
    const readyCount = lanes.filter((l) => l.state === "ready" || l.state === "busy").length;
    const totalJobSlots = lanes.filter((l) => l.enabled && l.configured).reduce((a, l) => a + l.slots.job_total, 0);
    const busyJobSlots = lanes.reduce((a, l) => a + l.slots.job_busy, 0);
    const slotPct = totalJobSlots ? Math.min(100, Math.round((busyJobSlots / totalJobSlots) * 100)) : 0;
    const activeCount = jobs.length;
    const cloudActive = jobs.filter((j) => j.provider !== "local").length;
    const localActive = activeCount - cloudActive;
    const loadSt = f.host.load_status || "ok";
    const loadValCls = loadSt === "danger" ? "is-danger" : loadSt === "warn" ? "is-warn" : "";
    const memPct = f.host.mem_used_pct != null ? Math.min(100, Math.round(f.host.mem_used_pct)) : null;
    const simActive = isSimMode();

    document.body.classList.toggle("is-offloading", activeCount > 0);
    const shell = $("topologyStageShell");
    if (shell) {
      shell.classList.toggle("has-live-traffic", activeCount > 0);
      shell.classList.toggle("is-sim-mode", simActive);
    }

    // Group active jobs by destination lane for instant visibility
    const destCounts = [];
    const destMap = new Map();
    jobs.forEach((j) => {
      const label = j.lane_label || j.lane_id;
      if (!destMap.has(j.lane_id)) {
        const rec = { id: j.lane_id, label, count: 0 };
        destMap.set(j.lane_id, rec);
        destCounts.push(rec);
      }
      destMap.get(j.lane_id).count += 1;
    });

    const stats = f.recent_stats || {};
    const shieldPct = activeCount > 0
      ? Math.round((cloudActive / activeCount) * 100)
      : stats.offload_pct != null
        ? Math.round(stats.offload_pct)
        : null;
    const cpuSavedTxt = stats.cpu_saved_sec > 0 ? `${formatDuration(stats.cpu_saved_sec)} saved off host` : `${readyCount}/${lanes.length} lanes ready`;

    $("kpiRow").innerHTML = `
      <div class="metric-cell">
        <div class="metric-top-row">
          <span class="metric-label">Active offloads</span>
          <span class="meta-mono">${busyJobSlots}/${totalJobSlots} slots</span>
        </div>
        <div class="metric-value-row">
          <span class="metric-val ${activeCount > 0 ? "is-info" : ""}">${activeCount}</span>
          <span class="metric-unit">${activeCount > 0 ? `${cloudActive} cloud · ${localActive} local` : "standby"}</span>
        </div>
        ${
          destCounts.length > 0
            ? `<div class="metric-dest-row">${destCounts.map((d) => `<span class="metric-dest-pill">${esc(d.label)} ×${d.count}</span>`).join("")}</div>`
            : `<span class="metric-sub">No active tasks across fleet</span>`
        }
        <div class="metric-bar-track"><div class="metric-bar-fill ${activeCount > 0 ? "is-info" : ""}" style="width:${slotPct}%"></div></div>
      </div>
      <div class="metric-cell">
        <div class="metric-top-row">
          <span class="metric-label">Host offload shield</span>
          <span class="meta-mono">${readyCount}/${lanes.length} ready</span>
        </div>
        <div class="metric-value-row">
          <span class="metric-val is-accent">${shieldPct != null ? `${shieldPct}%` : `${readyCount}`}</span>
          <span class="metric-unit">${shieldPct != null ? "remote" : `/ ${lanes.length} lanes`}</span>
        </div>
        <span class="metric-sub">${esc(activeCount > 0 && cloudActive > 0 ? `Heavy work offloaded · ${cpuSavedTxt}` : cpuSavedTxt)}</span>
      </div>
      <div class="metric-cell">
        <div class="metric-top-row">
          <span class="metric-label">Local host (${esc(f.host.hostname)})</span>
          ${renderSparkline(state.loadHistory, loadSt === "danger" ? "var(--danger)" : loadSt === "warn" ? "var(--warn)" : "var(--accent)")}
        </div>
        <div class="metric-value-row">
          <span class="metric-val ${loadValCls}">${esc(f.host.load[0])}</span>
          <span class="metric-unit">load 1m</span>
        </div>
        <span class="metric-sub">${esc(f.host.cores)} CPU cores · ${esc(f.host.os)}/${esc(f.host.arch)}</span>
      </div>
      <div class="metric-cell">
        <div class="metric-top-row">
          <span class="metric-label">Host free memory</span>
          ${renderSparkline(state.ramHistory, "var(--info)")}
        </div>
        <div class="metric-value-row">
          <span class="metric-val">${esc(f.host.mem_available_gib)}</span>
          <span class="metric-unit">GiB</span>
        </div>
        <span class="metric-sub">${f.host.mem_total_gib ? `${esc(f.host.mem_total_gib)} GiB total${memPct != null ? ` (${memPct}% used)` : ""}` : "Available host RAM"}</span>
      </div>
    `;

    // Update Local Machine & Router Reactor Core
    const hub = $("dispatchHub");
    if (hub) {
      hub.classList.toggle("is-offloading", activeCount > 0);
      hub.classList.toggle("is-simulating", simActive && activeCount === 0);
    }
    if ($("hubHostName")) $("hubHostName").textContent = f.host.hostname || "localhost";
    if ($("hubHostMeta")) $("hubHostMeta").textContent = `${f.host.cores}c · ${f.host.os}/${f.host.arch}`;
    if ($("hubCpuVal")) $("hubCpuVal").textContent = String(f.host.load[0]);
    if ($("hubCpuBar")) {
      const cpuBarPct = Math.min(100, Math.round((Number(f.host.load[0] || 0) / Math.max(1, Number(f.host.cores || 4))) * 100));
      $("hubCpuBar").style.width = `${cpuBarPct}%`;
      $("hubCpuBar").className = `hub-vital-fill ${loadSt === "danger" ? "is-danger" : loadSt === "warn" ? "is-warn" : ""}`;
    }
    if ($("hubRamVal")) $("hubRamVal").textContent = `${f.host.mem_available_gib}G`;
    if ($("hubRamBar")) {
      const freePct = memPct != null ? Math.max(4, 100 - memPct) : 50;
      $("hubRamBar").style.width = `${freePct}%`;
    }
    if ($("hubActive")) $("hubActive").textContent = activeCount > 0 ? `${activeCount} live offload${activeCount === 1 ? "" : "s"}` : "0 active jobs";
    const hubDot = $("hubActiveDot");
    const hubPill = $("hubStatusPill");
    if (hubDot) hubDot.className = `status-dot ${activeCount > 0 ? "dot-info dot-pulse" : "dot-ok"}`;
    if (hubPill) {
      hubPill.textContent = activeCount > 0 ? "Offloading" : simActive ? "Preview" : "Standby";
      hubPill.classList.toggle("is-routing", activeCount > 0);
      hubPill.classList.toggle("is-sim", simActive && activeCount === 0);
    }
    if ($("hubShieldNote")) {
      $("hubShieldNote").textContent =
        activeCount > 0
          ? cloudActive > 0
            ? `${cloudActive} running remotely · host protected`
            : `${localActive} gated on local flock slot`
          : `${readyCount} of ${lanes.length} lanes ready`;
    }

    // Update Active filter count
    if ($("activeFilterCount")) $("activeFilterCount").textContent = String(lanes.filter((l) => (l.active_jobs || []).length > 0 || l.slots.job_busy > 0 || l.slots.browser_busy > 0).length);
    if ($("lanesStageSummary")) {
      const busyLaneCount = destCounts.length;
      $("lanesStageSummary").textContent = busyLaneCount > 0 ? `${busyLaneCount} active · ${readyCount} ready` : `${readyCount}/${lanes.length} ready`;
    }

    // Mode bar: Live Traffic button + Simulate route segmented pills
    const cmdBar = $("commandBar");
    if (cmdBar) {
      cmdBar.classList.toggle("is-live-active", !simActive && activeCount > 0);
      cmdBar.classList.toggle("is-simulating", simActive);
    }
    const liveBtn = $("btnLiveMode");
    if (liveBtn) {
      liveBtn.classList.toggle("active", !simActive);
      liveBtn.onclick = () => {
        state.scenario = "live";
        $("customSimBar").hidden = true;
        renderTopology({ forceLanes: true });
      };
    }
    const liveDot = $("liveModeDot");
    if (liveDot) {
      liveDot.className = `status-dot ${activeCount > 0 ? "dot-info dot-pulse" : "dot-ok"}`;
    }

    $("scenarioPills").innerHTML = SCENARIOS.map(
      ([k, lbl]) => `<button class="seg-btn ${state.scenario === k ? "active" : ""}" data-scen="${k}" type="button">${esc(lbl)}</button>`
    ).join("");
    $("scenarioPills").querySelectorAll("button").forEach((b) => {
      b.onclick = () => {
        state.scenario = state.scenario === b.dataset.scen ? "live" : b.dataset.scen;
        $("customSimBar").hidden = state.scenario !== "custom";
        if (state.scenario === "custom") {
          refreshCustomSimulation();
        } else {
          renderTopology({ forceLanes: true, animateWaterfall: state.scenario !== "live" });
        }
      };
    });
    $("customSimBar").hidden = state.scenario !== "custom";

    const scen = getActiveScenarioResult();
    const skipMap = {};
    if (simActive) {
      (scen.skipped || []).forEach((s) => {
        skipMap[s.lane_id] = s.reason;
      });
    }

    const readout = $("scenarioSummary");
    readout.classList.toggle("is-live-flow", !simActive && activeCount > 0);
    readout.classList.toggle("is-sim-preview", simActive);
    readout.classList.toggle("is-none", simActive && !scen.selected_lane);

    if (!simActive) {
      if (activeCount > 0) {
        const targetSummary = destCounts.map((d) => `${d.label} (${d.count})`).join(", ");
        readout.innerHTML = `
          <span class="status-dot dot-info dot-pulse"></span>
          <span>${esc(f.host.hostname)}</span>
          <span style="opacity:.55">→</span>
          <span class="route-target">${esc(targetSummary)}</span>
        `;
      } else {
        readout.innerHTML = `
          <span class="status-dot dot-ok"></span>
          <span>Live standby</span>
          <span style="opacity:.55">·</span>
          <span>0 active jobs (idle trails off)</span>
        `;
      }
    } else {
      const scenLabel =
        state.scenario === "custom"
          ? `Custom (${state.customSim.browser ? "Browser · " : ""}${state.customSim.docker ? "Docker · " : ""}${Math.round(state.customSim.timeout / 60)}m)`
          : SCENARIO_LABELS[state.scenario] || state.scenario;
      if (scen.selected_lane) {
        const hitLane = lanes.find((x) => x.id === scen.selected_lane);
        const hitName = hitLane ? hitLane.label : scen.selected_lane;
        readout.innerHTML = `
          <span class="status-dot dot-ok"></span>
          <span>Preview ${esc(scenLabel)}</span>
          <span style="opacity:.55">→</span>
          <span class="route-target">#${scen.selected_stage} ${esc(hitName)}</span>
          <button class="route-exit-btn" id="btnExitSim" type="button">Back to live</button>
        `;
      } else {
        const reasonTxt = scen.reason ? String(scen.reason).trim() : "";
        readout.innerHTML = `
          <span class="status-dot dot-warn"></span>
          <span class="route-target">No eligible lane for ${esc(scenLabel)}</span>
          ${reasonTxt ? `<span class="route-reason" title="${esc(reasonTxt)}">· ${esc(reasonTxt)}</span>` : ""}
          <button class="route-exit-btn" id="btnExitSim" type="button">Back to live</button>
        `;
      }
      const exitBtn = $("btnExitSim");
      if (exitBtn) {
        exitBtn.onclick = () => {
          state.scenario = "live";
          $("customSimBar").hidden = true;
          renderTopology({ forceLanes: true });
        };
      }
    }

    if ($("stageModeHint")) {
      $("stageModeHint").textContent = state.readOnly
        ? "Read-only telemetry · Hover any request or lane to trace"
        : simActive
          ? "Simulation preview (dashed green) · Real live streams stay glowing"
          : "Live traffic only · Idle lanes stay quiet · Hover any request or lane to trace";
    }

    // Auto-focus first actively running lane in Inspector if user hasn't picked one yet
    if (!state.userPickedLane && !state.selectedJobSlotId) {
      const firstBusy = lanes.find((l) => (l.active_jobs || []).length > 0 || l.slots.job_busy > 0 || l.slots.browser_busy > 0);
      if (firstBusy) state.selectedLaneId = firstBusy.id;
    }

    // Render Stage 1: Request Origins
    renderOrigins(f);

    // Filter lanes if user toggled "Active"
    const visibleLanes =
      state.laneFilter === "active"
        ? lanes.filter((l) => (l.active_jobs || []).length > 0 || l.slots.job_busy > 0 || l.slots.browser_busy > 0)
        : lanes;

    // Keyed structural signature prevents 1.5s SSE wipes from resetting SVG animations or hover states
    const topoSig = JSON.stringify({
      d: state.density,
      lf: state.laneFilter,
      sc: state.scenario,
      ro: state.readOnly,
      sel: state.selectedLaneId,
      selJob: state.selectedJobSlotId,
      hit: simActive ? scen.selected_lane : null,
      scenReason: simActive ? (scen.reason || "") : "",
      skips: skipMap,
      lat: state.latencies,
      lanes: visibleLanes.map((l) => [
        l.id, l.stage, l.label, l.state, l.enabled,
        l.slots.job_busy, l.slots.job_total, l.slots.browser_busy,
        l.budget?.pct, l.budget?.ok, l.budget?.label, l.ready_reason,
        (l.instances || []).map((i) => [
          i.instance,
          Boolean(i.health?.tripped),
          Math.ceil(Number(i.health?.remaining_sec || 0)),
          i.health?.reason || "",
        ]),
        (l.active_jobs || []).map((j) => [j.slot_id, j.project, j.summary, j.origin_id, j.workload]),
      ]),
    });

    const grid = $("lanesGrid");
    grid.classList.toggle("is-compact", state.density === "compact");

    if (forceLanes || topoSig !== state.lastFleetTopologySig) {
      state.lastFleetTopologySig = topoSig;
      const nowSec = Date.now() / 1000;

      if (!visibleLanes.length) {
        grid.innerHTML = `
          <div class="lanes-empty-filter">
            <div>No lanes have active jobs right now.</div>
            <button class="btn btn-sm" id="btnShowAllLanes" type="button" style="margin-top:8px;">Show all ${lanes.length} lanes</button>
          </div>
        `;
        const showAll = $("btnShowAllLanes");
        if (showAll) {
          showAll.onclick = () => {
            state.laneFilter = "all";
            $("laneFilterToggle")?.querySelectorAll("button").forEach((x) => x.classList.toggle("active", x.dataset.lfilter === "all"));
            renderTopology({ forceLanes: true });
          };
        }
      } else {
        grid.innerHTML = visibleLanes
          .map((l, idx) => {
            const laneJobs = l.active_jobs || [];
            const isHit = simActive && scen.selected_lane === l.id;
            const isRunning = laneJobs.length > 0 || l.slots.job_busy > 0 || l.slots.browser_busy > 0;
            const skipReason = simActive ? skipMap[l.id] : null;
            const cls = [
              "lane-card",
              state.selectedLaneId === l.id ? "selected" : "",
              isHit ? "route-hit" : "",
              isRunning ? "is-running" : "",
              skipReason ? "route-skip" : "",
              !l.enabled ? "is-disabled" : "",
            ]
              .filter(Boolean)
              .join(" ");

            const pct = l.budget && l.budget.pct != null ? Math.min(100, Math.max(0, l.budget.pct)) : null;
            const stageNum = String(l.stage).padStart(2, "0");
            const latMs = state.latencies[l.id];

            let slotMeterVisual = "";
            if (l.slots.job_total > 8) {
              const fillPct = Math.min(100, Math.round((l.slots.job_busy / Math.max(1, l.slots.job_total)) * 100));
              slotMeterVisual = `<div class="slot-cap-bar"><div class="slot-cap-fill" style="width:${fillPct}%"></div></div>`;
            } else {
              const pipTotal = Math.max(1, l.slots.job_total);
              const pipFilled = Math.min(pipTotal, l.slots.job_busy);
              slotMeterVisual = `<div class="slot-pips">${Array.from({ length: pipTotal }, (_, i) => `<span class="slot-pip ${i < pipFilled ? "filled" : ""}"></span>`).join("")}</div>`;
            }

            const inlineProcsHtml = laneJobs.length
              ? `<div class="lane-procs">
                  ${laneJobs
                    .map((j) => {
                      const elapsed = j.started_epoch ? Math.max(0, Math.floor(nowSec - Number(j.started_epoch))) : 0;
                      const wl = j.workload || (j.kind === "browser" ? "browser" : "job");
                      const isSelProc = state.selectedJobSlotId === j.slot_id;
                      return `
                        <div class="lane-proc-row ${isSelProc ? "is-selected" : ""}" data-slot-id="${esc(j.slot_id)}" data-lane-id="${esc(l.id)}" role="button" tabindex="0">
                          <div class="lane-proc-main">
                            <div class="lane-proc-head">
                              <span class="wl-tag wl-${esc(wl)}">${esc(wl)}</span>
                              <span class="lane-proc-origin">${esc(j.project || "workspace")}</span>
                              <span class="lane-proc-caller">· ${esc(j.origin_label || "CLI")}</span>
                              <span class="lane-proc-slot">· ${esc(j.instance)} #${j.slot}</span>
                            </div>
                            <div class="lane-proc-cmd" title="${esc(j.cmd || "")}">${esc(j.summary || j.cmd || "")}</div>
                          </div>
                          <div class="lane-proc-right">
                            <span class="origin-timer job-elapsed" data-started="${j.started_epoch || ""}">${formatDuration(elapsed)}</span>
                            <button class="proc-stop-btn" type="button" data-stop-slot="${esc(j.slot_id)}" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : `title="Stop process (PID ${esc(j.pid)})"`} aria-label="Stop ${esc(j.project || j.slot_id)}">${ICONS.stop}</button>
                          </div>
                        </div>`;
                    })
                    .join("")}
                </div>`
              : "";

            return `
              <article class="${cls}" data-lane-id="${esc(l.id)}" draggable="${state.readOnly ? "false" : "true"}" tabindex="0" role="button" aria-pressed="${state.selectedLaneId === l.id ? "true" : "false"}" aria-label="Lane ${l.stage}: ${esc(l.label)}, ${esc(l.state)}">
                ${isRunning ? `<div class="lane-energy-bar" aria-hidden="true"></div>` : ""}
                <div class="lane-main">
                  <div class="lane-id-cluster">
                    <span class="drag-grip" aria-hidden="true">${ICONS.grip}</span>
                    <span class="lane-stage">${stageNum}</span>
                    <span class="lane-provider-icon">${providerIcon(l.provider)}</span>
                    <div class="lane-titles">
                      <div class="lane-title-line">
                        <span class="status-dot ${dotClass(l.state)}"></span>
                        <span class="lane-name">${esc(l.label)}</span>
                        ${
                          isRunning
                            ? `<span class="lane-live-pill"><span class="proc-eq" aria-hidden="true"><span></span><span></span><span></span></span>${Math.max(laneJobs.length, l.slots.job_busy)} running</span>`
                            : ""
                        }
                        ${latMs != null ? `<span class="lane-latency">${latMs}ms</span>` : ""}
                      </div>
                      <div class="lane-sub">${esc(laneSubtitle(l))}</div>
                    </div>
                  </div>

                  <div class="lane-right">
                    <div class="slot-meter" title="Job and browser slot occupancy">
                      <span class="slot-meter-text">${l.slots.job_busy}/${l.slots.job_total}j · ${l.slots.browser_busy}/${l.slots.browser_total}b</span>
                      ${slotMeterVisual}
                    </div>
                    <div class="lane-actions-mini">
                      ${idx > 0 && state.laneFilter === "all" ? `<button class="mini-btn" type="button" data-move="up" data-id="${esc(l.id)}" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : 'title="Raise priority"'} aria-label="Move ${esc(l.label)} up">${ICONS.chevUp}</button>` : ""}
                      ${idx < visibleLanes.length - 1 && state.laneFilter === "all" ? `<button class="mini-btn" type="button" data-move="down" data-id="${esc(l.id)}" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : 'title="Lower priority"'} aria-label="Move ${esc(l.label)} down">${ICONS.chevDown}</button>` : ""}
                    </div>
                  </div>
                </div>

                ${inlineProcsHtml}

                <div class="lane-meta-rail">
                  <div class="lane-specs-inline">
                    ${l.supports_browser ? `<span class="spec-item has-cap">${ICONS.browser}<span>Browser</span></span>` : `<span class="spec-item"><span>Unit-only</span></span>`}
                    ${l.supports_docker ? `<span class="spec-item has-cap">${ICONS.docker}<span>Docker</span></span>` : ""}
                    <span class="spec-item">${ICONS.clock}<span>&le;${Math.round(l.max_timeout_sec / 60)}m</span></span>
                    ${l.budget && l.budget.label && l.budget.label !== "Unmetered" ? `<span class="spec-item"><span>${esc(l.budget.label)}</span></span>` : ""}
                  </div>
                  ${
                    isHit
                      ? `<span class="route-status-text is-hit">Preview route</span>`
                      : skipReason
                        ? `<span class="route-status-text is-skip" title="${esc(skipReason)}">Skip: ${esc(shortSkipReason(skipReason))}</span>`
                        : ""
                  }
                </div>

                ${pct !== null ? `<div class="runway-track"><div class="runway-fill ${pct > 90 ? "danger" : pct > 75 ? "warn" : ""}" style="width:${pct}%"></div></div>` : ""}
              </article>
            `;
          })
          .join("");

        bindLaneCardEvents(grid, lanes);
        if (animateWaterfall) {
          const cards = Array.from(grid.querySelectorAll(".lane-card"));
          cards.forEach((c, idx) => {
            setTimeout(() => {
              c.classList.add("waterfall-flash");
              setTimeout(() => c.classList.remove("waterfall-flash"), 360);
            }, idx * 55);
          });
        }
      }
      requestAnimationFrame(() => requestAnimationFrame(drawConduits));
    }

    const inspectorFocused = preserveInspectorFocus && $("laneInspector")?.contains(document.activeElement);
    if (!inspectorFocused) renderInspector();
    renderActiveJobs();
    renderBudgets();
  }

  function bindLaneCardEvents(grid, lanes) {
    let dragLaneId = null;

    grid.querySelectorAll(".lane-card").forEach((card) => {
      const selectLane = () => {
        state.selectedLaneId = card.dataset.laneId;
        state.userPickedLane = true;
        state.selectedJobSlotId = null;
        state.confirmDeleteLaneId = null;
        renderTopology({ forceLanes: true });
        if (window.innerWidth <= 1160) {
          openMobileInspectorSheet(state.selectedLaneId);
        }
      };

      card.onmouseenter = () => setHoverTrace(card.dataset.laneId, null);
      card.onmouseleave = () => setHoverTrace(null, null);

      card.onclick = (ev) => {
        if (ev.target.closest(".mini-btn") || ev.target.closest(".lane-proc-row") || ev.target.closest(".proc-stop-btn")) return;
        selectLane();
      };

      card.onkeydown = (ev) => {
        if (ev.target !== card) return;
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          selectLane();
        }
      };

      // Drag-and-drop priority reorder
      card.ondragstart = (ev) => {
        if (state.readOnly) {
          ev.preventDefault();
          return;
        }
        dragLaneId = card.dataset.laneId;
        card.classList.add("is-dragging");
        ev.dataTransfer.effectAllowed = "move";
        ev.dataTransfer.setData("text/plain", dragLaneId);
      };
      card.ondragend = () => {
        card.classList.remove("is-dragging");
        grid.querySelectorAll(".drag-over").forEach((el) => el.classList.remove("drag-over"));
      };
      card.ondragover = (ev) => {
        if (state.readOnly || !dragLaneId || dragLaneId === card.dataset.laneId) return;
        ev.preventDefault();
        card.classList.add("drag-over");
      };
      card.ondragleave = () => card.classList.remove("drag-over");
      card.ondrop = async (ev) => {
        if (state.readOnly) return;
        ev.preventDefault();
        card.classList.remove("drag-over");
        const targetId = card.dataset.laneId;
        if (!dragLaneId || dragLaneId === targetId) return;
        const ids = lanes.map((x) => x.id);
        const fromIdx = ids.indexOf(dragLaneId);
        const toIdx = ids.indexOf(targetId);
        if (fromIdx < 0 || toIdx < 0) return;
        ids.splice(fromIdx, 1);
        ids.splice(toIdx, 0, dragLaneId);
        try {
          await api("/api/lanes/reorder", { method: "POST", body: JSON.stringify({ ids }) });
          toast(`Moved ${dragLaneId} to stage #${toIdx + 1}`);
          await loadFleet();
        } catch (e) {
          toast(e.message, "err");
        }
      };
    });

    grid.querySelectorAll(".lane-proc-row").forEach((row) => {
      row.onmouseenter = (ev) => {
        ev.stopPropagation();
        setHoverTrace(row.dataset.laneId, row.dataset.slotId);
      };
      row.onmouseleave = () => setHoverTrace(null, null);
      row.onclick = (ev) => {
        if (ev.target.closest(".proc-stop-btn")) return;
        ev.stopPropagation();
        selectActiveJob(row.dataset.slotId, row.dataset.laneId);
      };
      row.onkeydown = (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          ev.stopPropagation();
          selectActiveJob(row.dataset.slotId, row.dataset.laneId);
        }
      };
    });

    grid.querySelectorAll("[data-stop-slot]").forEach((btn) => {
      btn.onclick = (ev) => {
        ev.stopPropagation();
        if (state.readOnly) return;
        stopSlotJob(btn.dataset.stopSlot);
      };
    });

    grid.querySelectorAll(".mini-btn").forEach((btn) => {
      btn.onclick = async (ev) => {
        ev.stopPropagation();
        if (state.readOnly) return;
        const id = btn.dataset.id;
        const dir = btn.dataset.move;
        const ids = lanes.map((x) => x.id);
        const i = ids.indexOf(id);
        const j = dir === "up" ? i - 1 : i + 1;
        if (i < 0 || j < 0 || j >= ids.length) return;
        [ids[i], ids[j]] = [ids[j], ids[i]];
        try {
          await api("/api/lanes/reorder", { method: "POST", body: JSON.stringify({ ids }) });
          await loadFleet();
        } catch (e) {
          toast(e.message, "err");
        }
      };
    });
  }

  // ---------- DUAL OPTICAL CONDUIT BUS (INBOUND + OUTBOUND) ----------
  function drawConduits() {
    const svg = $("conduitSvg");
    const inSvg = $("inboundSvg");
    const hub = $("dispatchHub");
    const portOut = $("hubPort");
    const portIn = $("hubPortIn");
    const grid = $("lanesGrid");
    const originsList = $("originsList");
    if (!svg || !hub || !grid || !state.fleet) return;

    const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const simActive = isSimMode();

    // 1. INBOUND CONDUITS (Request Origins -> Local Machine Router Core)
    if (inSvg && originsList) {
      const inRect = inSvg.getBoundingClientRect();
      if (inRect.width > 4 && inRect.height > 4) {
        const anchorIn = portIn ? portIn.getBoundingClientRect() : hub.getBoundingClientRect();
        const endX = inRect.width;
        const endY = Math.max(12, Math.min(inRect.height - 12, anchorIn.top + anchorIn.height / 2 - inRect.top));
        const liveOrigins = Array.from(originsList.querySelectorAll(".origin-card.is-live"));
        const standbySources = Array.from(originsList.querySelectorAll(".origin-source-node"));
        const inLayers = [];

        if (liveOrigins.length > 0) {
          liveOrigins.forEach((card, idx) => {
            const r = card.getBoundingClientRect();
            const y1 = r.top + r.height / 2 - inRect.top;
            const c1x = inRect.width * 0.52;
            const c2x = inRect.width * 0.48;
            const d = `M 0 ${y1.toFixed(1)} C ${c1x.toFixed(1)} ${y1.toFixed(1)}, ${c2x.toFixed(1)} ${endY.toFixed(1)}, ${endX.toFixed(1)} ${endY.toFixed(1)}`;
            const wl = card.dataset.wl || "test";
            const wlCls = wl === "browser" ? "wl-browser" : wl === "docker" ? "wl-docker" : "";
            const dur = (1.15 + (idx % 3) * 0.14).toFixed(2);
            const negBegin = (-((idx * 0.37) % Number(dur))).toFixed(2);
            inLayers.push(`
              <g class="conduit-group" data-slot-id="${esc(card.dataset.slotId)}" data-lane-id="${esc(card.dataset.laneId)}">
                <path class="conduit-live-halo ${wlCls}" d="${d}"/>
                <path class="conduit-live ${wlCls}" d="${d}"/>
                ${!reduceMotion ? `<path class="conduit-live-stream" d="${d}"/>` : ""}
                ${
                  !reduceMotion
                    ? `<circle class="conduit-pulse-live-glow ${wlCls}" r="4.5"><animateMotion dur="${dur}s" begin="${negBegin}s" repeatCount="indefinite" path="${d}"/></circle>
                       <circle class="conduit-pulse-live" r="2"><animateMotion dur="${dur}s" begin="${negBegin}s" repeatCount="indefinite" path="${d}"/></circle>`
                    : ""
                }
              </g>
            `);
          });
        } else {
          standbySources.forEach((node) => {
            const r = node.getBoundingClientRect();
            const y1 = r.top + r.height / 2 - inRect.top;
            const c1x = inRect.width * 0.52;
            const c2x = inRect.width * 0.48;
            const d = `M 0 ${y1.toFixed(1)} C ${c1x.toFixed(1)} ${y1.toFixed(1)}, ${c2x.toFixed(1)} ${endY.toFixed(1)}, ${endX.toFixed(1)} ${endY.toFixed(1)}`;
            inLayers.push(`<g class="conduit-group"><path class="conduit-base" d="${d}"/></g>`);
          });
        }
        inSvg.innerHTML = inLayers.join("");
      }
    }

    // 2. OUTBOUND CONDUITS (Router Core -> Compute Fleet Lanes)
    const svgRect = svg.getBoundingClientRect();
    if (!svgRect.width || !svgRect.height) return;

    const anchorRect = portOut ? portOut.getBoundingClientRect() : hub.getBoundingClientRect();
    const startX = 0;
    const startY = Math.max(12, Math.min(svgRect.height - 12, anchorRect.top + anchorRect.height / 2 - svgRect.top));
    const w = svgRect.width;
    const busX = Math.round(w * 0.42);
    const radius = 12;

    const scen = getActiveScenarioResult();
    const skipSet = new Set(simActive ? (scen.skipped || []).map((s) => s.lane_id) : []);
    const laneById = Object.fromEntries(state.fleet.lanes.map((l) => [l.id, l]));
    const cards = Array.from(grid.querySelectorAll(".lane-card"));

    function smoothFiberPath(y1, y2) {
      const dy = y2 - y1;
      if (Math.abs(dy) < 4) {
        return `M ${startX} ${y1.toFixed(1)} L ${w.toFixed(1)} ${y2.toFixed(1)}`;
      }
      const c1x = w * 0.44;
      const c2x = w * 0.46;
      return `M ${startX} ${y1.toFixed(1)} C ${c1x.toFixed(1)} ${y1.toFixed(1)}, ${c2x.toFixed(1)} ${y2.toFixed(1)}, ${w.toFixed(1)} ${y2.toFixed(1)}`;
    }

    const backLayers = [];
    const simLayers = [];
    const liveLayers = [];

    cards.forEach((card) => {
      const r = card.getBoundingClientRect();
      const endY = r.top + r.height / 2 - svgRect.top;
      const d = smoothFiberPath(startY, endY);
      const id = card.dataset.laneId;
      const lane = laneById[id];
      const liveJobsCount = lane ? Math.max((lane.active_jobs || []).length, lane.slots.job_busy, lane.slots.browser_busy) : 0;
      const isLive = liveJobsCount > 0;
      const isHit = simActive && scen.selected_lane === id;
      const isSkipped = simActive && skipSet.has(id);

      if (isLive) {
        const wl = lane ? primaryLaneWorkload(lane) : "test";
        const wlCls = wl === "browser" ? "wl-browser" : wl === "docker" ? "wl-docker" : "";
        const packetCount = Math.min(3, liveJobsCount);
        const dur = packetCount >= 3 ? 0.96 : packetCount === 2 ? 1.18 : 1.38;
        let packets = "";
        if (!reduceMotion) {
          for (let p = 0; p < packetCount; p += 1) {
            // Negative begin keeps every staggered photon flying smoothly from t=0 (never parked at 0,0)
            const negBegin = (-((dur / packetCount) * p)).toFixed(2);
            packets += `
              <circle class="conduit-pulse-live-glow ${wlCls}" r="4.8"><animateMotion dur="${dur}s" begin="${negBegin}s" repeatCount="indefinite" path="${d}"/></circle>
              <circle class="conduit-pulse-live" r="2.1"><animateMotion dur="${dur}s" begin="${negBegin}s" repeatCount="indefinite" path="${d}"/></circle>
            `;
          }
        }
        const badgeX = Math.max(22, w - 25);
        const badgeLabel = `${liveJobsCount} LIVE`;
        liveLayers.push(`
          <g class="conduit-group" data-lane-id="${esc(id)}">
            <path class="conduit-live-halo ${wlCls}" d="${d}"/>
            <path class="conduit-live ${wlCls}" d="${d}"/>
            ${!reduceMotion ? `<path class="conduit-live-stream" d="${d}"/>` : ""}
            ${packets}
            <circle class="conduit-port is-live ${wlCls}" cx="${w.toFixed(1)}" cy="${endY.toFixed(1)}" r="3.6"/>
            ${
              w >= 62
                ? `<rect class="conduit-badge-bg ${wlCls}" x="${(badgeX - 19).toFixed(1)}" y="${(endY - 9).toFixed(1)}" width="38" height="18" rx="5"/>
                   <text class="conduit-badge-txt ${wlCls}" x="${badgeX.toFixed(1)}" y="${endY.toFixed(1)}">${badgeLabel}</text>`
                : ""
            }
          </g>
        `);
      }

      if (isHit) {
        simLayers.push(`
          <g class="conduit-group" data-lane-id="${esc(id)}">
            <path class="conduit-halo" d="${d}"/>
            <path class="conduit-active" d="${d}"/>
            ${
              !reduceMotion
                ? `<circle class="conduit-pulse-glow" r="4.2"><animateMotion dur="2.0s" begin="-0.4s" repeatCount="indefinite" path="${d}"/></circle>
                   <circle class="conduit-pulse" r="1.9"><animateMotion dur="2.0s" begin="-0.4s" repeatCount="indefinite" path="${d}"/></circle>`
                : ""
            }
            <circle class="conduit-port is-active" cx="${w.toFixed(1)}" cy="${endY.toFixed(1)}" r="3.2"/>
          </g>
        `);
      } else if (isSkipped && !isLive) {
        backLayers.push(`
          <g class="conduit-group" data-lane-id="${esc(id)}">
            <path class="conduit-skipped" d="${d}"/>
            <circle class="conduit-port is-skipped" cx="${w.toFixed(1)}" cy="${endY.toFixed(1)}" r="2.6"/>
          </g>
        `);
      } else if (!isLive) {
        backLayers.push(`
          <g class="conduit-group" data-lane-id="${esc(id)}">
            <path class="conduit-base" d="${d}"/>
            <circle class="conduit-port" cx="${w.toFixed(1)}" cy="${endY.toFixed(1)}" r="2.2"/>
          </g>
        `);
      }
    });

    svg.innerHTML = backLayers.join("") + simLayers.join("") + liveLayers.join("");
  }

  // ---------- STICKY DUAL INSPECTOR (LIVE PROCESS X-RAY + LANE INSPECTOR) ----------
  function buildJobXrayHtml(job, lane) {
    const nowSec = Date.now() / 1000;
    const elapsed = job.started_epoch ? Math.max(0, Math.floor(nowSec - Number(job.started_epoch))) : 0;
    const wl = job.workload || (job.kind === "browser" ? "browser" : "job");
    const host = (state.fleet && state.fleet.host) || {};
    const skips = job.skipped || [];
    const targetName = (lane && lane.label) || job.lane_label || job.lane_id;

    return `
      <button class="xray-back" data-xray="back" type="button">← Inspect ${esc(targetName)} lane</button>
      <div class="insp-head">
        <div class="insp-title-row">
          <div class="insp-icon">${harnessIcon(job.origin_id)}</div>
          <div>
            <div class="insp-name">
              <span>${esc(job.project || "Active job")}</span>
              <span class="wl-tag wl-${esc(wl)}">${esc(wl)}</span>
            </div>
            <div class="insp-id">${esc(job.origin_label || "CLI")} · PID ${esc(job.pid || "—")} · <span class="job-elapsed" data-started="${job.started_epoch || ""}">${formatDuration(elapsed)}</span></div>
          </div>
        </div>
        <button class="btn btn-sm btn-danger" data-xray="stop" type="button" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : ""}>${ICONS.stop}<span>Stop</span></button>
      </div>

      <div class="insp-sec">
        <div class="insp-sec-title">End-to-end offload trace</div>
        <div class="xray-journey">
          <div class="xray-node">
            <div class="xray-node-role">1. Request origin</div>
            <div class="xray-node-val">${esc(job.origin_label || "Local CLI")} · ${esc(job.project || "workspace")}</div>
            ${job.worktree ? `<div class="xray-node-sub">branch: ${esc(job.worktree)}</div>` : ""}
          </div>
          <div class="xray-node">
            <div class="xray-node-role">2. Local router host</div>
            <div class="xray-node-val">${esc(host.hostname || "localhost")} (${esc(host.cores || "?")}c ${esc(host.arch || "")})</div>
            <div class="xray-node-sub">Intercepted & offloaded off local CPU</div>
          </div>
          ${skips
            .map(
              (s) => `
            <div class="xray-node is-skip">
              <div class="xray-node-role">Skipped lane</div>
              <div class="xray-node-val">${esc(s.lane_id)}</div>
              <div class="xray-node-sub">${esc(s.reason)}</div>
            </div>`
            )
            .join("")}
          <div class="xray-node is-live">
            <div class="xray-node-role">${skips.length ? "Executing after failover" : "3. Active remote executor"}</div>
            <div class="xray-node-val">#${job.stage || "?"} ${esc(targetName)} (${esc(job.provider)})</div>
            <div class="xray-node-sub">${esc(job.instance)} · ${esc(job.kind)} slot #${esc(job.slot)}</div>
          </div>
        </div>
      </div>

      <div class="insp-sec">
        <div class="insp-sec-head">
          <span class="insp-sec-title">Command</span>
          <button class="btn-link" data-xray="copy" type="button" style="font-size:11.5px;">Copy</button>
        </div>
        <div class="xray-cmd-box">${esc(job.cmd || "")}</div>
      </div>

      <div class="insp-sec">
        <div class="insp-sec-title">Execution metadata</div>
        <div class="kv"><span class="kv-k">Working dir</span><span class="kv-v">${esc(job.cwd || "—")}</span></div>
        <div class="kv"><span class="kv-k">Slot lock</span><span class="kv-v">${esc(job.slot_id)}</span></div>
        <div class="kv"><span class="kv-k">Runner PID</span><span class="kv-v">${esc(job.pid || "—")}</span></div>
        ${lane ? `<div class="kv"><span class="kv-k">Hardware</span><span class="kv-v">${esc(lane.specs || "Custom")}</span></div>` : ""}
      </div>

      <div class="insp-sec">
        <div class="ops-grid">
          <button class="btn btn-sm" data-xray="playground" type="button">${ICONS.play}<span>Run in Playground</span></button>
          <button class="btn btn-sm btn-danger" data-xray="stop" type="button" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : ""}>${ICONS.stop}<span>Stop process</span></button>
        </div>
      </div>
    `;
  }

  function wireJobXrayActions(container, job) {
    const backBtn = container.querySelector('[data-xray="back"]');
    if (backBtn) {
      backBtn.onclick = () => {
        state.selectedJobSlotId = null;
        renderTopology({ forceLanes: true });
      };
    }
    container.querySelectorAll('[data-xray="stop"]').forEach((btn) => {
      btn.onclick = () => {
        if (state.readOnly) return;
        stopSlotJob(job.slot_id);
      };
    });
    const copyBtn = container.querySelector('[data-xray="copy"]');
    if (copyBtn) copyBtn.onclick = () => copyText(job.cmd || "", "Copied running command");
    const pgBtn = container.querySelector('[data-xray="playground"]');
    if (pgBtn) {
      pgBtn.onclick = () => {
        if (!$("detailModal").hidden) unlockBodyForModal($("detailModal"));
        $("pgCmd").value = job.cmd || "";
        if (job.cwd && $("pgCwd")) $("pgCwd").value = job.cwd;
        setTab("playground");
      };
    }
  }

  function buildInspectorHtml(lane) {
    const credsEntries = Object.entries(lane.credentials || {});
    const credsHtml = credsEntries.length
      ? credsEntries
          .map(
            ([k, v]) => `
            <div class="kv">
              <span class="kv-k">${esc(k)}</span>
              <span class="kv-v">${esc(v.preview || v.value || (v.set ? "configured" : "unset"))}</span>
            </div>`
          )
          .join("")
      : `<div class="meta-text">${esc(lane.config_reason || "No external credentials required")}</div>`;

    const instancesHtml = (lane.instances || [])
      .map((inst) => {
        const tripped = Boolean(inst.health && inst.health.tripped);
        const stDot = tripped ? "dot-danger" : inst.any_busy ? "dot-info dot-pulse" : "dot-ok";
        const remSec = tripped ? Math.max(0, Math.ceil(Number(inst.health.remaining_sec || 0))) : 0;
        const reason = tripped ? String(inst.health.reason || "circuit breaker tripped").trim() : "";
        return `
          <div class="instance-row${tripped ? " is-tripped" : ""}">
            <div class="instance-row-top">
              <div class="instance-left">
                <span class="status-dot ${stDot}"></span>
                <span class="instance-name" title="${esc(inst.instance)}">${esc(inst.instance)}</span>
              </div>
              <span class="meta-mono">${inst.job_busy}/${inst.job_total}j · ${inst.browser_busy}/${inst.browser_total}b</span>
            </div>
            ${
              tripped
                ? `<div class="instance-health-detail">
                    <span class="instance-health-reason" title="${esc(reason)}">${esc(reason)}</span>
                    <span class="instance-cooldown-chip">cooldown ${remSec}s</span>
                  </div>`
                : ""
            }
          </div>`;
      })
      .join("");

    const nowSec = Date.now() / 1000;
    const laneJobs = lane.active_jobs || [];
    const activeSecHtml = laneJobs.length
      ? `<div class="insp-sec">
          <div class="insp-sec-title">Running processes (${laneJobs.length})</div>
          <div class="instance-list">
            ${laneJobs
              .map((j) => {
                const elapsed = j.started_epoch ? Math.max(0, Math.floor(nowSec - Number(j.started_epoch))) : 0;
                return `
                  <div class="instance-row" style="cursor:pointer;" data-insp-job="${esc(j.slot_id)}" tabindex="0" role="button" aria-label="Inspect running process ${esc(j.project || j.summary || "task")}">
                    <div class="instance-left">
                      <span class="status-dot dot-info dot-pulse"></span>
                      <span class="instance-name" title="${esc(j.cmd || "")}">${esc(j.project || j.summary || "task")}</span>
                    </div>
                    <span class="meta-mono job-elapsed" data-started="${j.started_epoch || ""}" style="color:var(--info);">${formatDuration(elapsed)}</span>
                  </div>`;
              })
              .join("")}
          </div>
        </div>`
      : "";

    const stateClass =
      lane.state === "ready"
        ? "is-ready"
        : lane.state === "busy"
          ? "is-info"
          : lane.state === "degraded"
            ? "is-danger"
            : lane.state === "capped" || lane.state === "throttled"
              ? "is-warn"
              : "";
    const confirmingDel = state.confirmDeleteLaneId === lane.id;

    return `
      <div class="insp-head">
        <div class="insp-title-row">
          <div class="insp-icon">${providerIcon(lane.provider)}</div>
          <div>
            <div class="insp-name">
              <span>${esc(lane.label)}</span>
              <span class="meta-mono">#${lane.stage}</span>
            </div>
            <div class="insp-id">${esc(lane.id)} · ${esc(lane.provider)}</div>
          </div>
        </div>
        <div class="insp-head-btns">
          <button class="btn btn-sm" data-insp="edit" type="button" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : 'title="Edit config and credentials"'}>${ICONS.edit}<span>Edit</span></button>
          <button class="btn btn-sm" data-insp="toggle" type="button" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : ""}>${lane.enabled ? "Disable" : "Enable"}</button>
        </div>
      </div>

      ${
        lane.ready_reason
          ? `<div class="insp-alert ${lane.state === "degraded" ? "is-danger" : ""}">
              <strong>${esc(lane.state)}:</strong> ${esc(lane.ready_reason)}
            </div>`
          : ""
      }

      ${activeSecHtml}

      <div class="insp-sec">
        <div class="insp-sec-title">Telemetry and capacity</div>
        <div class="kv"><span class="kv-k">State</span><span class="kv-v ${stateClass}">${esc(lane.state)}</span></div>
        <div class="kv"><span class="kv-k">Hardware</span><span class="kv-v">${esc(lane.specs || "Custom")}</span></div>
        <div class="kv"><span class="kv-k">Max timeout</span><span class="kv-v">${lane.max_timeout_sec}s (${Math.round(lane.max_timeout_sec / 60)}m)</span></div>
        <div class="kv"><span class="kv-k">Slots</span><span class="kv-v">${lane.slots.job_busy}/${lane.slots.job_total} job · ${lane.slots.browser_busy}/${lane.slots.browser_total} browser</span></div>
        <div class="kv"><span class="kv-k">Budget</span><span class="kv-v">${esc((lane.budget && lane.budget.label) || "Unmetered")}</span></div>
      </div>

      ${
        lane.instances && lane.instances.length
          ? `<div class="insp-sec">
              <div class="insp-sec-title">Instances (${lane.instances.length})</div>
              <div class="instance-list">${instancesHtml}</div>
            </div>`
          : ""
      }

      <div class="insp-sec">
        <div class="insp-sec-head">
          <span class="insp-sec-title">Credentials and config</span>
        </div>
        ${credsHtml}
      </div>

      <div class="insp-sec">
        <div class="insp-sec-title">Quick tuning</div>
        <div class="tune-grid">
          <label class="field">
            <span class="field-label">Max timeout (s)</span>
            <input class="input mono" type="number" data-insp-field="timeout" value="${lane.max_timeout_sec}" min="30" max="7200" ${state.readOnly ? "disabled" : ""}>
          </label>
          <label class="field">
            <span class="field-label">Job slots</span>
            <input class="input mono" type="number" data-insp-field="slots" value="${lane.config.job_slots || 2}" min="1" max="32" ${state.readOnly ? "disabled" : ""}>
          </label>
        </div>
        <button class="btn btn-sm btn-primary" data-insp="save-tune" type="button" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : ""}>Save tuning</button>
      </div>

      <div class="insp-sec">
        <div class="insp-sec-title">Operations</div>
        <div class="ops-grid">
          <button class="btn btn-sm" data-act="test" type="button" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : ""}>${ICONS.test}<span>Test link</span></button>
          <button class="btn btn-sm" data-act="reset_health" type="button" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : ""}>${ICONS.reset}<span>Reset health</span></button>
          ${lane.supports_provision ? `<button class="btn btn-sm" data-act="provision" type="button" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : ""}>${ICONS.bolt}<span>Provision</span></button>` : ""}
          ${lane.supports_pause ? `<button class="btn btn-sm" data-act="pause" type="button" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : ""}>${ICONS.pause}<span>Pause VM</span></button>` : ""}
          ${lane.supports_prune ? `<button class="btn btn-sm" data-act="prune" type="button" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : ""}>${ICONS.prune}<span>Prune cache</span></button>` : ""}
        </div>
        ${
          lane.provider !== "local"
            ? `<div class="ops-danger-row">
                <button class="btn btn-sm btn-danger" data-insp="delete" type="button" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : ""}>${confirmingDel ? "Click again to confirm removal" : "Remove lane"}</button>
              </div>`
            : ""
        }
      </div>
    `;
  }

  function wireInspectorActions(container, lane, { closeSheetOnDelete = false } = {}) {
    container.querySelectorAll("[data-insp-job]").forEach((row) => {
      const openJob = () => selectActiveJob(row.dataset.inspJob, lane.id);
      row.onclick = openJob;
      row.onkeydown = (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          openJob();
        }
      };
    });

    const editBtn = container.querySelector('[data-insp="edit"]');
    if (editBtn) {
      editBtn.onclick = () => {
        if (state.readOnly) return;
        if (!$("detailModal").hidden) unlockBodyForModal($("detailModal"));
        openConnectModal(lane.provider, lane);
      };
    }

    const togBtn = container.querySelector('[data-insp="toggle"]');
    if (togBtn) {
      togBtn.onclick = async () => {
        if (state.readOnly) return;
        try {
          await api(`/api/lanes/${encodeURIComponent(lane.id)}`, {
            method: "PATCH",
            body: JSON.stringify({ enabled: !lane.enabled }),
          });
          toast(`${lane.enabled ? "Disabled" : "Enabled"} ${lane.label}`);
          await loadFleet();
          if (!$("detailModal").hidden) openMobileInspectorSheet(lane.id);
        } catch (e) {
          toast(e.message, "err");
        }
      };
    }

    const saveBtn = container.querySelector('[data-insp="save-tune"]');
    if (saveBtn) {
      saveBtn.onclick = async () => {
        if (state.readOnly) return;
        const timeoutVal = Number(container.querySelector('[data-insp-field="timeout"]').value);
        const slotsVal = Number(container.querySelector('[data-insp-field="slots"]').value);
        try {
          await api(`/api/lanes/${encodeURIComponent(lane.id)}`, {
            method: "PATCH",
            body: JSON.stringify({ max_timeout_sec: timeoutVal, job_slots: slotsVal }),
          });
          toast(`Saved tuning for ${lane.label}`);
          await loadFleet();
        } catch (e) {
          toast(e.message, "err");
        }
      };
    }

    container.querySelectorAll("[data-act]").forEach((btn) => {
      btn.onclick = async () => {
        if (state.readOnly) return;
        const act = btn.dataset.act;
        btn.disabled = true;
        try {
          const res = await api("/api/action", {
            method: "POST",
            body: JSON.stringify({ action: act, lane_id: lane.id }),
          });
          if (act === "test" && res.latency_ms != null) {
            state.latencies[lane.id] = res.latency_ms;
          }
          toast(res.message || `${act} completed`);
          await loadFleet();
        } catch (e) {
          toast(`${act} failed: ${e.message}`, "err");
        } finally {
          btn.disabled = state.readOnly;
        }
      };
    });

    const delBtn = container.querySelector('[data-insp="delete"]');
    if (delBtn) {
      delBtn.onclick = async () => {
        if (state.readOnly) return;
        if (state.confirmDeleteLaneId !== lane.id) {
          state.confirmDeleteLaneId = lane.id;
          renderInspector();
          if (!$("detailModal").hidden) openMobileInspectorSheet(lane.id);
          setTimeout(() => {
            if (state.confirmDeleteLaneId === lane.id) {
              state.confirmDeleteLaneId = null;
              renderInspector();
            }
          }, 4500);
          return;
        }
        try {
          await api(`/api/lanes/${encodeURIComponent(lane.id)}`, { method: "DELETE" });
          state.selectedLaneId = null;
          state.userPickedLane = false;
          state.confirmDeleteLaneId = null;
          if (closeSheetOnDelete && !$("detailModal").hidden) unlockBodyForModal($("detailModal"));
          toast(`Removed lane ${lane.label}`);
          await loadFleet();
        } catch (e) {
          toast(e.message, "err");
        }
      };
    }
  }

  function renderInspector() {
    const box = $("laneInspector");
    const f = state.fleet;
    if (!box || !f) return;

    if (state.selectedJobSlotId) {
      const liveJob = (f.active_jobs || []).find((j) => j.slot_id === state.selectedJobSlotId);
      if (liveJob) {
        const jobLane = f.lanes.find((l) => l.id === liveJob.lane_id) || null;
        box.innerHTML = buildJobXrayHtml(liveJob, jobLane);
        wireJobXrayActions(box, liveJob);
        return;
      }
      state.selectedJobSlotId = null;
    }

    const lane = f.lanes.find((l) => l.id === state.selectedLaneId) || f.lanes[0];
    if (!lane) {
      box.innerHTML = `<div class="inspector-empty"><div class="inspector-empty-title">No lanes configured</div><p>Connect a provider from the catalog to build your routing cascade.</p></div>`;
      return;
    }
    state.selectedLaneId = lane.id;
    box.innerHTML = buildInspectorHtml(lane);
    wireInspectorActions(box, lane);
  }

  function openMobileInspectorSheet(laneId) {
    const f = state.fleet;
    if (!f) return;
    const lane = f.lanes.find((l) => l.id === laneId);
    if (!lane) return;
    $("detailTitle").textContent = lane.label;
    $("detailSub").textContent = `Stage #${lane.stage} · ${lane.provider} · ${lane.state}`;
    $("detailBody").innerHTML = buildInspectorHtml(lane);
    wireInspectorActions($("detailBody"), lane, { closeSheetOnDelete: true });
    lockBodyForModal($("detailModal"));
  }

  function openMobileJobSheet(slotId) {
    const f = state.fleet;
    if (!f) return;
    const job = (f.active_jobs || []).find((j) => j.slot_id === slotId);
    if (!job) return;
    const lane = f.lanes.find((l) => l.id === job.lane_id) || null;
    $("detailTitle").textContent = job.project || "Live process";
    $("detailSub").textContent = `${job.origin_label || "CLI"} → ${job.lane_label || job.lane_id}`;
    $("detailBody").innerHTML = buildJobXrayHtml(job, lane);
    wireJobXrayActions($("detailBody"), job);
    lockBodyForModal($("detailModal"));
  }

  // ---------- STANDBY DISPATCH CHANNEL & UNIFIED BUDGETS ----------
  function renderActiveJobs() {
    const jobs = (state.fleet && state.fleet.active_jobs) || [];
    const idleBlock = $("activeJobsIdleBlock");
    if (!idleBlock) return;

    if (jobs.length > 0) {
      idleBlock.hidden = true;
      return;
    }

    idleBlock.hidden = false;
    if ($("activeJobsCount")) $("activeJobsCount").textContent = "Standby · 0 running";
    if ($("activeJobsList")) {
      $("activeJobsList").innerHTML = `
        <div class="empty-strip">
          <span>All lanes quiet. Run any heavy build, test suite, or Playwright job to watch live optical offloading stream here.</span>
          <span class="empty-strip-cmd">
            <span>boxlane run -- pytest -q</span>
            <button class="mini-btn" id="btnCopyCli" type="button" title="Copy CLI command" aria-label="Copy CLI command">${ICONS.copy}</button>
          </span>
        </div>
      `;
      const copyBtn = $("btnCopyCli");
      if (copyBtn) copyBtn.onclick = () => copyText("boxlane run -- pytest -q", "Copied CLI snippet");
    }
  }

  function renderBudgets() {
    const b = state.fleet && state.fleet.budgets;
    const block = $("budgetsBlock");
    if (!block || !b || !b.items || !b.items.length) {
      if (block) block.hidden = true;
      return;
    }
    block.hidden = false;
    $("budgetsSummary").textContent = b.usd_cap > 0 ? `$${b.usd_used.toFixed(2)} / $${b.usd_cap.toFixed(0)} USD tracked across metered lanes` : `${b.items.length} metered lanes tracked`;
    $("budgetsGrid").innerHTML = b.items
      .map((item) => {
        const pct = item.pct != null ? Math.min(100, Math.max(0, item.pct)) : 0;
        const barCls = !item.ok || pct > 90 ? "is-danger" : pct > 75 ? "is-warn" : "";
        return `
        <div class="budget-tile">
          <div class="budget-tile-top">
            <span>${esc(item.label)}</span>
            <span class="meta-mono">${pct.toFixed(0)}%</span>
          </div>
          <div class="budget-tile-val">${esc(item.text)}</div>
          <div class="metric-bar-track"><div class="metric-bar-fill ${barCls}" style="width:${pct}%"></div></div>
        </div>`;
      })
      .join("");
  }

  // ---------- VIEW 2: PROVIDERS STUDIO & COMPARE MATRIX ----------
  function renderCatalog() {
    const f = state.fleet;
    if (!f) return;

    const connectedByKind = {};
    f.lanes.forEach((l) => {
      connectedByKind[l.provider] = (connectedByKind[l.provider] || 0) + 1;
    });

    const catalog = f.catalog || [];
    const pfProvs = (state.preflight && state.preflight.providers) || {};
    const catalogSig = JSON.stringify({
      view: state.catalogView,
      cat: state.providerCat,
      cap: state.providerCap,
      stack: state.providerStack,
      q: state.providerQuery.trim().toLowerCase(),
      ro: state.readOnly,
      items: catalog.map((p) => {
        const pf = pfProvs[p.kind];
        return [
          p.kind, p.name, p.category, p.specs, p.pricing,
          p.supports_docker, p.supports_browser, p.supports_pause, p.supports_provision,
          connectedByKind[p.kind] || 0,
          pf ? [pf.ready, pf.status, pf.detected_hint, pf.install_cmd] : null,
        ];
      }),
    });
    if (catalogSig === state.lastCatalogSig) return;
    state.lastCatalogSig = catalogSig;

    // Update category pill counts dynamically
    const catCounts = { all: catalog.length, "cloud-vm": 0, sandbox: 0, serverless: 0, ssh: 0, local: 0 };
    catalog.forEach((p) => {
      if (catCounts[p.category] != null) catCounts[p.category] += 1;
    });
    if ($("catCountAll")) $("catCountAll").textContent = String(catCounts.all);
    if ($("catCountCloudVm")) $("catCountCloudVm").textContent = String(catCounts["cloud-vm"]);
    if ($("catCountSandbox")) $("catCountSandbox").textContent = String(catCounts.sandbox);
    if ($("catCountServerless")) $("catCountServerless").textContent = String(catCounts.serverless);
    if ($("catCountSsh")) $("catCountSsh").textContent = String(catCounts.ssh);
    if ($("catCountLocal")) $("catCountLocal").textContent = String(catCounts.local);

    document.querySelectorAll("[data-stack]").forEach((btn) => {
      btn.classList.toggle("active", state.providerStack === btn.dataset.stack);
    });

    const q = state.providerQuery.trim().toLowerCase();
    const stackSet = state.providerStack ? new Set(STARTER_STACKS[state.providerStack] || []) : null;

    const list = catalog.filter((p) => {
      if (stackSet && !stackSet.has(p.kind)) return false;
      if (state.providerCat !== "all" && p.category !== state.providerCat) return false;
      if (state.providerCap === "docker" && !p.supports_docker) return false;
      if (state.providerCap === "browser" && !p.supports_browser) return false;
      if (state.providerCap === "connected" && !(connectedByKind[p.kind] > 0)) return false;
      if (!q) return true;
      const hay = [
        p.kind, p.name, p.category, p.tagline, p.specs, p.pricing,
        p.supports_docker ? "docker" : "",
        p.supports_browser ? "browser playwright" : "unit",
        p.supports_pause ? "pause hibernate" : "",
        p.supports_provision ? "provision" : "",
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });

    const gridEl = $("catalogGrid");
    const matEl = $("catalogMatrix");
    const roBtnAttr = state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : "";

    if (state.catalogView === "matrix") {
      gridEl.hidden = true;
      matEl.hidden = false;
      matEl.innerHTML = `
        <table class="data-table">
          <thead>
            <tr>
              <th>Provider</th>
              <th>Specs</th>
              <th>Browser</th>
              <th>Docker</th>
              <th>Auto-pause</th>
              <th>Pricing</th>
              <th>Readiness</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            ${list
              .map((p) => {
                const cnt = connectedByKind[p.kind] || 0;
                const pf = pfProvs[p.kind];
                const isLocalConfigured = p.kind === "local" && cnt > 0;
                return `
                <tr>
                  <td><strong>${esc(p.name)}</strong> <span class="meta-mono">${cnt ? `(${cnt})` : ""}</span></td>
                  <td class="mono" style="font-size:12px;">${esc(p.specs)}</td>
                  <td class="mono">${p.supports_browser ? "Yes" : "No"}</td>
                  <td class="mono">${p.supports_docker ? "Yes" : "No"}</td>
                  <td class="mono">${p.supports_pause ? "Yes" : "No"}</td>
                  <td style="font-size:12px;color:var(--ink-2);">${esc(p.pricing)}</td>
                  <td class="mono" style="font-size:12px;color:${pf && !pf.ready ? "var(--warn)" : "var(--accent)"};">${esc(pf ? pf.status : "Ready")}</td>
                  <td><button class="btn btn-sm" data-connect="${esc(p.kind)}" type="button" ${roBtnAttr}>${isLocalConfigured ? "Configure" : cnt ? "Add lane" : "Connect"}</button></td>
                </tr>`;
              })
              .join("")}
          </tbody>
        </table>
      `;
      matEl.querySelectorAll("[data-connect]").forEach((btn) => {
        btn.onclick = () => handleProviderCardAction(btn.dataset.connect);
      });
      return;
    }

    gridEl.hidden = false;
    matEl.hidden = true;

    if (!list.length) {
      gridEl.innerHTML = `
        <div class="catalog-empty">
          <div style="color:var(--ink);font-weight:600;margin-bottom:4px;">No providers match your filters</div>
          <div>Try clearing your search, starter stack, or capability filter.</div>
        </div>`;
      return;
    }

    gridEl.innerHTML = list
      .map((p) => {
        const cnt = connectedByKind[p.kind] || 0;
        const catLabel = CATEGORY_LABELS[p.category] || p.category;
        const pf = pfProvs[p.kind];
        const isLocalConfigured = p.kind === "local" && cnt > 0;
        const ctaLabel = isLocalConfigured ? "Configure" : cnt ? "Add lane" : "Connect";
        return `
        <article class="cat-card ${cnt ? "is-connected" : ""}">
          <div class="cat-top">
            <div class="cat-brand">
              <div class="provider-emblem" data-cat="${esc(p.category)}">${providerIcon(p.kind)}</div>
              <div class="cat-identity">
                <div class="cat-name-row">
                  <span class="cat-name">${esc(p.name)}</span>
                  <span class="cat-kind-label">${esc(catLabel)}</span>
                  ${cnt ? `<span class="cat-connected-meta"><span class="status-dot dot-ok"></span>${cnt} lane${cnt > 1 ? "s" : ""}</span>` : ""}
                </div>
                <div class="cat-specs" title="${esc(p.specs)}">${esc(p.specs)}</div>
              </div>
            </div>
            <button class="cat-connect-btn" data-connect="${esc(p.kind)}" type="button" ${roBtnAttr}>
              <span>${ctaLabel}</span>
              ${ICONS.arrowUpRight}
            </button>
          </div>

          <p class="cat-desc">${esc(p.tagline)}</p>

          <div class="cat-footer">
            <div class="cat-caps">
              ${p.supports_browser ? `<span class="cap-item">${ICONS.browser}<span>Browser</span></span>` : `<span class="cap-item cap-off"><span>Unit-only</span></span>`}
              ${p.supports_docker ? `<span class="cap-item">${ICONS.docker}<span>Docker</span></span>` : ""}
              ${p.supports_pause ? `<span class="cap-item">${ICONS.pause}<span>Auto-pause</span></span>` : ""}
              ${p.supports_provision ? `<span class="cap-item">${ICONS.bolt}<span>Provision</span></span>` : ""}
            </div>
            <div class="cat-meta-right">
              ${pf ? `<span class="cat-readiness ${pf.ready ? "" : "is-missing"}" title="${esc(pf.detected_hint || pf.install_cmd || pf.status)}">${esc(pf.detected_hint || pf.status)}</span>` : ""}
              <span class="cat-pricing">${esc(p.pricing)}</span>
            </div>
          </div>
        </article>`;
      })
      .join("");

    gridEl.querySelectorAll("[data-connect]").forEach((btn) => {
      btn.onclick = () => handleProviderCardAction(btn.dataset.connect);
    });
  }

  function handleProviderCardAction(kind) {
    if (state.readOnly) return;
    if (kind === "local" && state.fleet) {
      const existingLocal = state.fleet.lanes.find((l) => l.provider === "local");
      if (existingLocal) {
        openConnectModal("local", existingLocal);
        return;
      }
    }
    openConnectModal(kind, null);
  }

  function suggestUniqueLaneId(baseId) {
    const existing = new Set(((state.fleet && state.fleet.lanes) || []).map((l) => l.id));
    if (!existing.has(baseId)) return baseId;
    let n = 2;
    while (existing.has(`${baseId}-${n}`)) n += 1;
    return `${baseId}-${n}`;
  }

  function closeConnectModal() {
    unlockBodyForModal($("connectModal"));
  }

  function openConnectModal(kind, editLane = null) {
    const catalog = (state.fleet && state.fleet.catalog) || [];
    const meta = catalog.find((p) => p.kind === kind) || catalog[0];
    if (!meta) return;

    const isEdit = Boolean(editLane);
    const pf = state.preflight && state.preflight.providers && state.preflight.providers[meta.kind];
    const sshInfo = (state.preflight && state.preflight.ssh) || { hosts: [], keys: [] };

    $("modalIcon").innerHTML = providerIcon(meta.kind);
    $("modalTitle").textContent = isEdit ? `Edit ${editLane.label}` : `Connect ${meta.name}`;
    $("modalSub").textContent = meta.specs;
    const form = $("connectForm");

    const defaultId = isEdit ? editLane.id : suggestUniqueLaneId(meta.default_lane.id || meta.kind);
    const defaultLabel = isEdit ? editLane.label : meta.name;

    const prereqHtml =
      pf && !pf.ready && pf.install_cmd
        ? `<div class="drawer-callout is-warn">
            <div>
              <strong>Prerequisite needed:</strong> ${esc(pf.status)}. Install locally with:
              <div style="margin-top:6px;display:flex;align-items:center;gap:8px;">
                <code>${esc(pf.install_cmd)}</code>
                <button type="button" class="btn btn-sm" id="btnCopyPrereq">Copy</button>
              </div>
            </div>
          </div>`
        : "";

    const sshImportHtml =
      !isEdit && (meta.kind === "ssh" || meta.kind === "altare") && sshInfo.hosts.length
        ? `<label class="field">
            <span class="field-label">Quick-fill from ~/.ssh/config</span>
            <select class="input select-input mono" id="sshConfigImport">
              <option value="">Choose a detected SSH host...</option>
              ${sshInfo.hosts.map((h, i) => `<option value="${i}">${esc(h.alias)} (${esc(h.user || "root")}@${esc(h.host)}:${h.port})</option>`).join("")}
            </select>
          </label>`
        : "";

    const authHtml = (meta.auth_fields || [])
      .map((af) => {
        const isSecret = af.kind === "secret";
        const existingCred = isEdit && editLane.credentials && editLane.credentials[af.key];
        const existingVal = isEdit && !isSecret ? (editLane.config && editLane.config[af.key]) || (existingCred && existingCred.value) || "" : "";
        const reqAttr = af.required && !(isEdit && existingCred && existingCred.set) ? "required" : "";
        const ph = isEdit && isSecret && existingCred && existingCred.set ? `Saved (${existingCred.preview}) · leave blank to keep` : af.placeholder || "";
        const inputEl = `<input class="input mono" type="${isSecret ? "password" : "text"}"
               name="cred_${esc(af.key)}" value="${esc(existingVal)}" placeholder="${esc(ph)}" ${reqAttr} autocomplete="off">`;
        return `
        <label class="field">
          <span class="field-label">${esc(af.label)}${reqAttr ? " *" : ""}</span>
          ${
            isSecret
              ? `<div class="secret-wrap">${inputEl}<button type="button" class="secret-eye" data-reveal aria-label="Toggle secret visibility">${ICONS.eye}</button></div>`
              : inputEl
          }
          ${af.help_text ? `<span class="field-help">${formatInlineCode(af.help_text)}</span>` : ""}
        </label>`;
      })
      .join("");

    const cfgHtml = (meta.config_fields || [])
      .map((cf) => {
        const curVal = isEdit && editLane.config && editLane.config[cf.key] !== undefined ? editLane.config[cf.key] : cf.default;
        const defVal = Array.isArray(curVal) ? curVal.join(", ") : curVal ?? "";
        if (cf.kind === "boolean") {
          return `
            <label class="switch-label">
              <input type="checkbox" class="switch-input" name="cfg_${esc(cf.key)}" ${curVal ? "checked" : ""}>
              <span class="switch-track" aria-hidden="true"></span>
              <span>${esc(cf.label)}</span>
            </label>`;
        }
        return `
        <label class="field">
          <span class="field-label">${esc(cf.label)}</span>
          <input class="input mono" type="${cf.kind === "number" ? "number" : "text"}"
                 name="cfg_${esc(cf.key)}" value="${esc(defVal)}" step="any">
          ${cf.help_text ? `<span class="field-help">${formatInlineCode(cf.help_text)}</span>` : ""}
        </label>`;
      })
      .join("");

    const posHtml = !isEdit && meta.kind !== "local"
      ? `<label class="field">
          <span class="field-label">Cascade priority position</span>
          <select class="input select-input" name="lane_position">
            <option value="before_local">Before Local Host (default)</option>
            <option value="top">Top of cascade (Stage #1)</option>
            <option value="bottom">Bottom of cascade</option>
          </select>
        </label>`
      : "";

    form.innerHTML = `
      <div class="drawer-body">
        <div class="drawer-callout">
          ${ICONS.lock}
          <div>Credentials are stored strictly on this machine with <code>chmod 600</code> permissions and are redacted in every API response.</div>
        </div>
        ${prereqHtml}

        <div class="drawer-section">
          <div class="drawer-sec-title">Lane identity</div>
          <div class="drawer-row-2">
            <label class="field">
              <span class="field-label">Lane ID</span>
              <input class="input mono" type="text" name="lane_id" value="${esc(defaultId)}" ${isEdit ? "readonly" : "required"}>
              <span class="field-err" id="laneIdErr" hidden></span>
            </label>
            <label class="field">
              <span class="field-label">Display label</span>
              <input class="input" type="text" name="lane_label" value="${esc(defaultLabel)}" required>
            </label>
          </div>
          ${posHtml}
        </div>

        ${
          authHtml || sshImportHtml
            ? `<div class="drawer-section">
                <div class="drawer-sec-title">Authentication</div>
                ${sshImportHtml}
                ${authHtml}
              </div>`
            : ""
        }

        ${
          cfgHtml
            ? `<div class="drawer-section">
                <div class="drawer-sec-title">Limits and routing settings</div>
                ${cfgHtml}
              </div>`
            : ""
        }

        <div id="draftTestBanner" class="test-result-banner" hidden></div>
      </div>

      <div class="drawer-foot">
        <div style="display:flex;align-items:center;gap:8px;">
          <button type="button" class="btn btn-sm" id="btnTestDraft">${ICONS.test}<span>Test connection</span></button>
          ${meta.docs_url ? `<a class="btn-link" href="${esc(meta.docs_url)}" target="_blank" rel="noopener noreferrer"><span>Docs</span>${ICONS.arrowUpRight}</a>` : ""}
        </div>
        <div class="drawer-foot-actions">
          <button type="button" class="btn btn-ghost" id="btnCancelModal">Cancel</button>
          <button type="submit" class="btn btn-primary">${isEdit ? "Save changes" : "Save & add lane"}</button>
        </div>
      </div>
    `;

    const copyPrereq = $("btnCopyPrereq");
    if (copyPrereq && pf && pf.install_cmd) {
      copyPrereq.onclick = () => copyText(pf.install_cmd, "Copied install command");
    }

    const sshSel = $("sshConfigImport");
    if (sshSel) {
      sshSel.onchange = () => {
        const hostObj = sshInfo.hosts[Number(sshSel.value)];
        if (!hostObj) return;
        const setF = (name, val) => {
          const inp = form.querySelector(`input[name="${name}"]`);
          if (inp && val) inp.value = String(val);
        };
        setF("lane_id", suggestUniqueLaneId(hostObj.alias));
        setF("lane_label", hostObj.alias);
        setF("cred_host", hostObj.host);
        setF("cred_user", hostObj.user || "ubuntu");
        setF("cred_port", hostObj.port || 22);
        setF("cred_identity_file", hostObj.identity_file || "");
      };
    }

    // Live duplicate ID validation in Create mode
    const laneIdInput = form.querySelector('input[name="lane_id"]');
    if (laneIdInput && !isEdit) {
      const existingIds = new Set(((state.fleet && state.fleet.lanes) || []).map((l) => l.id));
      laneIdInput.oninput = () => {
        const val = laneIdInput.value.trim();
        const errEl = $("laneIdErr");
        if (existingIds.has(val)) {
          errEl.textContent = `Lane ID "${val}" already exists. Pick a unique ID.`;
          errEl.hidden = false;
        } else {
          errEl.hidden = true;
        }
      };
    }

    form.querySelectorAll("[data-reveal]").forEach((btn) => {
      btn.onclick = () => {
        const inp = btn.parentElement.querySelector("input");
        if (inp) inp.type = inp.type === "password" ? "text" : "password";
      };
    });

    function collectFormPayload() {
      const fd = new FormData(form);
      const credentials = {};
      const cfg = {
        id: String(fd.get("lane_id") || meta.kind).trim(),
        label: String(fd.get("lane_label") || meta.name).trim(),
      };
      (meta.auth_fields || []).forEach((af) => {
        const v = String(fd.get(`cred_${af.key}`) || "").trim();
        if (v) credentials[af.key] = v;
      });
      (meta.config_fields || []).forEach((cf) => {
        if (cf.kind === "boolean") {
          cfg[cf.key] = fd.get(`cfg_${cf.key}`) === "on";
        } else if (cf.kind === "number") {
          const raw = fd.get(`cfg_${cf.key}`);
          if (raw !== null && raw !== "") cfg[cf.key] = Number(raw);
        } else {
          const v = String(fd.get(`cfg_${cf.key}`) || "").trim();
          if (v) cfg[cf.key] = v;
        }
      });
      const posChoice = fd.get("lane_position");
      let position = undefined;
      if (posChoice === "top") position = 0;
      else if (posChoice === "bottom" && state.fleet) position = state.fleet.lanes.length;
      return { cfg, credentials, position };
    }

    $("btnTestDraft").onclick = async () => {
      const btn = $("btnTestDraft");
      const banner = $("draftTestBanner");
      const { cfg, credentials } = collectFormPayload();
      btn.disabled = true;
      banner.hidden = false;
      banner.className = "test-result-banner";
      banner.textContent = "Testing connection...";
      try {
        const res = await api("/api/lanes/test-draft", {
          method: "POST",
          body: JSON.stringify({
            provider: meta.kind,
            lane_id: isEdit ? editLane.id : undefined,
            config: cfg,
            credentials,
          }),
        });
        banner.className = "test-result-banner ok";
        banner.textContent = `OK (${res.latency_ms}ms) · ${res.message}`;
      } catch (e) {
        banner.className = "test-result-banner err";
        banner.textContent = `Failed · ${e.message}`;
      } finally {
        btn.disabled = false;
      }
    };

    $("btnCancelModal").onclick = closeConnectModal;
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      const { cfg, credentials, position } = collectFormPayload();
      try {
        if (isEdit) {
          await api(`/api/lanes/${encodeURIComponent(editLane.id)}`, {
            method: "PATCH",
            body: JSON.stringify({ ...cfg, credentials }),
          });
          closeConnectModal();
          toast(`Updated lane "${cfg.label}"`);
          await loadFleet();
        } else {
          const res = await api("/api/lanes", {
            method: "POST",
            body: JSON.stringify({ provider: meta.kind, config: cfg, credentials, position, create_only: true }),
          });
          closeConnectModal();
          state.selectedLaneId = res.lane.id;
          toast(`Connected ${meta.name} as lane "${res.lane.id}"`);
          setTab("topology");
          await loadFleet();
          orbit.inspectLane(res.lane.id);
        }
      } catch (e) {
        toast(e.message, "err");
      }
    };

    lockBodyForModal($("connectModal"));
    const firstInput = form.querySelector('input:not([readonly])');
    if (firstInput) firstInput.focus();
  }

  // ---------- VIEW 3: AGENT HOOKS & DECISION INSPECTOR ----------
  function renderHooks() {
    $("hooksGrid").innerHTML = state.hooks
      .map(
        (h) => `
      <article class="hook-card ${h.installed ? "is-installed" : ""}">
        <div class="hook-top">
          <div class="hook-brand">
            <div class="hook-emblem">${harnessIcon(h.id)}</div>
            <div class="hook-info">
              <div class="hook-name">${esc(h.name)}</div>
              <div class="hook-path" title="${esc(h.config_path)}">${esc(h.config_path)}</div>
            </div>
          </div>
          <span class="hook-status ${h.installed ? "is-installed" : ""}">
            <span class="status-dot ${h.installed ? "dot-ok" : h.detected ? "dot-info" : "dot-muted"}"></span>
            <span>${h.installed ? "Installed" : h.detected ? "Detected" : "Not detected"}</span>
          </span>
        </div>
        <div class="hook-foot">
          <button class="btn-link" data-diff="${esc(h.id)}" type="button">Preview JSON diff</button>
          <div class="hook-foot-actions">
            <label class="switch-label" title="${state.readOnly ? READ_ONLY_TIP : `Toggle PreToolUse hook for ${esc(h.name)}`}">
              <input type="checkbox" class="switch-input" data-hook="${esc(h.id)}" ${h.installed ? "checked" : ""} ${state.readOnly ? "disabled" : ""}>
              <span class="switch-track" aria-hidden="true"></span>
              <span>${h.installed ? "Enabled" : "Off"}</span>
            </label>
          </div>
        </div>
        <div class="hook-diff-box" id="diff-${esc(h.id)}" hidden></div>
      </article>`
      )
      .join("");

    $("hooksGrid").querySelectorAll("[data-hook]").forEach((inp) => {
      inp.onchange = async () => {
        if (state.readOnly) {
          inp.checked = !inp.checked;
          return;
        }
        inp.disabled = true;
        try {
          const res = await api("/api/hooks/toggle", {
            method: "POST",
            body: JSON.stringify({ harness: inp.dataset.hook, enable: inp.checked }),
          });
          toast(res.message);
          state.hooks = res.harnesses || [];
          $("pillHooks").textContent = String(state.hooks.filter((h) => h.installed).length);
          renderHooks();
          requestAnimationFrame(updateNavIndicator);
        } catch (e) {
          toast(e.message, "err");
          inp.checked = !inp.checked;
        } finally {
          inp.disabled = state.readOnly;
        }
      };
    });

    $("hooksGrid").querySelectorAll("[data-diff]").forEach((btn) => {
      btn.onclick = async () => {
        const hid = btn.dataset.diff;
        const box = $(`diff-${hid}`);
        if (!box) return;
        if (!box.hidden) {
          box.hidden = true;
          btn.textContent = "Preview JSON diff";
          return;
        }
        try {
          const diff = await api(`/api/hooks/diff?harness=${encodeURIComponent(hid)}`);
          box.textContent = `// ${diff.config_path}\n${diff.after_json}`;
          box.hidden = false;
          btn.textContent = "Hide JSON diff";
        } catch (e) {
          toast(e.message, "err");
        }
      };
    });
  }

  function renderHookGuides() {
    const grid = $("hookGuidesGrid");
    if (!grid) return;
    grid.innerHTML = (state.hookGuides || [])
      .map(
        (g) => `
      <div class="guide-card">
        <div class="guide-head">
          <span>${esc(g.name)}</span>
          <button class="btn btn-sm btn-ghost" data-copy-guide="${esc(g.id)}" type="button">${ICONS.copy}<span>Copy</span></button>
        </div>
        <div class="meta-text">${esc(g.summary)}</div>
        <div class="guide-snippet">${esc(g.snippet)}</div>
      </div>`
      )
      .join("");
    grid.querySelectorAll("[data-copy-guide]").forEach((btn) => {
      btn.onclick = () => {
        const g = state.hookGuides.find((x) => x.id === btn.dataset.copyGuide);
        if (g) copyText(g.snippet, `Copied ${g.name} snippet`);
      };
    });
  }

  async function runHookSim() {
    const cmd = $("hookSimInput").value.trim();
    if (!cmd) return;
    const seq = ++state.hookSimSeq;
    $("hookSimPresets").querySelectorAll("button").forEach((b) => {
      b.classList.toggle("active", b.dataset.cmd === cmd);
    });
    try {
      const res = await api(`/api/hooks/preview?cmd=${encodeURIComponent(cmd)}`);
      if (seq !== state.hookSimSeq) return;
      const out = $("hookSimOutput");
      let badgeCls = "passthrough";
      let badgeTxt = "PASSTHROUGH";
      if (res.action !== "passthrough") {
        if (res.mode === "offload") {
          badgeCls = "offload";
          badgeTxt = "AUTO-OFFLOAD";
        } else {
          badgeCls = "local";
          badgeTxt = `LOCAL GATE (${res.mode})`;
        }
      }
      const pred = res.predicted_route && res.predicted_route.selected_lane
        ? `Predicted live lane: #${res.predicted_route.selected_stage} ${res.predicted_route.selected_lane} (${res.predicted_route.provider})`
        : "";
      const traceSteps = [...(res.steps || []), ...(pred ? [pred] : [])];
      const hooksPaused = Boolean(res.hooks_paused || ($("masterHooksSwitch") && !$("masterHooksSwitch").checked));
      const pausedNoteHtml = hooksPaused
        ? `<div class="sim-paused-note" role="status"><span class="status-dot dot-warn"></span><span><strong>Global auto-offload is currently paused.</strong> Matching commands will pass through locally until resumed.</span></div>`
        : "";

      out.innerHTML = `
        ${pausedNoteHtml}
        <div class="sim-head">
          <div class="sim-head-left">
            <span class="sim-decision ${badgeCls}">${esc(badgeTxt)}</span>
            <span class="sim-explain">${esc(res.reason || "")}</span>
          </div>
          <div class="sim-head-actions">
            <button class="btn btn-sm btn-ghost" id="btnSimToPg" type="button" style="color:#d2d6e4;">Run in Playground →</button>
            <button class="btn btn-sm btn-ghost" id="btnCopySim" type="button" style="color:#d2d6e4;">${ICONS.copy}<span>Copy</span></button>
          </div>
        </div>
        <div class="sim-diff">
          <div class="diff-row">
            <span class="diff-tag">IN</span>
            <span class="diff-in">$ ${esc(cmd)}</span>
          </div>
          <div class="diff-row">
            <span class="diff-tag">OUT</span>
            <span class="diff-out ${res.action !== "passthrough" ? "is-rewritten" : ""}">$ ${esc(res.rewritten)}</span>
          </div>
        </div>
        ${
          traceSteps.length
            ? `<div class="sim-trace">${traceSteps.map((s, i) => `<div class="sim-trace-step"><span class="sim-trace-num">${i + 1}.</span><span>${esc(s)}</span></div>`).join("")}</div>`
            : ""
        }
      `;
      const copyBtn = $("btnCopySim");
      if (copyBtn) copyBtn.onclick = () => copyText(res.rewritten, "Copied rewritten command");
      const toPg = $("btnSimToPg");
      if (toPg) {
        toPg.onclick = () => {
          $("pgCmd").value = cmd;
          $("pgBrowser").checked = Boolean(res.is_browser);
          $("pgDocker").checked = Boolean(res.uses_docker);
          setTab("playground");
        };
      }
    } catch (e) {
      toast(e.message, "err");
    }
  }

  // ---------- VIEW 4: STREAMING RUN PLAYGROUND ----------
  function renderPlaygroundLanes() {
    const sel = $("pgLane");
    if (!sel || !state.fleet) return;
    const pgSig = JSON.stringify((state.fleet.lanes || []).map((l) => [l.id, l.stage, l.label, l.provider]));
    if (pgSig === state.lastPgLanesSig) return;
    state.lastPgLanesSig = pgSig;
    const prev = sel.value;
    sel.innerHTML =
      `<option value="">Auto-route (priority cascade)</option>` +
      state.fleet.lanes.map((l) => `<option value="${esc(l.id)}">#${l.stage} ${esc(l.label)} (${esc(l.provider)})</option>`).join("");
    if (prev) sel.value = prev;
  }

  function schedulePgRoutePreview(delayMs = 150) {
    clearTimeout(state.pgRouteTimer);
    state.pgRouteTimer = setTimeout(() => {
      state.pgRouteTimer = null;
      updatePgRoutePreview();
    }, delayMs);
  }

  async function updatePgRoutePreview() {
    const el = $("pgRoutePreview");
    if (!el || !state.fleet) return;
    clearTimeout(state.pgRouteTimer);
    state.pgRouteTimer = null;
    const seq = ++state.pgRouteSeq;
    const qs = new URLSearchParams({
      cmd: $("pgCmd").value.trim(),
      browser: $("pgBrowser").checked ? "1" : "0",
      docker: $("pgDocker").checked ? "1" : "0",
      timeout: String(Number($("pgTimeout").value) || 60),
      lane: $("pgLane").value || "",
    });
    try {
      const sim = await api(`/api/route/simulate?${qs.toString()}`);
      if (seq !== state.pgRouteSeq) return;
      el.classList.toggle("is-none", !sim.selected_lane);
      if (sim.selected_lane) {
        el.innerHTML = `<span class="status-dot dot-ok"></span><span>Will route →</span><span class="route-target">#${sim.selected_stage} ${esc(sim.selected_lane)}</span><span>(${esc(sim.provider)})</span>`;
      } else {
        const reasonTxt = sim.reason ? String(sim.reason).trim() : "";
        el.innerHTML = `<span class="status-dot dot-warn"></span><span class="route-target">No eligible lane</span>${reasonTxt ? `<span class="route-reason" title="${esc(reasonTxt)}">· ${esc(reasonTxt)}</span>` : ""}`;
      }
    } catch {}
  }

  function shellQuote(val) {
    const s = String(val ?? "");
    if (!s) return "''";
    if (/^[A-Za-z0-9_@%+=:,./-]+$/.test(s)) return s;
    return `'${s.replace(/'/g, "'\\''")}'`;
  }

  function buildPgCliSnippet() {
    const parts = ["boxlane run"];
    if ($("pgLane").value) parts.push(`--lane ${shellQuote($("pgLane").value)}`);
    if ($("pgBrowser").checked) parts.push("--browser");
    if ($("pgDocker").checked) parts.push("--docker");
    if ($("pgNoSync").checked) parts.push("--no-sync");
    const t = Number($("pgTimeout").value) || 60;
    if (t !== 600) parts.push(`--timeout ${t}`);
    const cwd = ($("pgCwd")?.value || "").trim();
    if (cwd) parts.push(`--dir ${shellQuote(cwd)}`);
    const installMode = ($("pgInstallMode")?.value || "auto").trim();
    if (installMode && installMode !== "auto") parts.push(`--install ${shellQuote(installMode)}`);
    const envRaw = ($("pgEnv")?.value || "").trim();
    if (envRaw) {
      envRaw
        .split(",")
        .map((s) => s.trim())
        .filter((s) => s.includes("="))
        .forEach((kv) => parts.push(`-e ${shellQuote(kv)}`));
    }
    const pull = ($("pgPull")?.value || "").trim();
    if (pull) pull.split(",").map((s) => s.trim()).filter(Boolean).forEach((p) => parts.push(`--pull ${shellQuote(p)}`));
    parts.push("--", $("pgCmd").value.trim());
    return parts.join(" ");
  }

  function setStepperPhase(phase, ok = true) {
    const stepper = $("pgStepper");
    if (!stepper) return;
    stepper.hidden = false;
    const order = ["routing", "syncing", "executing", "done"];
    const curIdx = order.indexOf(phase);
    stepper.querySelectorAll(".pipe-step").forEach((el) => {
      const idx = order.indexOf(el.dataset.step);
      el.classList.remove("is-active", "is-done", "is-err");
      if (phase === "done") {
        el.classList.add(idx === 3 && !ok ? "is-err" : "is-done");
      } else if (idx < curIdx) {
        el.classList.add("is-done");
      } else if (idx === curIdx) {
        el.classList.add("is-active");
      }
    });
  }

  function renderPgRecent() {
    const block = $("pgHistoryBlock");
    const list = $("pgRecentList");
    if (!block || !list) return;
    if (!state.pgSessionRuns.length) {
      block.hidden = true;
      return;
    }
    block.hidden = false;
    list.innerHTML = state.pgSessionRuns
      .slice(0, 6)
      .map(
        (r, i) => `
      <div class="pg-recent-row" data-pg-rec="${i}" tabindex="0" role="button">
        <div style="display:flex;align-items:center;gap:9px;min-width:0;">
          <span class="status-pill ${r.ok ? "ok" : "err"}">${r.ok ? "EXIT 0" : `EXIT ${r.rc}`}</span>
          <span class="mono" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(r.cmd)}</span>
        </div>
        <span class="meta-mono">${esc(r.lane_id)} · ${r.duration_sec}s</span>
      </div>`
      )
      .join("");
    list.querySelectorAll("[data-pg-rec]").forEach((el) => {
      const loadRecent = () => {
        const rec = state.pgSessionRuns[Number(el.dataset.pgRec)];
        if (!rec) return;
        $("pgCmd").value = rec.cmd;
        $("pgCmd").focus();
        updatePgRoutePreview();
      };
      el.onclick = loadRecent;
      el.onkeydown = (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          loadRecent();
        }
      };
    });
  }

  const MAX_PG_STREAM_NODES = 2000;
  const MAX_PG_BUF_CHARS = 524288;

  function appendPgChunk(targetEl, html) {
    if (!targetEl || !html) return;
    targetEl.insertAdjacentHTML("beforeend", html);
    if (targetEl.childNodes.length > MAX_PG_STREAM_NODES) {
      let notice = targetEl.firstElementChild;
      if (!notice || !notice.classList.contains("pg-trunc-notice")) {
        notice = document.createElement("div");
        notice.className = "pg-trunc-notice";
        notice.textContent = "… earlier output truncated …";
        targetEl.insertBefore(notice, targetEl.firstChild);
      }
      while (targetEl.childNodes.length > MAX_PG_STREAM_NODES) {
        const oldest = notice.nextSibling;
        if (!oldest) break;
        oldest.remove();
      }
    }
  }

  function appendPgBuf(buf, text) {
    const next = buf + text;
    if (next.length <= MAX_PG_BUF_CHARS) return next;
    return "… earlier output truncated …\n" + next.slice(-MAX_PG_BUF_CHARS);
  }

  async function runPlayground() {
    if (state.readOnly) return;
    const btn = $("btnPgRun");
    const cancelBtn = $("btnPgCancel");
    const cmd = $("pgCmd").value.trim();
    if (!cmd) return;

    const runId = `pg_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
    state.activeRunId = runId;
    state.activeRunCancelled = false;
    const ctrl = new AbortController();
    state.activeRunController = ctrl;

    btn.disabled = true;
    btn.innerHTML = `<span>Running...</span>`;
    cancelBtn.hidden = false;

    $("pgEmpty").hidden = true;
    const out = $("pgResult");
    out.hidden = false;

    const startedAt = performance.now();
    const timerEl = $("pgTimer");
    const timerIv = setInterval(() => {
      if (timerEl) timerEl.textContent = `${((performance.now() - startedAt) / 1000).toFixed(1)}s`;
    }, 100);
    setStepperPhase("routing");

    let stdoutBuf = "";
    let stderrBuf = "";
    let metaInfo = { lane_id: "...", provider: "", instance: "" };
    const stdoutAnsi = new Set();
    const stderrAnsi = new Set();
    let sawOutput = false;
    let hasStdout = false;
    let hasStderr = false;

    out.innerHTML = `
      <div class="pg-exec-head">
        <div class="pg-exec-meta" id="pgExecMeta">
          <span class="status-dot dot-info dot-pulse"></span>
          <span>Routing command through fleet...</span>
        </div>
        <button class="btn btn-sm btn-ghost" id="btnCopyPg" type="button" style="color:#d2d6e4;">${ICONS.copy}<span>Copy output</span></button>
      </div>
      <div class="pg-exec-body" id="pgExecBody"><div class="pg-stdout" id="pgStdout"><span class="ansi-dim" id="pgPlaceholder">$ ${esc(cmd)}\n</span></div><div class="pg-stderr" id="pgStderr" hidden></div></div>
    `;

    const bodyEl = $("pgExecBody");
    const stdoutEl = $("pgStdout");
    const stderrEl = $("pgStderr");
    const copyBtn = $("btnCopyPg");
    if (copyBtn) {
      copyBtn.onclick = () => {
        const combined = (stdoutBuf + (stderrBuf ? "\n" + stderrBuf : "")).trim();
        copyText(combined, "Copied command output");
      };
    }

    const envList = ($("pgEnv")?.value || "").split(",").map((s) => s.trim()).filter((s) => s.includes("="));
    const pullList = ($("pgPull")?.value || "").split(",").map((s) => s.trim()).filter(Boolean);

    const applyPgCancelledUi = (elapsedSec, laneMeta = metaInfo) => {
      setStepperPhase("done", false);
      if (timerEl) timerEl.textContent = `${elapsedSec}s`;
      const mEl = $("pgExecMeta");
      if (mEl) {
        const laneHtml =
          laneMeta && laneMeta.lane_id && laneMeta.lane_id !== "..."
            ? `<span>lane <strong>${esc(laneMeta.lane_id)}</strong></span><span>${esc(laneMeta.provider || "")}${laneMeta.instance ? `:${esc(laneMeta.instance)}` : ""}</span>`
            : "";
        mEl.innerHTML = `
          <span class="status-pill warn">CANCELLED</span>
          ${laneHtml}
          <span>${elapsedSec}s</span>
        `;
      }
      if (bodyEl && !bodyEl.querySelector(".pg-cancel-footer")) {
        const footer = document.createElement("div");
        footer.className = "pg-cancel-footer";
        footer.textContent = sawOutput
          ? "Execution cancelled by user — partial output preserved above."
          : "Execution cancelled by user.";
        bodyEl.appendChild(footer);
        bodyEl.scrollTop = bodyEl.scrollHeight;
      }
    };

    try {
      const res = await fetch("/api/run/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Boxlane-CSRF": "1" },
        signal: ctrl.signal,
        body: JSON.stringify({
          run_id: runId,
          cmd,
          lane: $("pgLane").value || null,
          timeout_sec: Number($("pgTimeout").value) || 60,
          browser: $("pgBrowser").checked,
          docker: $("pgDocker").checked,
          no_sync: $("pgNoSync").checked,
          cwd: ($("pgCwd")?.value || "").trim() || null,
          install_mode: $("pgInstallMode")?.value || "auto",
          env: envList,
          pull: pullList,
        }),
      });

      if (res.status === 401) {
        showAuthGate();
        throw new Error("Authentication required");
      }

      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.error || `HTTP ${res.status}`);
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let lineBuf = "";
      let finalEvt = null;

      const handleStreamLine = (rawLine) => {
        if (!rawLine.trim()) return;
        let evt;
        try { evt = JSON.parse(rawLine); } catch { return; }
        if (evt.type === "phase") {
          setStepperPhase(evt.phase, true);
        } else if (evt.type === "meta") {
          metaInfo = evt;
          const mEl = $("pgExecMeta");
          if (mEl && evt.lane_id) {
            mEl.innerHTML = `<span class="status-dot dot-info dot-pulse"></span><span>lane <strong>${esc(evt.lane_id)}</strong></span><span>${esc(evt.provider)}:${esc(evt.instance || "")}</span>`;
          }
        } else if (evt.type === "chunk") {
          const text = String(evt.text || "");
          if (!sawOutput) {
            sawOutput = true;
            const ph = $("pgPlaceholder");
            if (ph) ph.remove();
          }
          if (evt.stream === "stderr") {
            stderrBuf = appendPgBuf(stderrBuf, text);
            hasStderr = true;
            if (stderrEl) {
              stderrEl.hidden = false;
              appendPgChunk(stderrEl, ansiToHtml(text, stderrAnsi));
            }
          } else {
            stdoutBuf = appendPgBuf(stdoutBuf, text);
            hasStdout = true;
            if (stdoutEl) {
              appendPgChunk(stdoutEl, ansiToHtml(text, stdoutAnsi));
            }
          }
          if (bodyEl) {
            bodyEl.scrollTop = bodyEl.scrollHeight;
          }
        } else if (evt.type === "done") {
          finalEvt = evt;
        } else if (evt.type === "error") {
          throw new Error(evt.message || "Execution error");
        }
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        lineBuf += decoder.decode(value, { stream: true });
        const lines = lineBuf.split("\n");
        lineBuf = lines.pop() || "";

        for (const rawLine of lines) {
          handleStreamLine(rawLine);
        }
      }
      lineBuf += decoder.decode();
      if (lineBuf.trim()) handleStreamLine(lineBuf);

      const fin = finalEvt || { ok: false, rc: 1, lane_id: metaInfo.lane_id, provider: metaInfo.provider, instance: metaInfo.instance, duration_sec: 0 };
      const wasCancelled = state.activeRunCancelled || Boolean(fin.reason && /cancelled/i.test(fin.reason));
      if (wasCancelled) {
        const elapsedSec = fin.duration_sec || Number(((performance.now() - startedAt) / 1000).toFixed(1));
        applyPgCancelledUi(elapsedSec, fin);
      } else {
        setStepperPhase("done", fin.ok);
        if (timerEl) timerEl.textContent = `${fin.duration_sec}s`;

        const mEl = $("pgExecMeta");
        if (mEl) {
          mEl.innerHTML = `
            <span class="status-pill ${fin.ok ? "ok" : "err"}">EXIT ${fin.rc}</span>
            <span>lane <strong>${esc(fin.lane_id)}</strong></span>
            <span>${esc(fin.provider)}:${esc(fin.instance || "")}</span>
            <span>${fin.duration_sec}s</span>
          `;
        }
        if (!hasStdout && !hasStderr && stdoutEl) {
          stdoutEl.innerHTML = `<span class="ansi-dim">(no output)</span>`;
        }
      }

      state.pgSessionRuns.unshift({ cmd, ok: fin.ok, rc: fin.rc, lane_id: fin.lane_id, duration_sec: fin.duration_sec });
      if (state.pgSessionRuns.length > 25) state.pgSessionRuns.length = 25;
      state.pgHistoryIdx = -1;
      renderPgRecent();
      await loadFleet({ silent: true });
    } catch (e) {
      setStepperPhase("done", false);
      if (e.name === "AbortError" && (sawOutput || stdoutEl || stderrEl)) {
        const elapsedSec = Number(((performance.now() - startedAt) / 1000).toFixed(1));
        applyPgCancelledUi(elapsedSec, metaInfo);
        loadFleet({ silent: true }).catch(() => {});
      } else {
        out.innerHTML = `
          <div class="pg-exec-head">
            <div class="pg-exec-meta">
              <span class="status-pill err">ERROR</span>
              <span>${e.name === "AbortError" ? "Execution cancelled" : "Dispatch failed"}</span>
            </div>
          </div>
          <div class="pg-exec-body" style="color:#ff8c91;">${esc(e.message)}</div>
        `;
      }
    } finally {
      clearInterval(timerIv);
      state.activeRunId = null;
      state.activeRunController = null;
      state.activeRunCancelled = false;
      btn.disabled = state.readOnly;
      btn.innerHTML = `${ICONS.play}<span>Dispatch</span>`;
      cancelBtn.hidden = true;
    }
  }

  // ---------- VIEW 5: DISPATCH HISTORY & SVG ANALYTICS ----------
  function renderTimelineChart(timeline) {
    const host = $("histTimeline");
    if (!host) return;
    const data = timeline || [];
    const maxVal = Math.max(1, ...data.map((d) => (d.ok || 0) + (d.failed || 0)));
    const hasAny = data.some((d) => (d.ok || 0) + (d.failed || 0) > 0);
    if (!hasAny) {
      host.innerHTML = `<div class="meta-text" style="padding:32px 0;text-align:center;">No dispatches recorded in this time window yet.</div>`;
      return;
    }

    const svgW = 540;
    const svgH = 156;
    const padB = 22;
    const padT = 10;
    const plotH = svgH - padB - padT;
    const colW = svgW / Math.max(1, data.length);
    const barW = Math.max(8, Math.min(22, colW * 0.62));

    const gridLines = [0, 0.5, 1]
      .map((frac) => {
        const y = (padT + plotH * (1 - frac)).toFixed(1);
        return `<line class="tl-grid-line" x1="0" y1="${y}" x2="${svgW}" y2="${y}"/>`;
      })
      .join("");

    const labelIndices = new Set([0, Math.floor((data.length - 1) * 0.25), Math.floor((data.length - 1) * 0.5), Math.floor((data.length - 1) * 0.75), data.length - 1]);
    const bars = data
      .map((d, i) => {
        const x = i * colW + (colW - barW) / 2;
        const okH = ((d.ok || 0) / maxVal) * plotH;
        const errH = ((d.failed || 0) / maxVal) * plotH;
        const okY = padT + plotH - okH;
        const errY = okY - errH;
        const showLbl = labelIndices.has(i);
        return `
        <g class="tl-bar-group" data-tl-idx="${i}">
          ${okH > 0 ? `<rect class="tl-bar-ok" x="${x.toFixed(1)}" y="${okY.toFixed(1)}" width="${barW.toFixed(1)}" height="${okH.toFixed(1)}" rx="2"/>` : ""}
          ${errH > 0 ? `<rect class="tl-bar-err" x="${x.toFixed(1)}" y="${errY.toFixed(1)}" width="${barW.toFixed(1)}" height="${errH.toFixed(1)}" rx="2"/>` : ""}
          <rect class="tl-bar-hit" x="${(i * colW).toFixed(1)}" y="0" width="${colW.toFixed(1)}" height="${svgH}"/>
          ${showLbl ? `<text class="tl-axis-lbl" x="${(x + barW / 2).toFixed(1)}" y="${svgH - 4}" text-anchor="middle">${esc(d.label)}</text>` : ""}
        </g>`;
      })
      .join("");

    host.innerHTML = `<svg class="timeline-svg" viewBox="0 0 ${svgW} ${svgH}" role="img" aria-label="Dispatch timeline chart">${gridLines}${bars}</svg>`;
    const hoverLbl = $("histChartHover");
    host.querySelectorAll("[data-tl-idx]").forEach((g) => {
      g.onmouseenter = () => {
        const d = data[Number(g.dataset.tlIdx)];
        if (d && hoverLbl) hoverLbl.textContent = `${d.label} · ${d.ok} ok · ${d.failed} failed`;
      };
      g.onmouseleave = () => {
        if (hoverLbl) hoverLbl.textContent = "";
      };
    });
  }

  function renderHistory() {
    const h = state.history;
    if (!h) return;

    // Populate lane filter options dynamically (configured lanes + extra historical/unrouted lanes)
    const laneSel = $("histLaneFilter");
    if (laneSel) {
      const cur = state.histFilters.lane;
      const configuredLanes = (state.fleet && state.fleet.lanes) || [];
      const configuredIds = new Set(configuredLanes.map((l) => l.id));
      (h.lane_shares || []).forEach((s) => {
        if (s && s.lane_id && !configuredIds.has(s.lane_id)) {
          state.seenHistoryLanes.add(s.lane_id);
        }
      });
      if ((h.unrouted_runs || 0) > 0 && !configuredIds.has("none")) {
        state.seenHistoryLanes.add("none");
      }
      if (cur && !configuredIds.has(cur)) {
        state.seenHistoryLanes.add(cur);
      }
      const extraLanes = Array.from(state.seenHistoryLanes)
        .filter((id) => !configuredIds.has(id))
        .sort((a, b) => (a === "none" ? -1 : b === "none" ? 1 : a.localeCompare(b)));

      const opts = [
        `<option value="">All lanes</option>`,
        ...configuredLanes.map((l) => `<option value="${esc(l.id)}">${esc(l.label)}</option>`),
        ...extraLanes.map((id) => {
          const lbl = id === "none" ? "Unrouted (no eligible lane)" : `${id} (removed)`;
          return `<option value="${esc(id)}">${esc(lbl)}</option>`;
        }),
      ];
      laneSel.innerHTML = opts.join("");
      laneSel.value = cur;
    }

    const srHtml =
      h.success_rate != null
        ? `<span class="metric-val ${h.success_rate >= 90 ? "is-accent" : h.success_rate < 70 ? "is-warn" : ""}">${h.success_rate}</span><span class="metric-unit">%</span>`
        : `<span class="metric-val">—</span>`;

    const unroutedRuns = Number(h.unrouted_runs || 0);
    const histKpisEl = $("histKpis");
    histKpisEl.classList.toggle("has-5-cols", unroutedRuns > 0);
    histKpisEl.innerHTML = `
      <div class="metric-cell">
        <span class="metric-label">Total runs</span>
        <div class="metric-value-row"><span class="metric-val">${h.total}</span></div>
        <span class="metric-sub">${h.ok} succeeded · ${h.failed} failed</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">Success rate</span>
        <div class="metric-value-row">${srHtml}</div>
        <span class="metric-sub">Exit code 0 executions</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">Offloaded to cloud</span>
        <div class="metric-value-row"><span class="metric-val is-accent">${h.offload_pct}</span><span class="metric-unit">%</span></div>
        <span class="metric-sub">${formatDuration(h.local_cpu_saved_sec)} saved off local CPU</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">Failover spillovers</span>
        <div class="metric-value-row"><span class="metric-val">${h.spillovers}</span></div>
        <span class="metric-sub">Avg ${h.avg_duration_sec}s · ${formatDuration(h.total_duration_sec)} total</span>
      </div>
      ${
        unroutedRuns > 0
          ? `<div class="metric-cell is-unrouted" id="histUnroutedKpi">
              <span class="metric-label">Unrouted</span>
              <div class="metric-value-row"><span class="metric-val is-warn">${unroutedRuns}</span></div>
              <span class="metric-sub">No eligible lane (exit 125)</span>
            </div>`
          : ""
      }
    `;

    renderTimelineChart(h.timeline);

    // Workload mix bar
    const wlEntries = Object.entries(h.by_workload || {}).filter(([, c]) => c > 0);
    const wlTotal = wlEntries.reduce((a, [, c]) => a + c, 0);
    const wlWrap = $("histWorkloads");
    if (wlWrap) {
      if (wlTotal > 0) {
        wlWrap.innerHTML = `
          <div class="workload-seg-bar">
            ${wlEntries.map(([k, c]) => `<div class="wl-seg wl-${esc(k)}" style="width:${((c / wlTotal) * 100).toFixed(1)}%" title="${esc(k)}: ${c}"></div>`).join("")}
          </div>
          <div class="workload-legend">
            ${wlEntries.map(([k, c]) => `<span class="wl-leg-item"><span class="wl-swatch wl-${esc(k)}"></span>${esc(k)} ${c}</span>`).join("")}
          </div>
        `;
      } else {
        wlWrap.innerHTML = "";
      }
    }

    $("histShares").innerHTML = h.lane_shares.length
      ? h.lane_shares
          .map((s) => {
            const okPct = s.count ? (s.ok / s.count) * s.pct : 0;
            const errPct = s.count ? (s.failed / s.count) * s.pct : 0;
            return `
          <div class="share-row">
            <div class="share-lane">
              <span class="status-dot ${s.failed > 0 && s.ok === 0 ? "dot-danger" : "dot-ok"}"></span>
              <span class="share-lane-name" title="${esc(s.lane_id)}">${esc(s.lane_id)}</span>
            </div>
            <div class="share-track" title="${s.ok} ok, ${s.failed} failed, avg ${s.avg_duration_sec}s">
              <div class="share-fill" style="width:${okPct.toFixed(1)}%"></div>
              ${errPct > 0 ? `<div class="share-fill-err" style="width:${errPct.toFixed(1)}%"></div>` : ""}
            </div>
            <span class="share-stat">${s.count} · ${s.avg_duration_sec}s</span>
          </div>`;
          })
          .join("")
      : `<div class="meta-text">No dispatches recorded in this window yet.</div>`;

    $("histCount").textContent = `${h.events.length} shown`;
    $("histTableBody").innerHTML = h.events.length
      ? h.events
          .map((e, idx) => {
            const skipped = e.skipped || [];
            let routingHtml = `<span class="route-cell-direct">direct</span>`;
            if (e.pinned) {
              routingHtml = `<span class="route-cell-pinned">pinned</span>`;
            } else if (skipped.length) {
              const tip = skipped.map((x) => `${x.lane_id}: ${x.reason}`).join(" -> ");
              routingHtml = `<span class="route-cell-hops" title="${esc(tip)}">${skipped.length} skip${skipped.length > 1 ? "s" : ""}</span>`;
            }
            const iso = e.ts ? new Date(e.ts * 1000).toLocaleString() : "";
            return `
            <tr class="is-clickable" data-hist-idx="${idx}" tabindex="0">
              <td><span class="status-pill ${e.ok ? "ok" : "err"}">${e.ok ? "OK" : `E${e.rc}`}</span></td>
              <td class="mono meta-mono" title="${esc(iso)}">${formatRelativeTime(e.ts)}</td>
              <td class="mono">${esc(e.lane_id)} <span class="meta-mono">(${esc(e.provider)})</span></td>
              <td class="mono" style="font-size:12px;color:var(--ink-2);">${esc(e.project || "—")}</td>
              <td><span class="workload-label">${esc(e.workload)}</span></td>
              <td class="mono">${formatDuration(e.duration_sec)}</td>
              <td>${routingHtml}</td>
              <td><div class="cmd-cell" title="${esc(e.cmd)}">${esc(e.cmd)}</div></td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="8" class="meta-text" style="padding:28px 12px;text-align:center;">No runs match the selected window and filters.</td></tr>`;

    $("histTableBody").querySelectorAll("[data-hist-idx]").forEach((row) => {
      const openRun = () => openHistoryDetail(h.events[Number(row.dataset.histIdx)]);
      row.onclick = openRun;
      row.onkeydown = (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          openRun();
        }
      };
    });
  }

  function openHistoryDetail(e) {
    if (!e) return;
    $("detailTitle").textContent = `${e.ok ? "Succeeded" : `Failed (EXIT ${e.rc})`} on ${e.lane_id}`;
    $("detailSub").textContent = `${e.provider}:${e.instance || ""} · ${formatDuration(e.duration_sec)} · ${e.ts ? new Date(e.ts * 1000).toLocaleString() : ""}`;
    const skips = e.skipped || [];
    $("detailBody").innerHTML = `
      <div class="drawer-section">
        <div class="drawer-sec-title">Command</div>
        <div class="hook-diff-box">${esc(e.cmd)}</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button class="btn btn-sm btn-primary" id="btnHistRerun" type="button">${ICONS.play}<span>Re-run in Playground</span></button>
          <button class="btn btn-sm" id="btnHistCopyCmd" type="button">${ICONS.copy}<span>Copy command</span></button>
        </div>
      </div>
      <div class="drawer-section">
        <div class="drawer-sec-title">Execution metadata</div>
        <div class="kv"><span class="kv-k">Lane</span><span class="kv-v">${esc(e.lane_id)} (${esc(e.provider)})</span></div>
        <div class="kv"><span class="kv-k">Instance</span><span class="kv-v">${esc(e.instance || "—")}</span></div>
        <div class="kv"><span class="kv-k">Workload</span><span class="kv-v">${esc(e.workload)}</span></div>
        <div class="kv"><span class="kv-k">Duration</span><span class="kv-v">${formatDuration(e.duration_sec)} (wait ${e.wait_sec || 0}s)</span></div>
        <div class="kv"><span class="kv-k">Source</span><span class="kv-v">${esc(e.source || "router")}</span></div>
        <div class="kv"><span class="kv-k">Directory</span><span class="kv-v">${esc(e.cwd || "—")}</span></div>
      </div>
      <div class="drawer-section">
        <div class="drawer-sec-title">Failover provenance</div>
        ${
          e.pinned
            ? `<div class="meta-text">Explicitly pinned to lane <code>${esc(e.lane_id)}</code> (no spillover).</div>`
            : skips.length
              ? skips.map((s) => `<div class="kv"><span class="kv-k">${esc(s.lane_id)}</span><span class="kv-v is-warn">${esc(s.reason)}</span></div>`).join("")
              : `<div class="meta-text">Routed directly on first eligible lane.</div>`
        }
      </div>
    `;
    $("btnHistCopyCmd").onclick = () => copyText(e.cmd, "Copied command");
    $("btnHistRerun").onclick = () => {
      unlockBodyForModal($("detailModal"));
      $("pgCmd").value = e.cmd;
      if (e.cwd && $("pgCwd")) $("pgCwd").value = e.cwd;
      $("pgBrowser").checked = e.workload === "browser";
      $("pgDocker").checked = e.workload === "docker";
      setTab("playground");
    };
    lockBodyForModal($("detailModal"));
  }

  function exportHistoryCsv() {
    const evs = (state.history && state.history.events) || [];
    if (!evs.length) {
      toast("No runs to export in current filter", "err");
      return;
    }
    const cols = ["timestamp", "status", "rc", "lane_id", "provider", "project", "workload", "duration_sec", "pinned", "spillovers", "cmd"];
    const escCsv = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const rows = [
      cols.join(","),
      ...evs.map((e) =>
        [
          e.ts ? new Date(e.ts * 1000).toISOString() : "",
          e.ok ? "ok" : "failed",
          e.rc,
          e.lane_id,
          e.provider,
          e.project || "",
          e.workload,
          e.duration_sec,
          e.pinned ? "true" : "false",
          (e.skipped || []).length,
          e.cmd,
        ]
          .map(escCsv)
          .join(",")
      ),
    ];
    const blob = new Blob([rows.join("\n")], { type: "text/csv;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `boxlane-history-${Date.now()}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
    toast(`Exported ${evs.length} runs to CSV`);
  }

  // ---------- SYSTEM DOCTOR & CONFIG EXPORT DRAWER ----------
  async function fetchDoctorReport() {
    try {
      const doc = await api("/api/doctor");
      state.doctor = doc;
      return doc;
    } catch (e) {
      if (e.message === "Authentication required") return null;
      await loadPreflight();
      const pf = state.preflight;
      if (!pf) return null;
      return {
        version: pf.version,
        python: pf.python,
        ok: true,
        paths: {
          config_file: pf.config_path,
          events_log: pf.events_path,
          lock_dir: pf.lock_dir,
        },
        cli_tools: Object.fromEntries(Object.entries(pf.tools || {}).map(([k, v]) => [k, { available: Boolean(v), path: null }])),
        python_sdks: Object.fromEntries(Object.entries(pf.sdks || {}).map(([k, v]) => [k, { installed: Boolean(v), origin: null }])),
        credentials: null,
        tripped_breakers: [],
        hooks: null,
        warnings: [],
      };
    }
  }

  function renderDoctorDrawerContent(doc) {
    $("detailTitle").textContent = "System diagnostics and settings";
    $("detailSub").textContent = `Boxlane v${doc.version} · Python ${doc.python}`;

    const warnings = Array.isArray(doc.warnings) ? doc.warnings : [];
    const breakers = Array.isArray(doc.tripped_breakers) ? doc.tripped_breakers : [];
    const creds = doc.credentials || null;
    const hooks = Array.isArray(doc.hooks) ? doc.hooks : null;
    const pathsInfo = doc.paths || {};

    const bannerHtml = warnings.length
      ? `<div class="doctor-banner is-warn" id="doctorWarnings" role="status">
          <div class="doctor-banner-head">
            <span class="status-dot dot-warn"></span>
            <strong>${warnings.length} diagnostic warning${warnings.length === 1 ? "" : "s"} detected</strong>
          </div>
          <ul class="doctor-warn-list">
            ${warnings.map((w) => `<li>${esc(w)}</li>`).join("")}
          </ul>
        </div>`
      : `<div class="doctor-banner is-ok" id="doctorWarnings" role="status">
          <div class="doctor-banner-head">
            <span class="status-dot dot-ok"></span>
            <strong>All system checks passed</strong>
          </div>
          <div class="meta-text">No active warnings, permission issues, or tripped circuit breakers.</div>
        </div>`;

    const breakersHtml = breakers.length
      ? breakers
          .map((b) => {
            const remSec = Math.max(0, Math.ceil(Number(b.remaining_sec || 0)));
            const fails = Number(b.failures ?? b.fails ?? 0);
            const lid = String(b.lane_id || "");
            const disabledAttr = state.readOnly
              ? `disabled title="${READ_ONLY_TIP}"`
              : !lid
                ? `disabled title="No lane ID associated with breaker"`
                : "";
            return `
              <div class="doctor-breaker-row" data-breaker-key="${esc(b.key)}">
                <div class="doctor-breaker-info">
                  <div class="doctor-breaker-head">
                    <span class="status-dot dot-danger"></span>
                    <span class="mono doctor-breaker-key">${esc(b.key)}</span>
                    <span class="instance-cooldown-chip">cooldown ${remSec}s</span>
                    ${fails > 0 ? `<span class="meta-mono">${fails} fail${fails === 1 ? "" : "s"}</span>` : ""}
                  </div>
                  <div class="doctor-breaker-reason">${esc(b.reason || "Circuit breaker tripped")}</div>
                </div>
                <button class="btn btn-sm" type="button" data-reset-breaker-lane="${esc(lid)}" ${disabledAttr}>${ICONS.reset}<span>Reset</span></button>
              </div>`;
          })
          .join("")
      : `<div class="meta-text">No tripped circuit breakers.</div>`;

    let credsHtml = "";
    if (creds) {
      const files = Array.isArray(creds.files) ? creds.files : [];
      const dirStatus = !creds.exists
        ? `<span class="kv-v">Not created yet</span>`
        : `<span class="kv-v ${creds.dir_ok ? "is-ready" : "is-warn"}">${esc(creds.dir_mode || "present")}${creds.dir_ok ? " · OK" : " (expected 0o700)"}</span>`;
      const fileRows = files.length
        ? files
            .map(
              (f) =>
                `<div class="kv"><span class="kv-k mono">${esc(f.name)}</span><span class="kv-v ${f.ok ? "is-ready" : "is-warn"}">${esc(f.mode)}${f.ok ? " · OK" : " (expected 0o600)"}</span></div>`
            )
            .join("")
        : `<div class="meta-text">No saved credential files yet.</div>`;
      credsHtml = `
        <div class="drawer-section" id="doctorCredentials">
          <div class="drawer-sec-title">Credential file permissions</div>
          <div class="kv"><span class="kv-k">Credentials dir</span>${dirStatus}</div>
          ${fileRows}
        </div>`;
    }

    let hooksHtml = "";
    if (hooks) {
      const hookRows = hooks.length
        ? hooks
            .map((h) => {
              let valHtml = `<span class="kv-v">Not detected</span>`;
              if (h.json_valid === false) {
                valHtml = `<span class="kv-v is-danger" title="${esc(h.json_error || "")}">Invalid JSON${h.json_error ? `: ${esc(h.json_error)}` : ""}</span>`;
              } else if (h.installed) {
                valHtml = `<span class="kv-v is-ready">Installed · Valid JSON</span>`;
              } else if (h.config_exists || h.detected) {
                valHtml = `<span class="kv-v">Detected · Valid JSON</span>`;
              }
              return `<div class="kv"><span class="kv-k">${esc(h.name || h.id)}</span>${valHtml}</div>`;
            })
            .join("")
        : `<div class="meta-text">No agent harness configs found.</div>`;
      hooksHtml = `
        <div class="drawer-section" id="doctorHooks">
          <div class="drawer-sec-title">Agent hooks integrity</div>
          ${hookRows}
        </div>`;
    }

    const toolsObj = doc.cli_tools || {};
    const toolsRows = Object.entries(toolsObj)
      .map(([k, info]) => {
        const ok = typeof info === "object" && info !== null ? Boolean(info.available) : Boolean(info);
        const toolPath = typeof info === "object" && info !== null && info.path ? info.path : "";
        return `<div class="kv"><span class="kv-k">${esc(k)} CLI</span><span class="kv-v ${ok ? "is-ready" : "is-warn"}" title="${esc(toolPath)}">${ok ? "Installed" : "Not found"}</span></div>`;
      })
      .join("");
    const sdksObj = doc.python_sdks || {};
    const sdkRows = Object.entries(sdksObj)
      .map(([k, info]) => {
        const ok = typeof info === "object" && info !== null ? Boolean(info.installed) : Boolean(info);
        return `<div class="kv"><span class="kv-k">${esc(k)} SDK</span><span class="kv-v ${ok ? "is-ready" : "is-warn"}">${ok ? "Installed" : `pip install "boxlane[${k}]"`}</span></div>`;
      })
      .join("");

    $("detailBody").innerHTML = `
      ${bannerHtml}
      <div class="drawer-section" id="doctorBreakers">
        <div class="drawer-sec-title">Circuit breakers${breakers.length ? ` (${breakers.length} tripped)` : ""}</div>
        <div class="doctor-breakers-list">${breakersHtml}</div>
      </div>
      ${credsHtml}
      ${hooksHtml}
      <div class="drawer-section">
        <div class="drawer-sec-title">Local paths</div>
        <div class="kv"><span class="kv-k">Routing config</span><span class="kv-v">${esc(pathsInfo.config_file || "")}</span></div>
        ${pathsInfo.credentials_dir ? `<div class="kv"><span class="kv-k">Credentials dir</span><span class="kv-v">${esc(pathsInfo.credentials_dir)}</span></div>` : ""}
        <div class="kv"><span class="kv-k">Dispatch ledger</span><span class="kv-v">${esc(pathsInfo.events_log || "")}</span></div>
        <div class="kv"><span class="kv-k">Slot lock dir</span><span class="kv-v">${esc(pathsInfo.lock_dir || "")}</span></div>
        ${pathsInfo.health_file ? `<div class="kv"><span class="kv-k">Health state</span><span class="kv-v">${esc(pathsInfo.health_file)}</span></div>` : ""}
      </div>
      <div class="drawer-section">
        <div class="drawer-sec-title">CLI tools</div>
        ${toolsRows}
      </div>
      <div class="drawer-section">
        <div class="drawer-sec-title">Optional Python cloud SDKs</div>
        ${sdkRows}
      </div>
      <div class="drawer-section">
        <div class="drawer-sec-title">Shareable configuration</div>
        <p class="meta-text" style="margin:0;">Download a sanitized copy of routing.json with all API keys and tokens stripped.</p>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button class="btn btn-sm btn-primary" id="btnExportCfg" type="button">Download sanitized routing.json</button>
          <button class="btn btn-sm" id="btnResetAllBreakers" type="button" ${state.readOnly ? `disabled title="${READ_ONLY_TIP}"` : ""}>${ICONS.reset}<span>Reset all circuit breakers</span></button>
        </div>
      </div>
    `;

    $("detailBody").querySelectorAll("[data-reset-breaker-lane]").forEach((btn) => {
      btn.onclick = async () => {
        if (state.readOnly) return;
        const laneId = btn.dataset.resetBreakerLane;
        if (!laneId) return;
        btn.disabled = true;
        try {
          const res = await api("/api/action", {
            method: "POST",
            body: JSON.stringify({ action: "reset_health", lane_id: laneId }),
          });
          toast(res.message || `Cleared breaker for ${laneId}`);
          await loadFleet();
          const refreshed = await fetchDoctorReport();
          if (refreshed) renderDoctorDrawerContent(refreshed);
        } catch (e) {
          toast(e.message, "err");
          btn.disabled = state.readOnly;
        }
      };
    });

    $("btnExportCfg").onclick = async () => {
      try {
        const cfg = await api("/api/config/export");
        const blob = new Blob([JSON.stringify(cfg, null, 2)], { type: "application/json" });
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = "boxlane-routing-export.json";
        a.click();
        URL.revokeObjectURL(a.href);
        toast("Exported sanitized routing.json");
      } catch (e) {
        toast(e.message, "err");
      }
    };
    $("btnResetAllBreakers").onclick = async () => {
      if (state.readOnly) return;
      try {
        const res = await api("/api/action", { method: "POST", body: JSON.stringify({ action: "reset_health" }) });
        toast(res.message);
        await loadFleet();
        const refreshed = await fetchDoctorReport();
        if (refreshed) renderDoctorDrawerContent(refreshed);
      } catch (e) {
        toast(e.message, "err");
      }
    };
  }

  async function openDoctorDrawer() {
    const doc = await fetchDoctorReport();
    if (!doc) return;
    renderDoctorDrawerContent(doc);
    if ($("detailModal").hidden) {
      lockBodyForModal($("detailModal"));
    }
  }

  // ---------- COMMAND PALETTE (Cmd/Ctrl+K) ----------
  function getPaletteCommands() {
    const cmds = [
      { label: "Go to Dispatch", meta: "Tab", run: () => navigateFromDispatch("dispatch") },
      { label: "Simulate a route", meta: "Preview", run: () => runway.simulation() },
      { label: "Go to Fleet Topology", meta: "Tab", run: () => setTab("topology") },
      { label: "Go to Provider Catalog", meta: "Tab", run: () => setTab("providers") },
      { label: "Go to Agent Hooks", meta: "Tab", run: () => setTab("hooks") },
      { label: "Go to Run Playground", meta: "Tab", run: () => setTab("playground") },
      { label: "Go to Dispatch History", meta: "Tab", run: () => setTab("history") },
    ];
    if (!state.readOnly) {
      cmds.push(
        { label: "Test all enabled lanes", meta: "Action", run: () => $("btnTestAll").click() },
        { label: "Pause all idle cloud VMs", meta: "Action", run: () => $("btnPauseIdle").click() }
      );
    }
    cmds.push(
      { label: "Switch light / dark theme", meta: "Shortcut T", run: () => applyTheme(state.theme === "dark" ? "light" : "dark") },
      { label: "Open System Doctor & Config Export", meta: "Diagnostics", run: () => openDoctorDrawer() }
    );
    if (state.fleet) {
      state.fleet.lanes.forEach((l) => {
        cmds.push({
          label: `Inspect lane: ${l.label}`,
          meta: `#${l.stage} ${l.provider}`,
          run: () => {
            state.selectedLaneId = l.id;
            state.userPickedLane = true;
            state.selectedJobSlotId = null;
            setTab("topology");
            renderTopology({ forceLanes: true });
            orbit.inspectLane(l.id);
          },
        });
      });
      if (!state.readOnly) {
        (state.fleet.catalog || []).forEach((p) => {
          cmds.push({
            label: `Connect provider: ${p.name}`,
            meta: p.category,
            run: () => handleProviderCardAction(p.kind),
          });
        });
      }
    }
    return cmds;
  }

  function renderPaletteList() {
    const q = ($("cmdPaletteInput").value || "").trim().toLowerCase();
    const items = getPaletteCommands().filter((c) => !q || `${c.label} ${c.meta}`.toLowerCase().includes(q));
    state.paletteIdx = Math.min(state.paletteIdx, Math.max(0, items.length - 1));
    const list = $("cmdPaletteList");
    list.innerHTML = items.length
      ? items
          .map(
            (c, i) => `
          <button class="palette-item ${i === state.paletteIdx ? "is-selected" : ""}" data-pal-idx="${i}" type="button" role="option">
            <span>${esc(c.label)}</span>
            <span class="palette-item-meta">${esc(c.meta)}</span>
          </button>`
          )
          .join("")
      : `<div class="meta-text" style="padding:18px;text-align:center;">No matching commands</div>`;
    list.querySelectorAll("[data-pal-idx]").forEach((btn) => {
      btn.onclick = () => {
        const chosen = items[Number(btn.dataset.palIdx)];
        closeCommandPalette();
        if (chosen) chosen.run();
      };
    });
    list._items = items;
  }

  function openCommandPalette(prefill = "") {
    $("cmdPaletteInput").value = prefill;
    state.paletteIdx = 0;
    lockBodyForModal($("cmdPalette"));
    renderPaletteList();
    $("cmdPaletteInput").focus();
  }

  function closeCommandPalette() {
    unlockBodyForModal($("cmdPalette"));
  }

  // ---------- EVENTS & WIRING ----------
  document.querySelectorAll(".tab, .mob-nav-btn").forEach((b) => {
    b.onclick = () => setTab(b.dataset.tab);
  });

  // WAI-ARIA Left/Right/Home/End keyboard navigation on desktop tablist
  $("navTabs").addEventListener("keydown", (ev) => {
    const tabs = Array.from($("navTabs").querySelectorAll('[role="tab"]'));
    const cur = tabs.indexOf(document.activeElement);
    if (cur < 0) return;
    let next = cur;
    if (ev.key === "ArrowRight") next = (cur + 1) % tabs.length;
    else if (ev.key === "ArrowLeft") next = (cur - 1 + tabs.length) % tabs.length;
    else if (ev.key === "Home") next = 0;
    else if (ev.key === "End") next = tabs.length - 1;
    else return;
    ev.preventDefault();
    tabs[next].focus();
    setTab(tabs[next].dataset.tab);
  });

  $("brandHome").onclick = (ev) => {
    ev.preventDefault();
    navigateFromDispatch("dispatch");
  };

  $("hostPill").onclick = openDoctorDrawer;
  $("btnCmdPalette").onclick = () => openCommandPalette("");
  $("btnThemeToggle").onclick = () => applyTheme(state.theme === "dark" ? "light" : "dark");

  $("btnCopyInstall").onclick = () => copyText("uv tool install boxlane && boxlane ui --open", "Copied install command");
  $("btnRetryConn").onclick = () => {
    state.sseBackoffMs = 2000;
    loadFleet();
    startSSE();
  };

  if ($("btnAuthLogout")) {
    $("btnAuthLogout").onclick = async () => {
      stopSSEReconnectTimer();
      if (state.sse) {
        try { state.sse.close(); } catch {}
        state.sse = null;
      }
      try {
        await fetch("/api/auth/logout", {
          method: "POST",
          headers: { "X-Boxlane-CSRF": "1", "Content-Type": "application/json" },
          body: "{}",
        });
      } catch {}
      if ($("authTokenInput")) $("authTokenInput").value = "";
      if ($("authErr")) $("authErr").hidden = true;
      showAuthGate();
    };
  }

  $("btnRefresh").onclick = () => {
    const btn = $("btnRefresh");
    btn.classList.remove("spinning");
    void btn.offsetWidth;
    btn.classList.add("spinning");
    loadFleet();
    if (state.tab === "history") loadHistory();
    if (state.tab === "hooks") loadHooks();
  };

  // + Connect works usefully from EVERY tab (never a dead click on Providers!)
  $("btnConnectQuick").onclick = () => {
    if (state.readOnly) return;
    if (state.tab === "providers") {
      openCommandPalette("Connect provider:");
    } else {
      setTab("providers");
    }
  };

  if ($("btnOpenPlayground")) $("btnOpenPlayground").onclick = () => setTab("playground");

  // Lane filter toggle (All vs Active)
  if ($("laneFilterToggle")) {
    $("laneFilterToggle").querySelectorAll("button").forEach((b) => {
      b.classList.toggle("active", b.dataset.lfilter === state.laneFilter);
      b.onclick = () => {
        state.laneFilter = b.dataset.lfilter;
        $("laneFilterToggle").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
        renderTopology({ forceLanes: true });
      };
    });
  }

  // Density toggle
  $("densityToggle").querySelectorAll("button").forEach((b) => {
    b.classList.toggle("active", b.dataset.density === state.density);
    b.onclick = () => {
      state.density = b.dataset.density;
      localStorage.setItem("boxlane.density", state.density);
      $("densityToggle").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      renderTopology({ forceLanes: true });
    };
  });

  // Test All Lanes & Pause Idle
  $("btnTestAll").onclick = async () => {
    if (state.readOnly) return;
    const btn = $("btnTestAll");
    btn.disabled = true;
    try {
      const res = await api("/api/action", { method: "POST", body: JSON.stringify({ action: "test_all" }) });
      (res.results || []).forEach((r) => {
        if (r.ok && r.latency_ms != null) state.latencies[r.lane_id] = r.latency_ms;
      });
      toast(res.message || "Tested all lanes");
      renderTopology({ forceLanes: true });
    } catch (e) {
      toast(e.message, "err");
    } finally {
      btn.disabled = state.readOnly;
    }
  };

  $("btnPauseIdle").onclick = async () => {
    if (state.readOnly) return;
    const btn = $("btnPauseIdle");
    btn.disabled = true;
    try {
      const res = await api("/api/action", { method: "POST", body: JSON.stringify({ action: "pause_all" }) });
      const msg = res.message || "Paused idle cloud VMs";
      const hasSkippedBusy = Array.isArray(res.skipped_busy) && res.skipped_busy.length > 0;
      toast(msg, hasSkippedBusy ? "warn" : "ok");
      await loadFleet();
    } catch (e) {
      toast(e.message, "err");
    } finally {
      btn.disabled = state.readOnly;
    }
  };

  // Custom route simulator controls
  $("simCustomBrowser").onchange = () => {
    state.customSim.browser = $("simCustomBrowser").checked;
    refreshCustomSimulation();
  };
  $("simCustomDocker").onchange = () => {
    state.customSim.docker = $("simCustomDocker").checked;
    refreshCustomSimulation();
  };
  $("simCustomTimeout").oninput = () => {
    state.customSim.timeout = Number($("simCustomTimeout").value);
    $("simCustomTimeoutVal").textContent = `${Math.round(state.customSim.timeout / 60)}m`;
    refreshCustomSimulation();
  };
  $("btnSimRunInPg").onclick = () => {
    $("pgBrowser").checked = state.customSim.browser;
    $("pgDocker").checked = state.customSim.docker;
    $("pgTimeout").value = String(state.customSim.timeout);
    setTab("playground");
  };

  // Modal close handlers
  $("modalClose").onclick = closeConnectModal;
  $("connectModal").onclick = (ev) => {
    if (ev.target === $("connectModal")) closeConnectModal();
  };
  $("detailClose").onclick = () => unlockBodyForModal($("detailModal"));
  $("detailModal").onclick = (ev) => {
    if (ev.target === $("detailModal")) unlockBodyForModal($("detailModal"));
  };
  $("cmdPalette").onclick = (ev) => {
    if (ev.target === $("cmdPalette")) closeCommandPalette();
  };
  $("cmdPaletteInput").oninput = () => {
    state.paletteIdx = 0;
    renderPaletteList();
  };
  $("cmdPaletteInput").onkeydown = (ev) => {
    const items = $("cmdPaletteList")._items || [];
    if (ev.key === "ArrowDown") {
      ev.preventDefault();
      state.paletteIdx = Math.min(items.length - 1, state.paletteIdx + 1);
      renderPaletteList();
    } else if (ev.key === "ArrowUp") {
      ev.preventDefault();
      state.paletteIdx = Math.max(0, state.paletteIdx - 1);
      renderPaletteList();
    } else if (ev.key === "Enter" && items[state.paletteIdx]) {
      ev.preventDefault();
      const chosen = items[state.paletteIdx];
      closeCommandPalette();
      chosen.run();
    }
  };

  // Providers controls
  $("catalogViewToggle").querySelectorAll("button").forEach((b) => {
    b.onclick = () => {
      state.catalogView = b.dataset.view;
      $("catalogViewToggle").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      renderCatalog();
    };
  });

  $("starterStacks").querySelectorAll("[data-stack]").forEach((b) => {
    b.onclick = () => {
      state.providerStack = state.providerStack === b.dataset.stack ? null : b.dataset.stack;
      renderCatalog();
    };
  });

  $("providerCapPills").querySelectorAll("button").forEach((b) => {
    b.onclick = () => {
      state.providerCap = b.dataset.cap;
      $("providerCapPills").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      renderCatalog();
    };
  });

  $("providerFilterPills").querySelectorAll("button").forEach((b) => {
    b.onclick = () => {
      state.providerCat = b.dataset.cat;
      state.providerStack = null;
      $("providerFilterPills").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      renderCatalog();
    };
  });

  $("providerSearch").oninput = (ev) => {
    state.providerQuery = ev.target.value;
    renderCatalog();
  };

  // Agent hooks controls
  $("masterHooksSwitch").onchange = async () => {
    const enabled = $("masterHooksSwitch").checked;
    if (state.readOnly) {
      $("masterHooksSwitch").checked = !enabled;
      return;
    }
    try {
      await api("/api/settings", { method: "PATCH", body: JSON.stringify({ auto_offload_hooks: enabled }) });
      $("masterHooksLabel").textContent = enabled ? "Auto-offload active" : "Auto-offload paused";
      toast(enabled ? "Global auto-offload hooks resumed" : "Global auto-offload hooks paused");
      runHookSim();
    } catch (e) {
      toast(e.message, "err");
      $("masterHooksSwitch").checked = !enabled;
    }
  };

  $("btnInstallDetected").onclick = async () => {
    if (state.readOnly) return;
    const targets = state.hooks.filter((h) => h.detected && !h.installed);
    if (!targets.length) {
      toast("All detected agents already have hooks installed");
      return;
    }
    let succeeded = 0;
    const failed = [];
    for (const h of targets) {
      try {
        await api("/api/hooks/toggle", { method: "POST", body: JSON.stringify({ harness: h.id, enable: true }) });
        succeeded += 1;
      } catch (e) {
        failed.push(`${h.name || h.id}: ${e.message}`);
      }
    }
    if (failed.length && !succeeded) {
      toast(`Failed to install hooks (${failed.length}/${targets.length}): ${failed[0]}`, "err");
    } else if (failed.length) {
      toast(`Installed ${succeeded} hook(s); ${failed.length} failed (${failed[0]})`, "err");
    } else {
      toast(`Installed hooks for ${succeeded} detected agent(s)`);
    }
    await loadHooks();
  };

  $("btnSaveRules").onclick = async () => {
    if (state.readOnly) return;
    try {
      await api("/api/settings", {
        method: "PATCH",
        body: JSON.stringify({
          custom_offload_patterns: $("rulesOffload").value,
          custom_local_patterns: $("rulesLocal").value,
        }),
      });
      toast("Saved custom classification rules");
      runHookSim();
    } catch (e) {
      toast(e.message, "err");
    }
  };

  $("btnHookSim").onclick = runHookSim;
  $("hookSimInput").onkeydown = (e) => {
    if (e.key === "Enter") runHookSim();
  };
  $("hookSimPresets").querySelectorAll("button").forEach((b) => {
    b.onclick = () => {
      $("hookSimInput").value = b.dataset.cmd;
      runHookSim();
    };
  });

  // Playground controls
  $("btnPgRun").onclick = runPlayground;
  $("btnPgCancel").onclick = async () => {
    state.activeRunCancelled = true;
    if (state.activeRunId) {
      try {
        await api("/api/run/cancel", { method: "POST", body: JSON.stringify({ run_id: state.activeRunId }) });
      } catch {}
    }
    if (state.activeRunController) state.activeRunController.abort();
  };
  $("btnPgAdvToggle").onclick = () => {
    const adv = $("pgAdvanced");
    adv.hidden = !adv.hidden;
    $("btnPgAdvToggle").setAttribute("aria-expanded", adv.hidden ? "false" : "true");
    $("btnPgAdvToggle").textContent = adv.hidden ? "Advanced options" : "Hide advanced";
  };
  $("btnCopyPgCli").onclick = () => copyText(buildPgCliSnippet(), "Copied boxlane CLI command");

  ["pgLane", "pgTimeout", "pgBrowser", "pgDocker"].forEach((id) => {
    $(id).addEventListener("change", updatePgRoutePreview);
  });
  $("pgCmd").addEventListener("input", () => schedulePgRoutePreview(150));
  $("pgCmd").onkeydown = (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
      e.preventDefault();
      runPlayground();
    } else if (e.key === "ArrowUp" && state.pgSessionRuns.length) {
      e.preventDefault();
      state.pgHistoryIdx = Math.min(state.pgSessionRuns.length - 1, state.pgHistoryIdx + 1);
      $("pgCmd").value = state.pgSessionRuns[state.pgHistoryIdx].cmd;
    } else if (e.key === "ArrowDown" && state.pgHistoryIdx >= 0) {
      e.preventDefault();
      state.pgHistoryIdx -= 1;
      $("pgCmd").value = state.pgHistoryIdx >= 0 ? state.pgSessionRuns[state.pgHistoryIdx].cmd : "";
    }
  };
  document.querySelectorAll("[data-pg]").forEach((b) => {
    b.onclick = () => {
      $("pgCmd").value = b.dataset.pg;
      $("pgCmd").focus();
      updatePgRoutePreview();
    };
  });

  // History controls
  $("historyRangePills").querySelectorAll("button").forEach((b) => {
    b.onclick = () => {
      state.historyRange = Number(b.dataset.range);
      $("historyRangePills").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      loadHistory();
    };
  });
  $("btnExportCsv").onclick = exportHistoryCsv;

  let histSearchTimer = null;
  $("histSearch").oninput = () => {
    state.histFilters.q = $("histSearch").value.trim();
    clearTimeout(histSearchTimer);
    histSearchTimer = setTimeout(loadHistory, 180);
  };
  $("histLaneFilter").onchange = () => {
    state.histFilters.lane = $("histLaneFilter").value;
    loadHistory();
  };
  $("histStatusFilter").onchange = () => {
    state.histFilters.status = $("histStatusFilter").value;
    loadHistory();
  };
  $("histWorkloadFilter").onchange = () => {
    state.histFilters.workload = $("histWorkloadFilter").value;
    loadHistory();
  };

  // Remote auth login form
  $("authForm").onsubmit = async (ev) => {
    ev.preventDefault();
    const errEl = $("authErr");
    errEl.hidden = true;
    try {
      await api("/api/auth/login", { method: "POST", body: JSON.stringify({ token: $("authTokenInput").value }) });
      applyModeFlags({ authenticated: true });
      hideAuthGate();
      bootData();
    } catch (e) {
      errEl.textContent = e.message;
      errEl.hidden = false;
    }
  };

  // Global keyboard ergonomics (Tab focus trap, Cmd/Ctrl+K, Esc, /, T)
  document.addEventListener("keydown", (e) => {
    if (e.key === "Tab") {
      const modal = getActiveModal();
      if (modal) {
        const focusables = getModalFocusable(modal);
        if (!focusables.length) {
          e.preventDefault();
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement;
        if (!modal.contains(active)) {
          e.preventDefault();
          (e.shiftKey ? last : first).focus();
          return;
        }
        if (e.shiftKey && active === first) {
          e.preventDefault();
          last.focus();
          return;
        }
        if (!e.shiftKey && active === last) {
          e.preventDefault();
          first.focus();
          return;
        }
      }
      return;
    }
    if (!$("authGate").hidden) return;
    const inField = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName);
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if ($("cmdPalette").hidden) openCommandPalette("");
      else closeCommandPalette();
      return;
    }
    if (e.key === "Escape") {
      if (!$("cmdPalette").hidden) closeCommandPalette();
      else if (!$("connectModal").hidden) closeConnectModal();
      else if (!$("detailModal").hidden) unlockBodyForModal($("detailModal"));
      else if (document.activeElement === $("providerSearch") && state.providerQuery) {
        $("providerSearch").value = "";
        state.providerQuery = "";
        renderCatalog();
      }
      return;
    }
    if (inField) return;
    if (e.key === "/" && state.tab === "providers") {
      e.preventDefault();
      $("providerSearch").focus();
    } else if (e.key === "/" && state.tab === "topology" && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      $("orbitSearch").focus();
    } else if (e.key.toLowerCase() === "t" && !e.metaKey && !e.ctrlKey && !e.altKey) {
      applyTheme(state.theme === "dark" ? "light" : "dark");
    }
  });

  // Live 1-second stopwatch ticker for running jobs
  setInterval(() => {
    const nowSec = Date.now() / 1000;
    document.querySelectorAll(".job-elapsed[data-started]").forEach((el) => {
      const started = Number(el.dataset.started);
      if (started > 0) el.textContent = formatDuration(Math.max(0, Math.floor(nowSec - started)));
    });
  }, 1000);

  // Keep conduits and nav indicator locked cleanly to geometry
  if (typeof ResizeObserver !== "undefined") {
    const ro = new ResizeObserver(() => {
      if (state.tab === "topology") requestAnimationFrame(drawConduits);
      requestAnimationFrame(updateNavIndicator);
    });
    if ($("topologyStage")) ro.observe($("topologyStage"));
    if ($("navTabs")) ro.observe($("navTabs"));
  }
  window.addEventListener("resize", () => {
    requestAnimationFrame(drawConduits);
    requestAnimationFrame(updateNavIndicator);
  });
  let scrollRaf = 0;
  window.addEventListener(
    "scroll",
    () => {
      if (state.tab !== "topology" || scrollRaf) return;
      scrollRaf = requestAnimationFrame(() => {
        scrollRaf = 0;
        drawConduits();
      });
    },
    { passive: true }
  );
  window.addEventListener("hashchange", () => {
    const h = (location.hash || "").replace(/^#/, "");
    if (VALID_TABS.has(h) && h !== state.tab) setTab(h, { updateHash: false });
  });
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => {
      updateNavIndicator();
      drawConduits();
    });
  }

  // OS-aware shortcut label
  if (navigator.platform && /Mac/i.test(navigator.platform) && $("pgShortcutKey")) {
    $("pgShortcutKey").textContent = "Cmd";
  }

  async function bootData() {
    const initialHash = (location.hash || "").replace(/^#/, "");
    setTab(VALID_TABS.has(initialHash) ? initialHash : "dispatch", { updateHash: false });

    await Promise.all([loadFleet(), loadPreflight(), loadHooks()]);
    runHookSim();
    startSSE();

    // Visibility-aware fallback refresh when SSE isn't connected
    if (!state.fallbackTimerId) {
      state.fallbackTimerId = setInterval(() => {
        if (!document.hidden && !state.sse && $("authGate").hidden) {
          loadFleet({ silent: true });
        }
      }, 6000);
    }
  }

  async function init() {
    applyTheme(state.theme);
    try {
      const h = await fetch("/api/health").then((r) => r.json());
      if (h.version && $("brandVer")) $("brandVer").textContent = `v${h.version}`;
      if (h.demo) $("demoBanner").hidden = false;
      applyModeFlags({
        readOnly: h.read_only,
        authRequired: h.auth_required,
        authenticated: h.authenticated,
      });
      if (h.auth_required && !h.authenticated) {
        showAuthGate();
        return;
      }
    } catch {}
    bootData();
  }

  function navigateFromDispatch(tab) {
    setTab(tab);
    const heading = $(`tab-${tab}`).querySelector("h1");
    if (heading) {
      heading.tabIndex = -1;
      heading.focus({ preventScroll: true });
    }
    window.scrollTo(0, 0);
  }

  // Reuse the existing authenticated API and drawer focus/escape behavior.
  const runwayIcon = d => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d}"/></svg>`;
  const orbit = window.createFleetOrbit({
    $, esc, openJob: openMobileJobSheet, openLane: openMobileInspectorSheet,
    showProviders: () => navigateFromDispatch("providers"),
  });
  const runway = window.createRunway({
    $, esc, providerIcon, jobIcon: harnessIcon, duration: formatDuration, api,
    icons: {
      terminal: runwayIcon("m3 6 6 6-6 6M12 18h8"),
      pulse: runwayIcon("M3 12h3l3-6 4 12 3-6h5"),
      done: runwayIcon("M12 2.5a9.5 9.5 0 1 1 0 19 9.5 9.5 0 1 1 0-19M8 12l3 3 5-6"),
      warn: runwayIcon("M12 3 2 20h20L12 3ZM12 9v4m0 3v.25"),
      pending: runwayIcon("M12 3a9 9 0 1 1 0 18 9 9 0 1 1 0-18"),
      clock: ICONS.clock, pause: ICONS.pause, play: ICONS.play,
    },
    navigate: navigateFromDispatch, openJob: openMobileJobSheet, openEvent: openHistoryDetail, openLane: openMobileInspectorSheet,
    openDrawer(title, subtitle, html) {
      $("detailTitle").textContent = title;
      $("detailSub").textContent = subtitle;
      $("detailBody").innerHTML = html;
      lockBodyForModal($("detailModal"));
      return $("detailBody");
    },
    showTopologySimulation(config) {
      unlockBodyForModal($("detailModal"));
      state.scenario = "custom";
      Object.assign(state.customSim, config, { result: null });
      $("simCustomBrowser").checked = config.browser;
      $("simCustomDocker").checked = config.docker;
      $("simCustomTimeout").value = String(config.timeout);
      $("simCustomTimeoutVal").textContent = `${config.timeout / 60}m`;
      navigateFromDispatch("topology");
      renderTopology({ forceLanes: true });
      refreshCustomSimulation();
      orbit.showRouting();
    },
  });
  init();
})();
