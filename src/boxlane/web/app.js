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
    historyRange: 21600,
    busyAction: false,
  };

  const SCENARIOS = [
    ["job", "Unit · Build"],
    ["browser", "Browser · Playwright"],
    ["docker", "Docker"],
    ["long", "Long (12m)"],
    ["xlong", "Extra-Long (17m)"],
  ];

  const $ = (id) => document.getElementById(id);
  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  function toast(msg, kind = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    $("toastStack").appendChild(el);
    setTimeout(() => el.remove(), 4200);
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

  function dotClass(st) {
    if (st === "ready") return "dot-ok";
    if (st === "busy") return "dot-busy";
    if (st === "capped" || st === "degraded") return "dot-warn";
    return "dot-muted";
  }

  // ---------- TABS ----------
  function setTab(name) {
    state.tab = name;
    document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
    document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${name}`));
    if (name === "hooks") loadHooks();
    if (name === "history") loadHistory();
    if (name === "topology") requestAnimationFrame(drawConduits);
  }

  // ---------- LOADERS ----------
  async function loadFleet() {
    try {
      state.fleet = await api("/api/fleet");
      renderTopbar();
      renderTopology();
      renderCatalog();
      renderPlaygroundLanes();
    } catch (e) {
      toast(`Failed to load fleet: ${e.message}`, "err");
    }
  }

  async function loadHooks() {
    try {
      const res = await api("/api/hooks");
      state.hooks = res.harnesses || [];
      $("pillHooks").textContent = String(state.hooks.filter((h) => h.installed).length);
      renderHooks();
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
    $("hostText").textContent = `${h.hostname} · ${h.os}/${h.arch} · ${h.cores}c · load ${h.load[0]} · ${h.mem_available_gib}G free`;
    $("pillLanes").textContent = String(f.lanes.length);
  }

  // ---------- RENDER TOPOLOGY ----------
  function renderTopology() {
    const f = state.fleet;
    if (!f) return;
    const lanes = f.lanes;
    const readyCount = lanes.filter((l) => l.state === "ready" || l.state === "busy").length;
    const totalJobSlots = lanes.filter((l) => l.enabled && l.configured).reduce((a, l) => a + l.slots.job_total, 0);
    const busyJobSlots = lanes.reduce((a, l) => a + l.slots.job_busy, 0);
    const activeCount = f.active_jobs.length;

    $("kpiRow").innerHTML = `
      <div class="kpi"><div class="kpi-label">Configured Lanes</div><div class="kpi-val">${readyCount} / ${lanes.length}</div><div class="kpi-sub">Ready or active</div></div>
      <div class="kpi"><div class="kpi-label">Active Jobs</div><div class="kpi-val">${activeCount}</div><div class="kpi-sub">${busyJobSlots} / ${totalJobSlots} job slots in use</div></div>
      <div class="kpi"><div class="kpi-label">Host Load (1m)</div><div class="kpi-val">${esc(f.host.load[0])}</div><div class="kpi-sub">${esc(f.host.cores)} CPU cores</div></div>
      <div class="kpi"><div class="kpi-label">Host Free RAM</div><div class="kpi-val">${esc(f.host.mem_available_gib)} GiB</div><div class="kpi-sub">${f.host.mem_total_gib ? `${f.host.mem_total_gib} GiB total` : "Available memory"}</div></div>
    `;

    $("hubActive").textContent = `${activeCount} active job${activeCount === 1 ? "" : "s"}`;

    // Scenario bar
    $("scenarioPills").innerHTML = SCENARIOS.map(
      ([k, lbl]) => `<button class="pill ${state.scenario === k ? "active" : ""}" data-scen="${k}">${esc(lbl)}</button>`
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
    $("scenarioSummary").textContent = scen.selected_lane
      ? `Next ${state.scenario} → #${scen.selected_stage} ${scen.selected_lane} (${scen.provider})`
      : `No lane available for ${state.scenario}`;

    // Lanes grid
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
        ].join(" ");
        const pct = l.budget && l.budget.pct != null ? Math.min(100, Math.max(0, l.budget.pct)) : null;
        return `
          <div class="${cls}" data-lane-id="${esc(l.id)}">
            <div class="lane-top">
              <div class="lane-title-wrap">
                <span class="dot ${dotClass(l.state)}"></span>
                <span class="lane-num">#${l.stage}</span>
                <span class="lane-name">${esc(l.label)}</span>
              </div>
              <div class="lane-actions-mini">
                ${idx > 0 ? `<button class="mini-btn" data-move="up" data-id="${esc(l.id)}" title="Higher priority">↑</button>` : ""}
                ${idx < lanes.length - 1 ? `<button class="mini-btn" data-move="down" data-id="${esc(l.id)}" title="Lower priority">↓</button>` : ""}
              </div>
            </div>
            <div class="lane-sub">
              <span>${esc(l.provider)} · ${esc(l.state)}</span>
              <span>${l.slots.job_busy}/${l.slots.job_total}j ${l.slots.browser_busy}/${l.slots.browser_total}b</span>
            </div>
            <div class="lane-caps">
              ${isHit ? `<span class="tag tag-hit">● Selected</span>` : ""}
              ${skipReason ? `<span class="tag tag-skip">↷ ${esc(skipReason)}</span>` : ""}
              ${l.supports_browser ? `<span class="tag tag-browser">Browser</span>` : ""}
              ${l.supports_docker ? `<span class="tag tag-docker">Docker</span>` : ""}
              <span class="tag">≤${Math.round(l.max_timeout_sec / 60)}m</span>
              ${l.budget && l.budget.label ? `<span class="tag">${esc(l.budget.label)}</span>` : ""}
            </div>
            ${pct !== null ? `<div class="bar-track"><div class="bar-fill ${pct > 80 ? "warn" : ""}" style="width:${pct}%"></div></div>` : ""}
          </div>
        `;
      })
      .join("");

    grid.querySelectorAll(".lane-card").forEach((card) => {
      card.onclick = (ev) => {
        if (ev.target.closest(".mini-btn")) return;
        state.selectedLaneId = card.dataset.laneId;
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

    renderInspector();
    renderActiveJobs();
    requestAnimationFrame(drawConduits);
  }

  function drawConduits() {
    const svg = $("conduitSvg");
    const stage = document.querySelector(".topology-stage");
    const hub = document.querySelector(".dispatch-hub");
    const grid = $("lanesGrid");
    if (!svg || !stage || !hub || !grid || !state.fleet) return;

    const svgRect = svg.getBoundingClientRect();
    if (!svgRect.width || !svgRect.height) return;
    const hubRect = hub.getBoundingClientRect();
    const startY = hubRect.top + hubRect.height / 2 - svgRect.top;

    const scen = state.fleet.scenarios[state.scenario] || {};
    const skipSet = new Set((scen.skipped || []).map((s) => s.lane_id));
    const cards = Array.from(grid.querySelectorAll(".lane-card"));
    const paths = cards.map((card) => {
      const r = card.getBoundingClientRect();
      const endY = r.top + r.height / 2 - svgRect.top;
      const w = svgRect.width;
      const d = `M 0 ${startY.toFixed(1)} C ${(w * 0.55).toFixed(1)} ${startY.toFixed(1)}, ${(w * 0.45).toFixed(1)} ${endY.toFixed(1)}, ${w.toFixed(1)} ${endY.toFixed(1)}`;
      const id = card.dataset.laneId;
      let cls = "conduit-path";
      if (scen.selected_lane === id) cls += " active-route";
      else if (skipSet.has(id)) cls += " skipped-route";
      return `<path class="${cls}" d="${d}"/>`;
    });
    svg.innerHTML = paths.join("");
  }

  function renderInspector() {
    const box = $("laneInspector");
    const f = state.fleet;
    if (!f) return;
    const lane = f.lanes.find((l) => l.id === state.selectedLaneId) || f.lanes[0];
    if (!lane) {
      box.innerHTML = `<div class="inspector-empty"><div class="inspector-empty-title">No Lanes</div><p>Connect a provider to get started.</p></div>`;
      return;
    }
    state.selectedLaneId = lane.id;

    const credsHtml = Object.keys(lane.credentials || {}).length
      ? Object.entries(lane.credentials)
          .map(([k, v]) => `<div class="kv"><span>${esc(k)}</span><span>${esc(v.preview || v.value || (v.set ? "configured" : "unset"))}</span></div>`)
          .join("")
      : `<div class="muted">${esc(lane.config_reason)}</div>`;

    box.innerHTML = `
      <div class="insp-head">
        <div>
          <div style="display:flex;align-items:center;gap:8px;">
            <span class="dot ${dotClass(lane.state)}"></span>
            <strong>${esc(lane.label)}</strong>
            <span class="tag">#${lane.stage}</span>
          </div>
          <div class="muted mono" style="margin-top:2px;">${esc(lane.id)} · ${esc(lane.provider)}</div>
        </div>
        <button class="btn btn-sm" id="inspToggle">${lane.enabled ? "Disable" : "Enable"}</button>
      </div>

      <div class="insp-sec">
        <div class="insp-label">Telemetry &amp; Capabilities</div>
        <div class="kv"><span>State</span><span>${esc(lane.state)}</span></div>
        <div class="kv"><span>Specs</span><span>${esc(lane.specs || "Custom")}</span></div>
        <div class="kv"><span>Max Timeout</span><span>${lane.max_timeout_sec}s</span></div>
        <div class="kv"><span>Slots</span><span>${lane.slots.job_busy}/${lane.slots.job_total} job · ${lane.slots.browser_busy}/${lane.slots.browser_total} browser</span></div>
        <div class="kv"><span>Budget</span><span>${esc((lane.budget && lane.budget.label) || "Unmetered")}</span></div>
      </div>

      <div class="insp-sec">
        <div class="insp-label">Credentials &amp; Config</div>
        ${credsHtml}
      </div>

      <div class="insp-sec">
        <div class="insp-label">Quick Tuning</div>
        <div class="form-row">
          <label class="field grow">
            <span>Max Timeout (s)</span>
            <input class="input mono" type="number" id="inspTimeout" value="${lane.max_timeout_sec}" min="30" max="7200">
          </label>
          <label class="field" style="width:90px;">
            <span>Job Slots</span>
            <input class="input mono" type="number" id="inspSlots" value="${lane.config.job_slots || 2}" min="1" max="32">
          </label>
        </div>
        <button class="btn btn-sm btn-primary" id="inspSaveTune">Save Tuning</button>
      </div>

      <div class="insp-sec">
        <div class="insp-label">Operations</div>
        <div class="btn-grid">
          <button class="btn btn-sm" data-act="test">Test Connection</button>
          <button class="btn btn-sm" data-act="reset_health">Reset Health</button>
          ${lane.supports_provision ? `<button class="btn btn-sm" data-act="provision">Provision / Deploy</button>` : ""}
          ${lane.supports_pause ? `<button class="btn btn-sm" data-act="pause">Pause / Hibernate</button>` : ""}
          ${lane.supports_prune ? `<button class="btn btn-sm" data-act="prune">Prune Workspaces</button>` : ""}
          ${lane.provider !== "local" ? `<button class="btn btn-sm btn-danger" id="inspDelete">Remove Lane</button>` : ""}
        </div>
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
        toast(`Updated ${lane.id} settings`);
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
          toast(res.message || `${act} succeeded`);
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
        if (!confirm(`Remove lane "${lane.id}" and its stored credentials?`)) return;
        try {
          await api(`/api/lanes/${encodeURIComponent(lane.id)}`, { method: "DELETE" });
          state.selectedLaneId = null;
          toast(`Removed lane ${lane.id}`);
          await loadFleet();
        } catch (e) {
          toast(e.message, "err");
        }
      };
    }
  }

  function renderActiveJobs() {
    const jobs = (state.fleet && state.fleet.active_jobs) || [];
    $("activeJobsCount").textContent = `${jobs.length} running`;
    if (!jobs.length) {
      $("activeJobsList").innerHTML = `<div class="muted">No active jobs right now. Dispatch via <code>boxlane run -- &lt;cmd&gt;</code> or the Run Playground tab.</div>`;
      return;
    }
    $("activeJobsList").innerHTML = jobs
      .map(
        (j) => `
      <div class="job-row">
        <div>
          <div class="mono"><strong>${esc(j.lane_id)}</strong> (${esc(j.instance)} · ${esc(j.kind)} #${esc(j.slot)}) · PID ${esc(j.pid)}</div>
          <div class="muted mono">${esc(j.cmd || "")}</div>
        </div>
        <button class="btn btn-sm btn-danger" data-kill="${esc(j.slot_id)}">Stop</button>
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

  // ---------- PROVIDERS STUDIO ----------
  function renderCatalog() {
    const f = state.fleet;
    if (!f) return;
    const connectedByKind = {};
    f.lanes.forEach((l) => {
      connectedByKind[l.provider] = (connectedByKind[l.provider] || 0) + 1;
    });
    const list = (f.catalog || []).filter((p) => state.providerCat === "all" || p.category === state.providerCat);
    $("catalogGrid").innerHTML = list
      .map((p) => {
        const cnt = connectedByKind[p.kind] || 0;
        return `
        <div class="cat-card">
          <div class="cat-head">
            <div>
              <div class="cat-name">${esc(p.name)}</div>
              <div class="cat-spec">${esc(p.specs)}</div>
            </div>
            ${cnt ? `<span class="tag tag-hit">${cnt} lane${cnt > 1 ? "s" : ""}</span>` : `<span class="tag">${esc(p.category)}</span>`}
          </div>
          <div class="muted">${esc(p.tagline)}</div>
          <div class="lane-caps">
            ${p.supports_browser ? `<span class="tag tag-browser">Playwright / Browser</span>` : `<span class="tag">Unit-only</span>`}
            ${p.supports_docker ? `<span class="tag tag-docker">Docker-in-Docker</span>` : ""}
            ${p.supports_provision ? `<span class="tag">Auto-Provision</span>` : ""}
            ${p.supports_pause ? `<span class="tag">Auto-Pause</span>` : ""}
          </div>
          <div class="cat-foot">
            <span class="muted">${esc(p.pricing)}</span>
            <button class="btn btn-sm btn-primary" data-connect="${esc(p.kind)}">+ Configure</button>
          </div>
        </div>`;
      })
      .join("");

    $("catalogGrid").querySelectorAll("[data-connect]").forEach((btn) => {
      btn.onclick = () => openConnectModal(btn.dataset.connect);
    });
  }

  function openConnectModal(kind) {
    const catalog = (state.fleet && state.fleet.catalog) || [];
    const meta = catalog.find((p) => p.kind === kind) || catalog[0];
    if (!meta) return;

    $("modalTitle").textContent = `Connect ${meta.name}`;
    $("modalSub").textContent = meta.tagline;
    const form = $("connectForm");

    const authHtml = (meta.auth_fields || [])
      .map(
        (af) => `
      <label class="field">
        <span>${esc(af.label)}${af.required ? " *" : ""}</span>
        <input class="input mono" type="${af.kind === "secret" ? "password" : "text"}"
               name="cred_${esc(af.key)}" placeholder="${esc(af.placeholder || "")}" ${af.required ? "required" : ""}>
        ${af.help_text ? `<span class="muted">${esc(af.help_text)}</span>` : ""}
      </label>`
      )
      .join("");

    const cfgHtml = (meta.config_fields || [])
      .map((cf) => {
        const defVal = Array.isArray(cf.default) ? cf.default.join(", ") : cf.default ?? "";
        if (cf.kind === "boolean") {
          return `<label class="check"><input type="checkbox" name="cfg_${esc(cf.key)}" ${cf.default ? "checked" : ""}> ${esc(cf.label)}</label>`;
        }
        return `
        <label class="field">
          <span>${esc(cf.label)}</span>
          <input class="input mono" type="${cf.kind === "number" ? "number" : "text"}"
                 name="cfg_${esc(cf.key)}" value="${esc(defVal)}">
        </label>`;
      })
      .join("");

    form.innerHTML = `
      <div class="form-row">
        <label class="field grow">
          <span>Lane ID</span>
          <input class="input mono" type="text" name="lane_id" value="${esc(meta.default_lane.id || meta.kind)}" required>
        </label>
        <label class="field grow">
          <span>Display Label</span>
          <input class="input" type="text" name="lane_label" value="${esc(meta.name)}" required>
        </label>
      </div>
      ${authHtml ? `<div class="insp-label" style="margin:4px 0 0;">Credentials (saved chmod 600 locally)</div>${authHtml}` : ""}
      ${cfgHtml ? `<div class="insp-label" style="margin:4px 0 0;">Lane Limits &amp; Settings</div>${cfgHtml}` : ""}
      <div class="modal-foot">
        <button type="button" class="btn btn-ghost" id="btnCancelModal">Cancel</button>
        <button type="submit" class="btn btn-primary">Save &amp; Add Lane</button>
      </div>
    `;

    $("btnCancelModal").onclick = () => ($("connectModal").hidden = true);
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
        $("connectModal").hidden = true;
        state.selectedLaneId = res.lane.id;
        toast(`Connected ${meta.name} as lane "${res.lane.id}"`);
        setTab("topology");
        await loadFleet();
      } catch (e) {
        toast(e.message, "err");
      }
    };

    $("connectModal").hidden = false;
  }

  // ---------- HOOKS ----------
  function renderHooks() {
    $("hooksGrid").innerHTML = state.hooks
      .map(
        (h) => `
      <div class="hook-card">
        <div class="cat-head">
          <div>
            <div class="cat-name">${esc(h.name)}</div>
            <div class="muted mono">${esc(h.config_path)}</div>
          </div>
          <span class="tag ${h.installed ? "tag-hit" : ""}">${h.installed ? "Installed" : h.detected ? "Detected" : "Not detected"}</span>
        </div>
        <div class="cat-foot">
          <span class="muted">PreToolUse shell interception</span>
          <button class="btn btn-sm ${h.installed ? "btn-danger" : "btn-primary"}" data-hook="${esc(h.id)}" data-enable="${h.installed ? "0" : "1"}">
            ${h.installed ? "Uninstall" : "Install Hook"}
          </button>
        </div>
      </div>`
      )
      .join("");

    $("hooksGrid").querySelectorAll("[data-hook]").forEach((btn) => {
      btn.onclick = async () => {
        try {
          const res = await api("/api/hooks/toggle", {
            method: "POST",
            body: JSON.stringify({ harness: btn.dataset.hook, enable: btn.dataset.enable === "1" }),
          });
          toast(res.message);
          state.hooks = res.harnesses || [];
          $("pillHooks").textContent = String(state.hooks.filter((h) => h.installed).length);
          renderHooks();
        } catch (e) {
          toast(e.message, "err");
        }
      };
    });
  }

  async function runHookSim() {
    const cmd = $("hookSimInput").value.trim();
    if (!cmd) return;
    try {
      const res = await api(`/api/hooks/preview?cmd=${encodeURIComponent(cmd)}`);
      if (res.action === "passthrough") {
        $("hookSimOutput").innerHTML = `<span class="tag">PASSTHROUGH</span>  Runs directly on local host untouched:\n\n$ ${esc(res.rewritten)}`;
      } else {
        const badge = res.mode === "offload" ? `<span class="tag tag-hit">AUTO-OFFLOAD</span>` : `<span class="tag tag-skip">LOCAL GATE (${esc(res.mode)})</span>`;
        $("hookSimOutput").innerHTML = `${badge}\n\n$ ${esc(res.rewritten)}`;
      }
    } catch (e) {
      toast(e.message, "err");
    }
  }

  // ---------- PLAYGROUND ----------
  function renderPlaygroundLanes() {
    const sel = $("pgLane");
    if (!sel || !state.fleet) return;
    const prev = sel.value;
    sel.innerHTML = `<option value="">Auto-route (priority order)</option>` +
      state.fleet.lanes.map((l) => `<option value="${esc(l.id)}">#${l.stage} ${esc(l.id)} (${esc(l.provider)})</option>`).join("");
    if (prev) sel.value = prev;
  }

  async function runPlayground() {
    const btn = $("btnPgRun");
    const cmd = $("pgCmd").value.trim();
    if (!cmd) return;
    btn.disabled = true;
    btn.textContent = "Running...";
    const out = $("pgResult");
    out.hidden = false;
    out.textContent = "Dispatching command...";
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
      const badge = res.ok ? `<span class="tag tag-hit">EXIT 0</span>` : `<span class="tag tag-skip">EXIT ${res.rc}</span>`;
      out.innerHTML =
        `${badge}  lane=<strong>${esc(res.lane_id)}</strong> (${esc(res.provider)}:${esc(res.instance)})  duration=${res.duration_sec}s\n\n` +
        esc((res.stdout || "") + (res.stderr ? "\n--- stderr ---\n" + res.stderr : "") || "(no output)");
      await loadFleet();
    } catch (e) {
      out.textContent = `Error: ${e.message}`;
    } finally {
      btn.disabled = false;
      btn.textContent = "▶ Dispatch Command";
    }
  }

  // ---------- HISTORY ----------
  function renderHistory() {
    const h = state.history;
    if (!h) return;
    $("histKpis").innerHTML = `
      <div class="kpi"><div class="kpi-label">Total Runs</div><div class="kpi-val">${h.total}</div></div>
      <div class="kpi"><div class="kpi-label">Success Rate</div><div class="kpi-val">${h.success_rate}%</div></div>
      <div class="kpi"><div class="kpi-label">Spillovers</div><div class="kpi-val">${h.spillovers}</div></div>
      <div class="kpi"><div class="kpi-label">Avg Duration</div><div class="kpi-val">${h.avg_duration_sec}s</div></div>
    `;
    $("histShares").innerHTML = h.lane_shares.length
      ? h.lane_shares
          .map(
            (s) => `
          <div class="share-row">
            <span class="mono">${esc(s.lane_id)}</span>
            <div class="bar-track" style="margin:0;"><div class="bar-fill" style="width:${s.pct}%"></div></div>
            <span class="mono" style="text-align:right;">${s.count} (${s.pct}%)</span>
          </div>`
          )
          .join("")
      : `<div class="muted">No dispatches recorded in this window yet.</div>`;

    $("histCount").textContent = `${h.events.length} shown`;
    $("histTableBody").innerHTML = h.events.length
      ? h.events
          .map((e) => {
            const sp = (e.skipped || []).map((x) => `${x.lane_id}:${x.reason}`).join(", ");
            return `
            <tr>
              <td><span class="tag ${e.ok ? "tag-hit" : "tag-skip"}">${e.ok ? "OK" : `E${e.rc}`}</span></td>
              <td class="mono">${esc(e.lane_id)} <span class="muted">(${esc(e.provider)})</span></td>
              <td><span class="tag">${esc(e.workload)}</span></td>
              <td class="mono">${e.duration_sec}s</td>
              <td class="muted mono">${esc(sp || "direct")}</td>
              <td class="mono">${esc(e.cmd)}</td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="6" class="muted">No runs logged yet.</td></tr>`;
  }

  // ---------- INIT EVENTS ----------
  document.querySelectorAll(".tab").forEach((b) => (b.onclick = () => setTab(b.dataset.tab)));
  $("btnRefresh").onclick = () => {
    loadFleet();
    if (state.tab === "history") loadHistory();
  };
  $("btnConnectQuick").onclick = () => setTab("providers");
  $("modalClose").onclick = () => ($("connectModal").hidden = true);
  $("connectModal").onclick = (ev) => {
    if (ev.target === $("connectModal")) $("connectModal").hidden = true;
  };
  $("providerFilterPills").querySelectorAll("button").forEach((b) => {
    b.onclick = () => {
      state.providerCat = b.dataset.cat;
      $("providerFilterPills").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      renderCatalog();
    };
  });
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
  document.querySelectorAll("[data-pg]").forEach((b) => {
    b.onclick = () => {
      $("pgCmd").value = b.dataset.pg;
    };
  });
  $("historyRangePills").querySelectorAll("button").forEach((b) => {
    b.onclick = () => {
      state.historyRange = Number(b.dataset.range);
      $("historyRangePills").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
      loadHistory();
    };
  });

  window.addEventListener("resize", () => requestAnimationFrame(drawConduits));
  loadFleet();
  loadHooks();
  runHookSim();
  setInterval(loadFleet, 5000);
})();
