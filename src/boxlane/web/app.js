(() => {
  "use strict";

  const state = {
    fleet: null,
    hooks: [],
    history: null,
    tab: "topology",
    scenario: "job",
    selectedLaneId: null,
    providerCat: "all",
    providerQuery: "",
    historyRange: 21600,
    confirmDeleteLaneId: null,
    hookSimSeq: 0,
  };

  const SCENARIOS = [
    ["job", "Unit · Build"],
    ["browser", "Browser"],
    ["docker", "Docker"],
    ["long", "12m Long"],
    ["xlong", "17m X-Long"],
  ];

  const CATEGORY_LABELS = {
    "cloud-vm": "Cloud VM",
    sandbox: "Sandbox",
    serverless: "Serverless",
    ssh: "SSH / BYO",
    local: "Local",
  };

  // Bespoke 24x24 geometric SVG emblems for all 10 providers (uniform 1.5px stroke)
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

  // Bespoke SVG marks for the 4 supported AI coding agents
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
  };

  // Uniform 1.5px micro-icons (zero emojis anywhere in the app)
  const ICONS = {
    browser: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="2" y="2.75" width="12" height="10.5" rx="1.75" stroke="currentColor" stroke-width="1.35"/><path d="M2 5.75h12" stroke="currentColor" stroke-width="1.35"/></svg>`,
    docker: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="2.25" y="7.25" width="11.5" height="6" rx="1.25" stroke="currentColor" stroke-width="1.35"/><path d="M4.75 7.25V4.5h3v2.75M8.25 7.25V4.5h3v2.75" stroke="currentColor" stroke-width="1.35"/></svg>`,
    clock: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><circle cx="8" cy="8" r="5.5" stroke="currentColor" stroke-width="1.35"/><path d="M8 5.25V8l2 1.25" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    pause: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="4.25" y="3.5" width="2.5" height="9" rx="0.75" stroke="currentColor" stroke-width="1.35"/><rect x="9.25" y="3.5" width="2.5" height="9" rx="0.75" stroke="currentColor" stroke-width="1.35"/></svg>`,
    bolt: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8.75 2.25L4 8.75h4L7.25 13.75L12 7.25H8l.75-5z" stroke="currentColor" stroke-width="1.35" stroke-linejoin="round"/></svg>`,
    arrowUpRight: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M5.25 4.25h6.5v6.5M11.5 4.5l-7 7" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    chevUp: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M4.25 10L8 6.25L11.75 10" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    chevDown: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M4.25 6L8 9.75L11.75 6" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    test: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M2.5 8h2.25l1.5-3.5L9 11.5l1.75-3.5H13.5" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    reset: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M13 8a5 5 0 1 1-1.35-3.4" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/><path d="M13 3.25v2.25h-2.25" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
    prune: `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M3 4.5h10M6 4.5V3.25h4V4.5M5 4.5l.5 8.25h5L11 4.5" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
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

  function providerIcon(kind) {
    return PROVIDER_ICONS[kind] || PROVIDER_ICONS.ssh;
  }

  function harnessIcon(id) {
    return HARNESS_ICONS[id] || HARNESS_ICONS.codex;
  }

  function dotClass(st) {
    if (st === "ready") return "dot-ok";
    if (st === "busy") return "dot-busy";
    if (st === "capped" || st === "degraded") return "dot-warn";
    return "dot-muted";
  }

  function toast(msg, kind = "ok") {
    const stack = $("toastStack");
    if (!stack) return;
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.title = "Click to dismiss";
    el.innerHTML = `<span class="status-dot ${kind === "err" ? "dot-danger" : "dot-ok"}"></span><span>${esc(msg)}</span>`;
    el.onclick = () => el.remove();
    stack.appendChild(el);
    while (stack.children.length > 3) {
      stack.firstElementChild.remove();
    }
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
      toast("Clipboard unavailable in this context", "err");
    }
  }

  async function api(path, opts = {}) {
    const headers = { ...(opts.headers || {}) };
    if (opts.method && opts.method !== "GET") {
      headers["X-Boxlane-CSRF"] = "1";
      headers["Content-Type"] = "application/json";
    }
    const res = await fetch(path, { ...opts, headers });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || data.message || `HTTP ${res.status}`);
    return data;
  }

  // ---------- SLIDING NAV INDICATOR ----------
  function updateNavIndicator() {
    const nav = $("navTabs");
    const ind = $("navIndicator");
    if (!nav || !ind) return;
    const active = nav.querySelector(".tab.active");
    if (!active) return;
    ind.style.width = `${active.offsetWidth}px`;
    ind.style.transform = `translate3d(${active.offsetLeft}px, 0, 0)`;
    ind.style.opacity = "1";
  }

  // ---------- TABS ----------
  function setTab(name) {
    state.tab = name;
    document.querySelectorAll(".tab").forEach((b) => {
      const isAct = b.dataset.tab === name;
      b.classList.toggle("active", isAct);
      b.setAttribute("aria-selected", isAct ? "true" : "false");
    });
    document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${name}`));
    requestAnimationFrame(updateNavIndicator);
    if (name === "hooks") loadHooks();
    if (name === "history") loadHistory();
    if (name === "topology") requestAnimationFrame(() => requestAnimationFrame(drawConduits));
  }

  // ---------- LOADERS ----------
  async function loadFleet({ silent = false } = {}) {
    try {
      state.fleet = await api("/api/fleet");
      renderTopbar();
      renderTopology({ preserveInspectorFocus: silent });
      renderCatalog();
      renderPlaygroundLanes();
    } catch (e) {
      if (!silent) toast(`Failed to load fleet: ${e.message}`, "err");
    }
  }

  async function loadHooks() {
    try {
      const res = await api("/api/hooks");
      state.hooks = res.harnesses || [];
      $("pillHooks").textContent = String(state.hooks.filter((h) => h.installed).length);
      renderHooks();
      requestAnimationFrame(updateNavIndicator);
    } catch (e) {
      toast(`Failed to load hooks: ${e.message}`, "err");
    }
  }

  async function loadHistory() {
    try {
      state.history = await api(`/api/history?range=${state.historyRange}&limit=100`);
      renderHistory();
    } catch (e) {
      toast(`Failed to load history: ${e.message}`, "err");
    }
  }

  // ---------- RENDER TOPBAR ----------
  function renderTopbar() {
    const f = state.fleet;
    if (!f) return;
    const h = f.host;
    $("hostText").textContent = `${h.hostname} · ${h.cores}c · ${h.load[0]} load · ${h.mem_available_gib}G free`;
    $("pillLanes").textContent = String(f.lanes.length);
    if (f.catalog) $("pillProviders").textContent = String(f.catalog.length);
    requestAnimationFrame(updateNavIndicator);
  }

  // ---------- RENDER TOPOLOGY ----------
  function renderTopology({ preserveInspectorFocus = false } = {}) {
    const f = state.fleet;
    if (!f) return;
    const lanes = f.lanes;
    const readyCount = lanes.filter((l) => l.state === "ready" || l.state === "busy").length;
    const totalJobSlots = lanes.filter((l) => l.enabled && l.configured).reduce((a, l) => a + l.slots.job_total, 0);
    const busyJobSlots = lanes.reduce((a, l) => a + l.slots.job_busy, 0);
    const activeCount = f.active_jobs.length;

    $("kpiRow").innerHTML = `
      <div class="metric-cell">
        <span class="metric-label">Configured lanes</span>
        <div class="metric-value-row">
          <span class="metric-val">${readyCount}</span>
          <span class="metric-unit">/ ${lanes.length}</span>
        </div>
        <span class="metric-sub">Ready or active in cascade</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">Active jobs</span>
        <div class="metric-value-row">
          <span class="metric-val">${activeCount}</span>
        </div>
        <span class="metric-sub">${busyJobSlots} of ${totalJobSlots} job slots in use</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">Host load (1m)</span>
        <div class="metric-value-row">
          <span class="metric-val">${esc(f.host.load[0])}</span>
        </div>
        <span class="metric-sub">${esc(f.host.cores)} CPU cores · ${esc(f.host.os)}/${esc(f.host.arch)}</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">Host free memory</span>
        <div class="metric-value-row">
          <span class="metric-val">${esc(f.host.mem_available_gib)}</span>
          <span class="metric-unit">GiB</span>
        </div>
        <span class="metric-sub">${f.host.mem_total_gib ? `${esc(f.host.mem_total_gib)} GiB total` : "Available host RAM"}</span>
      </div>
    `;

    $("hubActive").textContent = `${activeCount} active job${activeCount === 1 ? "" : "s"}`;
    const hubDot = $("hubActiveDot");
    const hubPill = $("hubStatusPill");
    if (hubDot) hubDot.className = `status-dot ${activeCount > 0 ? "dot-busy" : "dot-ok"}`;
    if (hubPill) hubPill.textContent = activeCount > 0 ? "Routing" : "Ready";

    // Route simulator segmented pills
    $("scenarioPills").innerHTML = SCENARIOS.map(
      ([k, lbl]) => `<button class="seg-btn ${state.scenario === k ? "active" : ""}" data-scen="${k}">${esc(lbl)}</button>`
    ).join("");
    $("scenarioPills").querySelectorAll("button").forEach((b) => {
      b.onclick = () => {
        state.scenario = b.dataset.scen;
        renderTopology();
      };
    });

    const scen = f.scenarios[state.scenario] || { selected_lane: null, skipped: [] };
    const skipMap = {};
    (scen.skipped || []).forEach((s) => {
      skipMap[s.lane_id] = s.reason;
    });

    const readout = $("scenarioSummary");
    readout.classList.toggle("is-none", !scen.selected_lane);
    if (scen.selected_lane) {
      readout.innerHTML = `
        <span class="status-dot dot-ok"></span>
        <span>${esc(state.scenario)}</span>
        <span style="opacity:.45">-></span>
        <span class="route-target">#${scen.selected_stage} ${esc(scen.selected_lane)}</span>
        <span>(${esc(scen.provider)})</span>
      `;
    } else {
      readout.innerHTML = `
        <span class="status-dot dot-warn"></span>
        <span class="route-target">No lane available for ${esc(state.scenario)}</span>
      `;
    }

    // Prioritized lane modules
    const grid = $("lanesGrid");
    grid.innerHTML = lanes
      .map((l, idx) => {
        const isHit = scen.selected_lane === l.id;
        const skipReason = skipMap[l.id];
        const cls = [
          "lane-card",
          state.selectedLaneId === l.id ? "selected" : "",
          isHit ? "route-hit" : "",
          skipReason ? "route-skip" : "",
          !l.enabled ? "is-disabled" : "",
        ]
          .filter(Boolean)
          .join(" ");

        const pct = l.budget && l.budget.pct != null ? Math.min(100, Math.max(0, l.budget.pct)) : null;
        const stageNum = String(l.stage).padStart(2, "0");
        const pipTotal = Math.min(8, Math.max(1, l.slots.job_total));
        const pipFilled = Math.min(pipTotal, l.slots.job_busy);
        const pipsHtml = Array.from({ length: pipTotal }, (_, i) => `<span class="slot-pip ${i < pipFilled ? "filled" : ""}"></span>`).join("");

        return `
          <article class="${cls}" data-lane-id="${esc(l.id)}">
            <div class="lane-main">
              <div class="lane-id-cluster">
                <span class="lane-stage">${stageNum}</span>
                <span class="lane-provider-icon">${providerIcon(l.provider)}</span>
                <div class="lane-titles">
                  <div class="lane-title-line">
                    <span class="status-dot ${dotClass(l.state)}"></span>
                    <span class="lane-name">${esc(l.label)}</span>
                  </div>
                  <div class="lane-sub">${esc(l.id)} · ${esc(l.provider)} · ${esc(l.state)}</div>
                </div>
              </div>

              <div class="lane-right">
                <div class="slot-meter" title="Job and browser slot occupancy">
                  <span class="slot-meter-text">${l.slots.job_busy}/${l.slots.job_total}j · ${l.slots.browser_busy}/${l.slots.browser_total}b</span>
                  <div class="slot-pips">${pipsHtml}</div>
                </div>
                <div class="lane-actions-mini">
                  ${idx > 0 ? `<button class="mini-btn" data-move="up" data-id="${esc(l.id)}" title="Raise priority" aria-label="Move ${esc(l.label)} up">${ICONS.chevUp}</button>` : ""}
                  ${idx < lanes.length - 1 ? `<button class="mini-btn" data-move="down" data-id="${esc(l.id)}" title="Lower priority" aria-label="Move ${esc(l.label)} down">${ICONS.chevDown}</button>` : ""}
                </div>
              </div>
            </div>

            <div class="lane-meta-rail">
              <div class="lane-specs-inline">
                ${l.supports_browser ? `<span class="spec-item has-cap">${ICONS.browser}<span>Browser</span></span>` : ""}
                ${l.supports_docker ? `<span class="spec-item has-cap">${ICONS.docker}<span>Docker</span></span>` : ""}
                <span class="spec-item">${ICONS.clock}<span>&le;${Math.round(l.max_timeout_sec / 60)}m</span></span>
                ${l.budget && l.budget.label ? `<span class="spec-item"><span>${esc(l.budget.label)}</span></span>` : ""}
              </div>
              ${
                isHit
                  ? `<span class="route-badge route-badge-hit">Selected route</span>`
                  : skipReason
                    ? `<span class="route-badge route-badge-skip">Skipped: ${esc(skipReason)}</span>`
                    : ""
              }
            </div>

            ${pct !== null ? `<div class="runway-track"><div class="runway-fill ${pct > 80 ? "warn" : ""}" style="width:${pct}%"></div></div>` : ""}
          </article>
        `;
      })
      .join("");

    grid.querySelectorAll(".lane-card").forEach((card) => {
      card.onclick = (ev) => {
        if (ev.target.closest(".mini-btn")) return;
        state.selectedLaneId = card.dataset.laneId;
        state.confirmDeleteLaneId = null;
        renderTopology();
      };
    });

    grid.querySelectorAll(".mini-btn").forEach((btn) => {
      btn.onclick = async (ev) => {
        ev.stopPropagation();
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

    const inspectorFocused = preserveInspectorFocus && $("laneInspector")?.contains(document.activeElement);
    if (!inspectorFocused) {
      renderInspector();
    }
    renderActiveJobs();
    requestAnimationFrame(drawConduits);
  }

  // ---------- OPTICAL SVG BEZIER CONDUITS + TRAVELING LIGHT PULSE ----------
  function drawConduits() {
    const svg = $("conduitSvg");
    const hub = $("dispatchHub");
    const port = $("hubPort");
    const grid = $("lanesGrid");
    if (!svg || !hub || !grid || !state.fleet) return;

    const svgRect = svg.getBoundingClientRect();
    if (!svgRect.width || !svgRect.height) return;

    const anchorRect = port ? port.getBoundingClientRect() : hub.getBoundingClientRect();
    const startX = 0;
    const startY = anchorRect.top + anchorRect.height / 2 - svgRect.top;
    const w = svgRect.width;

    const scen = state.fleet.scenarios[state.scenario] || {};
    const skipSet = new Set((scen.skipped || []).map((s) => s.lane_id));
    const cards = Array.from(grid.querySelectorAll(".lane-card"));
    const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    const backLayers = [];
    const activeLayers = [];
    const portLayers = [];

    cards.forEach((card) => {
      const r = card.getBoundingClientRect();
      const endY = r.top + r.height / 2 - svgRect.top;
      const c1x = (w * 0.54).toFixed(1);
      const c2x = (w * 0.46).toFixed(1);
      const d = `M ${startX} ${startY.toFixed(1)} C ${c1x} ${startY.toFixed(1)}, ${c2x} ${endY.toFixed(1)}, ${w.toFixed(1)} ${endY.toFixed(1)}`;
      const id = card.dataset.laneId;

      if (scen.selected_lane === id) {
        activeLayers.push(`<path class="conduit-halo" d="${d}"/>`);
        activeLayers.push(`<path class="conduit-active" d="${d}"/>`);
        if (!reduceMotion) {
          activeLayers.push(`
            <circle class="conduit-pulse-glow" r="4.5">
              <animateMotion dur="2.2s" repeatCount="indefinite" path="${d}"/>
            </circle>
            <circle class="conduit-pulse" r="2">
              <animateMotion dur="2.2s" repeatCount="indefinite" path="${d}"/>
            </circle>
          `);
        }
        portLayers.push(`<circle class="conduit-port is-active" cx="${w.toFixed(1)}" cy="${endY.toFixed(1)}" r="3.2"/>`);
      } else if (skipSet.has(id)) {
        backLayers.push(`<path class="conduit-skipped" d="${d}"/>`);
        portLayers.push(`<circle class="conduit-port is-skipped" cx="${w.toFixed(1)}" cy="${endY.toFixed(1)}" r="2.6"/>`);
      } else {
        backLayers.push(`<path class="conduit-base" d="${d}"/>`);
        portLayers.push(`<circle class="conduit-port" cx="${w.toFixed(1)}" cy="${endY.toFixed(1)}" r="2.4"/>`);
      }
    });

    svg.innerHTML = backLayers.join("") + activeLayers.join("") + portLayers.join("");
  }

  // ---------- STICKY LANE INSPECTOR ----------
  function renderInspector() {
    const box = $("laneInspector");
    const f = state.fleet;
    if (!f) return;
    const lane = f.lanes.find((l) => l.id === state.selectedLaneId) || f.lanes[0];
    if (!lane) {
      box.innerHTML = `<div class="inspector-empty"><div class="inspector-empty-title">No lanes configured</div><p>Connect a provider from the catalog to build your routing cascade.</p></div>`;
      return;
    }
    state.selectedLaneId = lane.id;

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

    const stateClass = lane.state === "ready" ? "is-ready" : lane.state === "capped" || lane.state === "degraded" ? "is-warn" : "";
    const confirmingDel = state.confirmDeleteLaneId === lane.id;

    box.innerHTML = `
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
        <button class="btn btn-sm" id="inspToggle">${lane.enabled ? "Disable" : "Enable"}</button>
      </div>

      <div class="insp-sec">
        <div class="insp-sec-title">Telemetry &amp; capacity</div>
        <div class="kv"><span class="kv-k">State</span><span class="kv-v ${stateClass}">${esc(lane.state)}</span></div>
        <div class="kv"><span class="kv-k">Hardware</span><span class="kv-v">${esc(lane.specs || "Custom")}</span></div>
        <div class="kv"><span class="kv-k">Max timeout</span><span class="kv-v">${lane.max_timeout_sec}s</span></div>
        <div class="kv"><span class="kv-k">Slots</span><span class="kv-v">${lane.slots.job_busy}/${lane.slots.job_total} job · ${lane.slots.browser_busy}/${lane.slots.browser_total} browser</span></div>
        <div class="kv"><span class="kv-k">Budget</span><span class="kv-v">${esc((lane.budget && lane.budget.label) || "Unmetered")}</span></div>
      </div>

      <div class="insp-sec">
        <div class="insp-sec-title">Credentials &amp; config</div>
        ${credsHtml}
      </div>

      <div class="insp-sec">
        <div class="insp-sec-title">Inline tuning</div>
        <div class="tune-grid">
          <label class="field">
            <span class="field-label">Max timeout (s)</span>
            <input class="input mono" type="number" id="inspTimeout" value="${lane.max_timeout_sec}" min="30" max="7200">
          </label>
          <label class="field">
            <span class="field-label">Job slots</span>
            <input class="input mono" type="number" id="inspSlots" value="${lane.config.job_slots || 2}" min="1" max="32">
          </label>
        </div>
        <button class="btn btn-sm btn-primary" id="inspSaveTune">Save tuning</button>
      </div>

      <div class="insp-sec">
        <div class="insp-sec-title">Operations</div>
        <div class="ops-grid">
          <button class="btn btn-sm" data-act="test">${ICONS.test}<span>Test link</span></button>
          <button class="btn btn-sm" data-act="reset_health">${ICONS.reset}<span>Reset health</span></button>
          ${lane.supports_provision ? `<button class="btn btn-sm" data-act="provision">${ICONS.bolt}<span>Provision</span></button>` : ""}
          ${lane.supports_pause ? `<button class="btn btn-sm" data-act="pause">${ICONS.pause}<span>Pause VM</span></button>` : ""}
          ${lane.supports_prune ? `<button class="btn btn-sm" data-act="prune">${ICONS.prune}<span>Prune cache</span></button>` : ""}
        </div>
        ${
          lane.provider !== "local"
            ? `<div class="ops-danger-row">
                <button class="btn btn-sm btn-danger" id="inspDelete">${confirmingDel ? "Click again to confirm removal" : "Remove lane"}</button>
              </div>`
            : ""
        }
      </div>
    `;

    $("inspToggle").onclick = async () => {
      try {
        await api(`/api/lanes/${encodeURIComponent(lane.id)}`, {
          method: "PATCH",
          body: JSON.stringify({ enabled: !lane.enabled }),
        });
        toast(`${lane.enabled ? "Disabled" : "Enabled"} ${lane.id}`);
        await loadFleet();
      } catch (e) {
        toast(e.message, "err");
      }
    };

    $("inspSaveTune").onclick = async () => {
      try {
        await api(`/api/lanes/${encodeURIComponent(lane.id)}`, {
          method: "PATCH",
          body: JSON.stringify({
            max_timeout_sec: Number($("inspTimeout").value),
            job_slots: Number($("inspSlots").value),
          }),
        });
        toast(`Saved tuning for ${lane.id}`);
        await loadFleet();
      } catch (e) {
        toast(e.message, "err");
      }
    };

    box.querySelectorAll("[data-act]").forEach((btn) => {
      btn.onclick = async () => {
        const act = btn.dataset.act;
        btn.disabled = true;
        try {
          const res = await api("/api/action", {
            method: "POST",
            body: JSON.stringify({ action: act, lane_id: lane.id }),
          });
          toast(res.message || `${act} completed`);
          await loadFleet();
        } catch (e) {
          toast(`${act} failed: ${e.message}`, "err");
        } finally {
          btn.disabled = false;
        }
      };
    });

    const delBtn = $("inspDelete");
    if (delBtn) {
      delBtn.onclick = async () => {
        if (state.confirmDeleteLaneId !== lane.id) {
          state.confirmDeleteLaneId = lane.id;
          renderInspector();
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
          state.confirmDeleteLaneId = null;
          toast(`Removed lane ${lane.id}`);
          await loadFleet();
        } catch (e) {
          toast(e.message, "err");
        }
      };
    }
  }

  // ---------- ACTIVE JOBS STRIP ----------
  function renderActiveJobs() {
    const jobs = (state.fleet && state.fleet.active_jobs) || [];
    $("activeJobsCount").textContent = `${jobs.length} running`;
    if (!jobs.length) {
      $("activeJobsList").innerHTML = `
        <div class="empty-strip">
          <span>No commands executing across your fleet right now.</span>
          <span class="empty-strip-cmd">
            <span>boxlane run -- pytest -q</span>
            <button class="mini-btn" id="btnCopyCli" title="Copy CLI command" aria-label="Copy CLI command">${ICONS.copy}</button>
          </span>
        </div>
      `;
      const copyBtn = $("btnCopyCli");
      if (copyBtn) copyBtn.onclick = () => copyText("boxlane run -- pytest -q", "Copied CLI snippet");
      return;
    }

    $("activeJobsList").innerHTML = jobs
      .map(
        (j) => `
        <div class="job-row">
          <div>
            <div class="job-row-meta">
              <span class="status-dot dot-busy"></span>
              <strong>${esc(j.lane_id)}</strong>
              <span class="meta-mono">(${esc(j.instance)} · ${esc(j.kind)} #${esc(j.slot)} · PID ${esc(j.pid)})</span>
            </div>
            <div class="job-row-cmd">${esc(j.cmd || "")}</div>
          </div>
          <button class="btn btn-sm btn-danger" data-kill="${esc(j.slot_id)}">${ICONS.stop}<span>Stop</span></button>
        </div>`
      )
      .join("");

    $("activeJobsList").querySelectorAll("[data-kill]").forEach((b) => {
      b.onclick = async () => {
        try {
          const res = await api("/api/action", {
            method: "POST",
            body: JSON.stringify({ action: "kill_slot", slot_id: b.dataset.kill }),
          });
          toast(res.message);
          await loadFleet();
        } catch (e) {
          toast(e.message, "err");
        }
      };
    });
  }

  // ---------- VIEW 2: PROVIDERS STUDIO ----------
  function renderCatalog() {
    const f = state.fleet;
    if (!f) return;

    const connectedByKind = {};
    f.lanes.forEach((l) => {
      connectedByKind[l.provider] = (connectedByKind[l.provider] || 0) + 1;
    });

    const q = state.providerQuery.trim().toLowerCase();
    const list = (f.catalog || []).filter((p) => {
      if (state.providerCat !== "all" && p.category !== state.providerCat) return false;
      if (!q) return true;
      const hay = [
        p.kind,
        p.name,
        p.category,
        p.tagline,
        p.specs,
        p.pricing,
        p.supports_docker ? "docker" : "",
        p.supports_browser ? "browser playwright" : "unit",
        p.supports_pause ? "pause hibernate" : "",
        p.supports_provision ? "provision" : "",
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });

    if (!list.length) {
      $("catalogGrid").innerHTML = `
        <div class="catalog-empty">
          <div style="color:var(--ink);font-weight:500;margin-bottom:4px;">No providers match "${esc(state.providerQuery)}"</div>
          <div>Try clearing your search or switching category tabs.</div>
        </div>`;
      return;
    }

    $("catalogGrid").innerHTML = list
      .map((p) => {
        const cnt = connectedByKind[p.kind] || 0;
        const catLabel = CATEGORY_LABELS[p.category] || p.category;
        return `
        <article class="cat-card ${cnt ? "is-connected" : ""}">
          <div class="cat-top">
            <div class="cat-brand">
              <div class="provider-emblem">${providerIcon(p.kind)}</div>
              <div class="cat-identity">
                <div class="cat-name-row">
                  <span class="cat-name">${esc(p.name)}</span>
                  <span class="cat-kind-label">${esc(catLabel)}</span>
                  ${cnt ? `<span class="cat-connected-pill"><span class="status-dot dot-ok"></span>${cnt} lane${cnt > 1 ? "s" : ""}</span>` : ""}
                </div>
                <div class="cat-specs" title="${esc(p.specs)}">${esc(p.specs)}</div>
              </div>
            </div>
            <button class="cat-connect-btn" data-connect="${esc(p.kind)}">
              <span>${cnt ? "Add lane" : "Connect"}</span>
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
            <span class="cat-pricing">${esc(p.pricing)}</span>
          </div>
        </article>`;
      })
      .join("");

    $("catalogGrid").querySelectorAll("[data-connect]").forEach((btn) => {
      btn.onclick = () => openConnectModal(btn.dataset.connect);
    });
  }

  function closeConnectModal() {
    $("connectModal").hidden = true;
  }

  function openConnectModal(kind) {
    const catalog = (state.fleet && state.fleet.catalog) || [];
    const meta = catalog.find((p) => p.kind === kind) || catalog[0];
    if (!meta) return;

    $("modalIcon").innerHTML = providerIcon(meta.kind);
    $("modalTitle").textContent = `Connect ${meta.name}`;
    $("modalSub").textContent = meta.specs;
    const form = $("connectForm");

    const authHtml = (meta.auth_fields || [])
      .map((af) => {
        const isSecret = af.kind === "secret";
        const inputEl = `<input class="input mono" type="${isSecret ? "password" : "text"}"
               name="cred_${esc(af.key)}" placeholder="${esc(af.placeholder || "")}" ${af.required ? "required" : ""} autocomplete="off">`;
        return `
        <label class="field">
          <span class="field-label">${esc(af.label)}${af.required ? " *" : ""}</span>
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
        const defVal = Array.isArray(cf.default) ? cf.default.join(", ") : cf.default ?? "";
        if (cf.kind === "boolean") {
          return `
            <label class="switch-label">
              <input type="checkbox" class="switch-input" name="cfg_${esc(cf.key)}" ${cf.default ? "checked" : ""}>
              <span class="switch-track" aria-hidden="true"></span>
              <span>${esc(cf.label)}</span>
            </label>`;
        }
        return `
        <label class="field">
          <span class="field-label">${esc(cf.label)}</span>
          <input class="input mono" type="${cf.kind === "number" ? "number" : "text"}"
                 name="cfg_${esc(cf.key)}" value="${esc(defVal)}">
        </label>`;
      })
      .join("");

    form.innerHTML = `
      <div class="drawer-body">
        <div class="drawer-callout">
          ${ICONS.lock}
          <div>Credentials are stored strictly on this machine with <code>chmod 600</code> permissions and are redacted in every API response.</div>
        </div>

        <div class="drawer-section">
          <div class="drawer-sec-title">Lane identity</div>
          <div class="drawer-row-2">
            <label class="field">
              <span class="field-label">Lane ID</span>
              <input class="input mono" type="text" name="lane_id" value="${esc(meta.default_lane.id || meta.kind)}" required>
            </label>
            <label class="field">
              <span class="field-label">Display label</span>
              <input class="input" type="text" name="lane_label" value="${esc(meta.name)}" required>
            </label>
          </div>
        </div>

        ${
          authHtml
            ? `<div class="drawer-section">
                <div class="drawer-sec-title">Authentication</div>
                ${authHtml}
              </div>`
            : ""
        }

        ${
          cfgHtml
            ? `<div class="drawer-section">
                <div class="drawer-sec-title">Limits &amp; routing settings</div>
                ${cfgHtml}
              </div>`
            : ""
        }
      </div>

      <div class="drawer-foot">
        ${meta.docs_url ? `<a class="btn-link" href="${esc(meta.docs_url)}" target="_blank" rel="noopener noreferrer"><span>Provider docs</span>${ICONS.arrowUpRight}</a>` : `<span></span>`}
        <div class="drawer-foot-actions">
          <button type="button" class="btn btn-ghost" id="btnCancelModal">Cancel</button>
          <button type="submit" class="btn btn-primary">Save &amp; add lane</button>
        </div>
      </div>
    `;

    form.querySelectorAll("[data-reveal]").forEach((btn) => {
      btn.onclick = () => {
        const inp = btn.parentElement.querySelector("input");
        if (!inp) return;
        inp.type = inp.type === "password" ? "text" : "password";
      };
    });

    $("btnCancelModal").onclick = closeConnectModal;
    form.onsubmit = async (ev) => {
      ev.preventDefault();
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

      try {
        const res = await api("/api/lanes", {
          method: "POST",
          body: JSON.stringify({ provider: meta.kind, config: cfg, credentials }),
        });
        closeConnectModal();
        state.selectedLaneId = res.lane.id;
        toast(`Connected ${meta.name} as lane "${res.lane.id}"`);
        setTab("topology");
        await loadFleet();
      } catch (e) {
        toast(e.message, "err");
      }
    };

    $("connectModal").hidden = false;
    const firstInput = form.querySelector('input[name="lane_id"]');
    if (firstInput) firstInput.focus();
  }

  // ---------- VIEW 3: AGENT HOOKS ----------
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
            <span class="status-dot ${h.installed ? "dot-ok" : h.detected ? "dot-warn" : "dot-muted"}"></span>
            <span>${h.installed ? "Installed" : h.detected ? "Detected" : "Not detected"}</span>
          </span>
        </div>
        <div class="hook-foot">
          <span class="hook-scope">PreToolUse shell interception</span>
          <button class="btn btn-sm ${h.installed ? "btn-danger" : ""}" data-hook="${esc(h.id)}" data-enable="${h.installed ? "0" : "1"}">
            ${h.installed ? "Uninstall" : "Install hook"}
          </button>
        </div>
      </article>`
      )
      .join("");

    $("hooksGrid").querySelectorAll("[data-hook]").forEach((btn) => {
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          const res = await api("/api/hooks/toggle", {
            method: "POST",
            body: JSON.stringify({ harness: btn.dataset.hook, enable: btn.dataset.enable === "1" }),
          });
          toast(res.message);
          state.hooks = res.harnesses || [];
          $("pillHooks").textContent = String(state.hooks.filter((h) => h.installed).length);
          renderHooks();
          requestAnimationFrame(updateNavIndicator);
        } catch (e) {
          toast(e.message, "err");
        } finally {
          btn.disabled = false;
        }
      };
    });
  }

  async function runHookSim() {
    const cmd = $("hookSimInput").value.trim();
    if (!cmd) return;
    const seq = ++state.hookSimSeq;
    try {
      const res = await api(`/api/hooks/preview?cmd=${encodeURIComponent(cmd)}`);
      if (seq !== state.hookSimSeq) return;
      const out = $("hookSimOutput");
      let badgeCls = "passthrough";
      let badgeTxt = "PASSTHROUGH";
      let explain = "Runs directly on local host without interception";
      if (res.action !== "passthrough") {
        if (res.mode === "offload") {
          badgeCls = "offload";
          badgeTxt = "AUTO-OFFLOAD";
          explain = "Heavy workload routed automatically through Boxlane fleet";
        } else {
          badgeCls = "local";
          badgeTxt = `LOCAL GATE (${res.mode})`;
          explain = "Bounded to local concurrency slot to protect host resources";
        }
      }
      out.innerHTML = `
        <div class="sim-head">
          <div class="sim-head-left">
            <span class="sim-decision ${badgeCls}">${esc(badgeTxt)}</span>
            <span class="sim-explain">${esc(explain)}</span>
          </div>
          <button class="btn btn-sm btn-ghost" id="btnCopySim">${ICONS.copy}<span>Copy</span></button>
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
      `;
      const copyBtn = $("btnCopySim");
      if (copyBtn) copyBtn.onclick = () => copyText(res.rewritten, "Copied rewritten command");
    } catch (e) {
      toast(e.message, "err");
    }
  }

  // ---------- VIEW 4: RUN PLAYGROUND ----------
  function renderPlaygroundLanes() {
    const sel = $("pgLane");
    if (!sel || !state.fleet) return;
    const prev = sel.value;
    sel.innerHTML =
      `<option value="">Auto-route (priority cascade)</option>` +
      state.fleet.lanes.map((l) => `<option value="${esc(l.id)}">#${l.stage} ${esc(l.id)} (${esc(l.provider)})</option>`).join("");
    if (prev) sel.value = prev;
  }

  async function runPlayground() {
    const btn = $("btnPgRun");
    const cmd = $("pgCmd").value.trim();
    if (!cmd) return;
    btn.disabled = true;
    btn.innerHTML = `<span>Dispatching...</span>`;
    const empty = $("pgEmpty");
    const out = $("pgResult");
    if (empty) empty.hidden = true;
    out.hidden = false;
    out.innerHTML = `
      <div class="pg-exec-head">
        <div class="pg-exec-meta">
          <span class="status-dot dot-busy"></span>
          <span>Routing command through fleet...</span>
        </div>
      </div>
      <div class="pg-exec-body" style="color:var(--ink-3);">$ ${esc(cmd)}</div>
    `;

    try {
      const res = await api("/api/run", {
        method: "POST",
        body: JSON.stringify({
          cmd,
          lane: $("pgLane").value || null,
          timeout_sec: Number($("pgTimeout").value) || 60,
          browser: $("pgBrowser").checked,
          docker: $("pgDocker").checked,
          no_sync: $("pgNoSync").checked,
        }),
      });
      const combined = (res.stdout || "") + (res.stderr ? "\n" + res.stderr : "");
      out.innerHTML = `
        <div class="pg-exec-head">
          <div class="pg-exec-meta">
            <span class="status-pill ${res.ok ? "ok" : "err"}">EXIT ${res.rc}</span>
            <span>lane <strong>${esc(res.lane_id)}</strong></span>
            <span>${esc(res.provider)}:${esc(res.instance)}</span>
            <span>${res.duration_sec}s</span>
          </div>
          <button class="btn btn-sm btn-ghost" id="btnCopyPg">${ICONS.copy}<span>Copy output</span></button>
        </div>
        <div class="pg-exec-body">${esc(res.stdout || (res.stderr ? "" : "(no output)"))}${
          res.stderr ? `<div class="pg-stderr">${esc(res.stderr)}</div>` : ""
        }</div>
      `;
      const copyBtn = $("btnCopyPg");
      if (copyBtn) copyBtn.onclick = () => copyText(combined.trim(), "Copied command output");
      await loadFleet({ silent: true });
    } catch (e) {
      out.innerHTML = `
        <div class="pg-exec-head">
          <div class="pg-exec-meta">
            <span class="status-pill err">ERROR</span>
            <span>Dispatch failed</span>
          </div>
        </div>
        <div class="pg-exec-body" style="color:var(--danger);">${esc(e.message)}</div>
      `;
    } finally {
      btn.disabled = false;
      btn.innerHTML = `${ICONS.play}<span>Dispatch</span>`;
    }
  }

  // ---------- VIEW 5: DISPATCH HISTORY ----------
  function renderHistory() {
    const h = state.history;
    if (!h) return;

    $("histKpis").innerHTML = `
      <div class="metric-cell">
        <span class="metric-label">Total runs</span>
        <div class="metric-value-row"><span class="metric-val">${h.total}</span></div>
        <span class="metric-sub">${h.ok} succeeded · ${h.failed} failed</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">Success rate</span>
        <div class="metric-value-row"><span class="metric-val">${h.success_rate}</span><span class="metric-unit">%</span></div>
        <span class="metric-sub">Exit code 0 executions</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">Spillovers</span>
        <div class="metric-value-row"><span class="metric-val">${h.spillovers}</span></div>
        <span class="metric-sub">Cascaded past higher lanes</span>
      </div>
      <div class="metric-cell">
        <span class="metric-label">Avg duration</span>
        <div class="metric-value-row"><span class="metric-val">${h.avg_duration_sec}</span><span class="metric-unit">s</span></div>
        <span class="metric-sub">${h.total_duration_sec}s cumulative compute</span>
      </div>
    `;

    $("histShares").innerHTML = h.lane_shares.length
      ? h.lane_shares
          .map(
            (s) => `
          <div class="share-row">
            <div class="share-lane">
              <span class="status-dot dot-ok"></span>
              <span class="share-lane-name">${esc(s.lane_id)}</span>
            </div>
            <div class="share-track"><div class="share-fill" style="width:${s.pct}%"></div></div>
            <span class="share-stat">${s.count} · ${s.pct}%</span>
          </div>`
          )
          .join("")
      : `<div class="meta-text">No dispatches recorded in this window yet.</div>`;

    $("histCount").textContent = `${h.events.length} shown`;
    $("histTableBody").innerHTML = h.events.length
      ? h.events
          .map((e) => {
            const skipped = e.skipped || [];
            const spillHtml = skipped.length
              ? `<div class="spillover-list">${skipped
                  .map((x) => `<span class="spill-pill">${esc(x.lane_id)}: ${esc(x.reason)}</span>`)
                  .join("")}</div>`
              : `<span class="spill-direct">direct</span>`;
            return `
            <tr>
              <td><span class="status-pill ${e.ok ? "ok" : "err"}">${e.ok ? "OK" : `E${e.rc}`}</span></td>
              <td class="mono">${esc(e.lane_id)} <span class="meta-mono">(${esc(e.provider)})</span></td>
              <td><span class="workload-label">${esc(e.workload)}</span></td>
              <td class="mono">${e.duration_sec}s</td>
              <td>${spillHtml}</td>
              <td><div class="cmd-cell" title="${esc(e.cmd)}">${esc(e.cmd)}</div></td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="6" class="meta-text" style="padding:24px 12px;">No runs logged in this time window.</td></tr>`;
  }

  // ---------- EVENTS & INTERACTIONS ----------
  document.querySelectorAll(".tab").forEach((b) => (b.onclick = () => setTab(b.dataset.tab)));
  $("brandHome").onclick = (ev) => {
    ev.preventDefault();
    setTab("topology");
  };

  $("btnRefresh").onclick = () => {
    const btn = $("btnRefresh");
    btn.classList.remove("spinning");
    void btn.offsetWidth;
    btn.classList.add("spinning");
    loadFleet();
    if (state.tab === "history") loadHistory();
    if (state.tab === "hooks") loadHooks();
  };

  $("btnConnectQuick").onclick = () => setTab("providers");
  $("btnOpenPlayground").onclick = () => setTab("playground");
  $("modalClose").onclick = closeConnectModal;
  $("connectModal").onclick = (ev) => {
    if (ev.target === $("connectModal")) closeConnectModal();
  };

  $("providerFilterPills").querySelectorAll("button").forEach((b) => {
    b.onclick = () => {
      state.providerCat = b.dataset.cat;
      $("providerFilterPills").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      renderCatalog();
    };
  });

  $("providerSearch").oninput = (ev) => {
    state.providerQuery = ev.target.value;
    renderCatalog();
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

  $("btnPgRun").onclick = runPlayground;
  $("pgCmd").onkeydown = (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
      e.preventDefault();
      runPlayground();
    }
  };
  document.querySelectorAll("[data-pg]").forEach((b) => {
    b.onclick = () => {
      $("pgCmd").value = b.dataset.pg;
      $("pgCmd").focus();
    };
  });

  $("historyRangePills").querySelectorAll("button").forEach((b) => {
    b.onclick = () => {
      state.historyRange = Number(b.dataset.range);
      $("historyRangePills").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      loadHistory();
    };
  });

  // Global keyboard ergonomics (Escape closes drawer, "/" focuses search in Providers)
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("connectModal").hidden) {
        closeConnectModal();
      } else if (document.activeElement === $("providerSearch") && state.providerQuery) {
        $("providerSearch").value = "";
        state.providerQuery = "";
        renderCatalog();
      }
    } else if (
      e.key === "/" &&
      state.tab === "providers" &&
      !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)
    ) {
      e.preventDefault();
      $("providerSearch").focus();
    }
  });

  // Subtle GPU-light spotlight illumination on interactive cards
  document.querySelector(".content")?.addEventListener(
    "pointermove",
    (e) => {
      const card = e.target.closest(".cat-card, .lane-card");
      if (!card) return;
      const r = card.getBoundingClientRect();
      card.style.setProperty("--mx", `${(e.clientX - r.left).toFixed(1)}px`);
      card.style.setProperty("--my", `${(e.clientY - r.top).toFixed(1)}px`);
    },
    { passive: true }
  );

  // Keep conduits and nav indicator locked cleanly to geometry
  if (typeof ResizeObserver !== "undefined") {
    const ro = new ResizeObserver(() => {
      if (state.tab === "topology") requestAnimationFrame(drawConduits);
      requestAnimationFrame(updateNavIndicator);
    });
    const stage = $("topologyStage");
    if (stage) ro.observe(stage);
    const nav = $("navTabs");
    if (nav) ro.observe(nav);
  }
  window.addEventListener("resize", () => {
    requestAnimationFrame(drawConduits);
    requestAnimationFrame(updateNavIndicator);
  });
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => {
      updateNavIndicator();
      drawConduits();
    });
  }

  // Boot
  updateNavIndicator();
  loadFleet();
  loadHooks();
  runHookSim();
  setInterval(() => loadFleet({ silent: true }), 5000);
})();
