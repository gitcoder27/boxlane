"use strict";

// Fleet Orbit is a view of /api/fleet, not an inventory scanner. A target is
// a reported destination (including pool profiles) or a lane with no instances.
window.createFleetOrbit = ({ $, esc, openJob, openLane, showProviders }) => {
  const root = $("fleetOrbit");
  const stage = $("orbitStage");
  const search = $("orbitSearch");
  const reduce = matchMedia("(prefers-reduced-motion: reduce)");
  const groups = [
    { name: "Local", icon: "local" },
    { name: "Cloud", icon: "cloud" },
    { name: "Pools & sandboxes", icon: "stack" },
    { name: "Remote", icon: "remote" },
  ];
  const labels = { all: "All", ready: "Ready", busy: "Busy", other: "Other" };
  const colors = { ready: "var(--rw-green)", busy: "var(--rw-blue)", other: "var(--rw-red)" };
  const title = value => value.charAt(0).toUpperCase() + value.slice(1);
  const short = (name, len = 14) => esc(name.length > len ? name.slice(0, len - 1) + "…" : name);
  const plural = (n, name) => n + " " + name + (n === 1 ? "" : "s");
  const count = v => Number.isSafeInteger(v) && v >= 0;
  const displayStatus = item => `<span class="fo-state fo-${item.status}"><i></i>${esc(item.label)}</span>`;
  let selected = null, data = null, liveJobs = [], matches = [], nodes = [];
  let group = "all", filter = "all", mode = "map", stale = false, paused = false;
  let page = 0, lastStage = "", lastJobs = "";
  const icons = {
    search: "M20 20l-5-5M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Z",
    orbit: "M20 12a8 8 0 1 1-4-7M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM21 6a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z",
    list: "M8 6h13M8 12h13M8 18h13M3 6h.2M3 12h.2M3 18h.2",
    mouse: "M13 13 4 4l4 14 3-5 5 5 2-2-5-5 5-3Z",
    left: "M14 5l-7 7 7 7", right: "M10 5l7 7-7 7", down: "M5 9l7 7 7-7",
    pause: "M8 5v14M16 5v14", play: "M6 4v16l13-8Z", pulse: "M2 12h5l3-8 4 16 3-8h5",
    local: "M5 4h14v12H5zM2 19h20", cloud: "M6 18a4 4 0 0 1 0-8 6 6 0 0 1 11.4-1A4.5 4.5 0 0 1 18 18Z",
    remote: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM3 12h18M12 3c-6 6-6 12 0 18 6-6 6-12 0-18Z",
    arrow: "M6 18 18 6M6 6h12v12", stack: "M3 7l9-4 9 4-9 4-9-4ZM3 12l9 4 9-4M3 17l9 4 9-4",
    back: "M20 12H4l7-7M4 12l7 7",
  };
  const icon = name => `<svg class="fo-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${icons[name]}"/></svg>`;
  root.querySelectorAll("[data-orbit-icon]").forEach(el => { el.outerHTML = icon(el.dataset.orbitIcon); });

  function classify(lane) {
    if (lane.provider === "local") return [0, "Local host"];
    if (lane.provider === "ssh" || lane.category === "ssh") return [3, "SSH host"];
    if (lane.provider === "modal" || lane.category === "serverless") return [2, "Pool profile"];
    if (lane.category === "sandbox") return [2, "Sandbox"];
    if (lane.provider === "codespaces") return [1, "Repository"];
    if (lane.category === "cloud-vm") return [1, "Cloud VM"];
    return [3, "Provider target"];
  }

  function statusFor(lane, instance, working) {
    // A busy lane does not imply every target in that lane is busy.
    if (lane.enabled === false || lane.state === "disabled") return "Disabled";
    if (lane.configured === false || lane.state === "unconfigured") return "Unconfigured";
    if (instance?.health?.tripped || instance?.health?.ok === false) return "Degraded";
    if (lane.state && !["ready", "busy"].includes(lane.state)) return title(lane.state);
    if (!instance) return "No instances";
    if (working) return "Busy";
    if (lane.state === "ready") return "Ready";
    if (lane.state === "busy" && (instance.any_busy === false ||
        (instance.job_busy === 0 && instance.browser_busy === 0))) return "Ready";
    return "Unknown";
  }

  function targets(snapshot) {
    const jobs = new Set(liveJobs.map(job => JSON.stringify([job.lane_id, job.instance])));
    const result = [];
    for (const lane of snapshot.lanes) {
      const [g, kind] = classify(lane);
      const instances = Array.isArray(lane.instances) ? lane.instances : [];
      for (const instance of instances.length ? instances : [null]) {
        const key = JSON.stringify([lane.id, instance?.instance ?? null]);
        const label = statusFor(lane, instance, jobs.has(key) || instance?.any_busy ||
          instance?.jobs?.length || instance?.job_busy > 0 || instance?.browser_busy > 0);
        const name = String((g === 0 && snapshot.host?.hostname) || instance?.instance || lane.label || lane.id);
        const status = label === "Ready" ? "ready" : label === "Busy" ? "busy" : "other";
        const terms = [name, lane.label, lane.id, lane.provider, instance?.instance, groups[g].name, kind].join(" ").toLowerCase();
        result.push({ key, name, g, label, status, terms, lane, instance, kind: instance ? kind : "Lane only" });
      }
    }
    return result.sort((a, b) => a.g - b.g);
  }

  // Isometric hub and target glyphs share one set of gradients, including list mode.
  const defs = `<defs>
  <linearGradient id="fo-steel" x2=".75" y2=".95"><stop stop-color="#8d95a1"/><stop offset=".36" stop-color="#555d69"/><stop offset="1" stop-color="#282b31"/></linearGradient>
  <linearGradient id="fo-rim" x2="1" y2=".25"><stop stop-color="#b5bfca"/><stop offset=".44" stop-color="#68717f"/><stop offset="1" stop-color="#30343a"/></linearGradient>
  <linearGradient id="fo-core" x2=".8" y2="1"><stop stop-color="#ffe9ac"/><stop offset=".36" stop-color="#ffb443"/><stop offset="1" stop-color="#bd5a13"/></linearGradient>
  <linearGradient id="fo-shade" x2="0" y2="1"><stop stop-color="#474d56"/><stop offset="1" stop-color="#17191c"/></linearGradient>
  <radialGradient id="fo-flare"><stop stop-color="#ffa534" stop-opacity=".6"/><stop offset=".42" stop-color="#ff8c21" stop-opacity=".19"/><stop offset="1" stop-color="#c46919" stop-opacity="0"/></radialGradient>
  <pattern id="fo-weave" width="42" height="21" patternUnits="userSpaceOnUse"><path d="M0 0 42 21M42 0 0 21" fill="none" stroke="#9098a8" stroke-width=".45" opacity=".25"/></pattern>
  <radialGradient id="fo-veil"><stop stop-color="white"/><stop offset="1" stop-color="white" stop-opacity="0"/></radialGradient><mask id="fo-fall"><ellipse cx="460" cy="310" rx="470" ry="280" fill="url(#fo-veil)"/></mask>
  </defs>`;
  function plate(x, y, w, t, metal, accent = "#ffa740") {
    const d = w * .47;
    return `<g transform="translate(${x} ${y})" stroke-linejoin="round"><path d="M-${w} 0v${t}L0 ${d+t}l${w} -${d}V0Z" fill="#16171b" stroke="#626a75" stroke-width=".8"/>
  <path d="M-${w} 0v${t}L0 ${d+t}v-${t}Z" fill="url(#fo-shade)" stroke="#747983" stroke-width=".6"/>
  <path d="M-${w} 0L0 -${d} ${w} 0 0 ${d}Z" fill="${metal}" stroke="#9299a4" stroke-width=".8"/>
  <path d="M${w*.12} ${d*.88+t*.5}l${w*.68} -${d*.68}" stroke="${accent}" stroke-width="2.4" stroke-linecap="round"/>
  ${[.24,.33,.42,.51,.6,.69,.78].map(a=>`<path d="M-${w*a} ${d*(1-a)+t*.23}v${t*.55}" stroke="#101216" stroke-width="1.25"/>`).join('')}</g>`;
  }
  function hardware() {
    return `<g><ellipse rx="128" ry="76" cy="8" fill="url(#fo-flare)" opacity=".42"/>
  ${plate(0,20,75,10,'url(#fo-steel)')}${plate(0,13,67,5,'#21242a')}${plate(0,6,59,7,'url(#fo-steel)')}
  <g transform="translate(-6 -28)"><path d="M-11 22V7h19v16l12 6-15 7-23-11Z" fill="url(#fo-rim)" stroke="#a0a8b2" stroke-width=".9"/><path d="m-18 25 23 11 15-7v4L5 40l-23-11Z" fill="#202329" stroke="#676d75"/>
  <path d="M-45-57l9-4 90 42v60l-8 4-91-43Z" fill="url(#fo-rim)" stroke="#b5bfca" stroke-width="1.3"/>
  <path d="M46-15 54-19v60l-8 4Z" stroke="#656b75" fill="#27292e"/>
  <path d="m-45-57 91 42v60L-45 2Z" fill="#272a30" stroke="#b5bfca" stroke-width="1.4"/>
  <g transform="matrix(1 .468 0 1 -41 -51)"><rect width="83" height="52" rx="2.4" fill="#101216" stroke="#656b75"/><path d="M0 10h83" stroke="#363a40"/><circle r="1.3" cx="5" cy="5" fill="#ffb251"/><circle r="1.3" cx="10" cy="5" fill="#727985"/><circle r="1.3" cx="15" cy="5" fill="#727985"/>
  <path d="m10 19 9 7-9 7m15 0h12" stroke="#ffcc7a" fill="none" stroke-width="2.8" stroke-linejoin="round" stroke-linecap="round"/><path d="M46 22h28M46 28h22M46 34h26" stroke="#737985" stroke-width="1.5" stroke-linecap="round"/></g></g>
  </g>`;
  }
  function mini(m) {
    const col = colors[m.status];
    return `<svg viewBox="-42 -47 84 88" aria-hidden="true" class="fo-mini">${plate(0,13,36,8,'url(#fo-steel)',col)}${plate(0,1,34,8,'url(#fo-steel)',col)}${plate(0,-11,34,8,'url(#fo-steel)',col)}<path d="m-15 -11 15 -7 15 7 -15 7Z" fill="#33383f" stroke="#9099a3"/><path d="m-6 -10 6 3 8-4" fill="none" stroke="${col}" stroke-width="1.5"/></svg>`;
  }
  const xy=(t,rx=338,ry=232)=>[460+rx*Math.cos(t*Math.PI/180),310+ry*Math.sin(t*Math.PI/180)];
  const point=(t,x,y)=>xy(t,x,y).map(x=>x.toFixed(2)).join(' ');
  const arc=(a,b,x,y)=>'M'+point(a,x,y)+'A'+x+' '+y+' 0 0 1 '+point(b,x,y);
  const lens=(x,y,stroke,opacity=1,dash='',sw=1)=>`<ellipse cx="460" cy="310" rx="${x}" ry="${y}" fill="none" stroke="${stroke}" stroke-opacity="${opacity}" stroke-dasharray="${dash}" stroke-width="${sw}"/>`;
  function tiny(m, x, y, focus, s) {
    const c = colors[m.status];
    const color = focus ? "#ffbd68" : c;
    const opacity = m.status === "other" ? ".64" : "1";
    return `<g transform="translate(${x},${y}) scale(${s})" data-orbit-node="${esc(m.key)}" class="fo-node" tabindex="0" aria-pressed="${focus}" aria-label="Inspect ${esc(m.name)}, ${esc(m.lane.label)}, ${esc(m.label)}" role="button"><circle class="fo-touch" r="17" fill="transparent" stroke="none"/>
  ${focus?'<circle r="44" fill="url(#fo-flare)"/><circle r="23" fill="#31251c" stroke="#ffb251" stroke-width="1.5" class="fo-halo"/><circle r="20" fill="none" stroke="#ffcf92" stroke-width=".9"/>':''}
  <g class="fo-node-dot" opacity="${opacity}"><path d="M-13 -2 0 4 13 -2v9L0 13l-13-6Z" fill="#16171b" stroke="${focus?color:'#808995'}" stroke-width=".8"/><path d="M-13 -2v9L0 13V4Z" fill="url(#fo-shade)" stroke="#848991" stroke-width=".7"/><path d="m-13-2 13 -6.2 13 6.2L0 4Z" fill="${focus?'url(#fo-core)':'url(#fo-steel)'}" stroke="${focus?'#ffd083':'#adb6c2'}" stroke-width=".9"/><path d="m-5 -2 5 -2.4 5 2.4-5 2.4Z" fill="${focus?'#79330d':'#303640'}" stroke="${focus?'#ffe4b0':'#7b8592'}" stroke-width=".7"/><path d="m3 7 7 -3.3" stroke="${c}" stroke-width="1.9" stroke-linecap="round"/><path d="M-4 5v3M-7 3.7v3M-10 2.4v3" stroke="#141519" stroke-width=".95"/></g>
  <g transform="translate(0 -13.8)" class="fo-node-dot">${m.status==='other'?`<circle r="5" fill="#41272c" stroke="${c}"/><path d="m-2-2 4 4m-4 0 4-4" stroke="${c}" stroke-width="1.2"/>`:m.status==='busy'?`<path d="M0-5 5 0 0 5-5 0Z" fill="${c}"/>`:`<circle r="3.1" fill="${c}"/>`}</g>
  <g class="fo-small-dot"><circle r="13" fill="#222629" stroke="${c}" stroke-width="2"/>${m.status==='busy'?`<path d="M0-7 7 0 0 7-7 0Z" fill="${c}"/>`:m.status==='other'?`<path d="m-5-5 10 10m-10 0 10-10" stroke="${c}" stroke-width="3"/>`:`<circle r="6" fill="${c}"/>`}</g></g>`;
  }

  // At high density keep labels readable via groups, paging and the full
  // searchable list, rather than shrinking dozens of selectable points.
  const pageSize = () => stage.clientWidth < 580 ? 16 : stage.clientWidth < 780 ? 36 : 48;
  function groupButtons(scope, mobile) {
    if (group !== "all") {
      return `<button class="fo-group fo-g0" data-orbit-group="all">${icon("back")} All groups</button>`;
    }
    return groups.map(({ name, icon: symbol }, i) => {
      const total = scope.filter(n => n.g === i).length;
      if (!total) return "";
      return `<button class="fo-group fo-g${i}" data-orbit-group="${i}" aria-label="Focus on ${name}, ${plural(total, "target")}" aria-pressed="${selected?.g === i}">
        ${icon(symbol)}<span><b>${name}</b><small>${mobile ? total : plural(total, "target")}</small></span>${icon("arrow")}</button>`;
    }).join("");
  }

  function drawHub(local) {
    const host = data.host?.hostname || "Local host";
    const action = local
      ? `role="button" tabindex="0" data-orbit-node="${esc(local.key)}" aria-pressed="${selected === local}" aria-label="Inspect ${esc(host)}, ${esc(local.label)}"`
      : `role="img" aria-label="Router host: ${esc(host)}"`;
    return `<g ${action} transform="translate(460 302)">
      <ellipse class="fo-touch" rx="99" ry="80" fill="transparent" stroke="${local && selected === local ? "var(--rw-gold)" : "none"}"/>
      ${hardware()}
      <g text-anchor="middle" stroke="var(--fo-core)" stroke-width="5" paint-order="stroke">
        <text y="89" class="fo-host-name" font-size="20" font-weight="580" fill="var(--rw-ink)">${short(host, 18)}</text>
        <text y="110" class="fo-host-sub" font-size="14" fill="var(--rw-text)">${local ? "Your machine" : "Router host"}</text>
      </g></g>`;
  }

  function drawMap(visible, scope) {
    const local = visible.find(n => n.g === 0);
    const targets = visible.filter(n => n !== local);
    const rays = [], tiles = [], rings = [];
    for (let i = 0; i < 4; i++) {
      const start = i * 90 - 180;
      let ticks = "";
      rings.push(`<path d="${arc(start + 2, start + 88, 374, 263)}" stroke="var(--rw-sub)" opacity=".53" fill="none"/>`);
      for (let t = start + 2; t <= start + 88; t++) {
        const d = t % 5 === 0 ? 7 : 3;
        ticks += `M${point(t, 383, 271)}L${point(t, 383 + d, 271 + d)}`;
      }
      rings.push(`<path d="${ticks}" stroke="var(--rw-sub)" opacity=".42" fill="none"/>`);
    }
    const scale = targets.length <= 10 ? 1.85 : targets.length <= 22 ? 1.42 : targets.length <= 34 ? 1.14 : .94;
    for (const [idx, item] of targets.entries()) {
      const a = targets.length === 1 ? -48 : -180 + (idx + .5) * 360 / targets.length;
      const [x, y] = xy(a);
      const chosen = selected === item, busy = item.status === "busy", blocked = item.status === "other";
      const color = chosen ? "var(--rw-gold)" : busy || blocked ? colors[item.status] : "var(--rw-text)";
      const ray = `M460 310L${x} ${y}`;
      rays.push(`<path d="${ray}" stroke="${color}" fill="none" stroke-opacity="${chosen ? .93 : busy ? .56 : .22}" stroke-width="${chosen ? 2 : busy ? 1.3 : .9}" ${blocked ? 'stroke-dasharray="4 6"' : ""}/>`);
      if (busy && !stale) {
        rays.push(`<path d="${ray}" stroke="${chosen ? "#ffd38b" : "var(--rw-blue)"}" stroke-width="3" stroke-linecap="round"
          fill="none" stroke-dasharray="5 98" class="fo-motion" style="animation-delay:-${.24 * (idx % 8)}s"/>`);
      }
      if (chosen) {
        const len = Math.min(43, 169 / targets.length);
        rings.push(`<path d="${arc(a - len, a + len, 374, 263)}" stroke="var(--rw-gold)" stroke-width="2.4" fill="none"/>`);
      }
      tiles.push(tiny(item, x, y, chosen, scale));
      if (chosen || targets.length <= 10) {
        const [u, v] = xy(a, 219, 154);
        const len = targets.length > 8 && !chosen ? 9 : 13;
        const w = Math.min(len, item.name.length) * 8.6 + 20;
        tiles.push(`<g class="fo-tag" transform="translate(${u},${v})" pointer-events="none" aria-hidden="true">
          <rect x="${-w / 2}" y="-15" rx="6" width="${w}" height="30" fill="${chosen ? "var(--rw-picked)" : "var(--fo-core)"}"
            stroke="${chosen ? "var(--rw-gold)" : "none"}"/>
          <text font-size="14" font-weight="500" y="5" text-anchor="middle" fill="${chosen ? "var(--rw-gold)" : "var(--rw-text)"}">${short(item.name, len)}</text></g>`);
      }
    }
    return `<svg id="orbitGraphic" viewBox="0 0 920 620" role="group" aria-label="Fleet Orbit: local router and ${plural(targets.length, "surrounding target")}">
      <rect width="920" height="620" fill="url(#fo-weave)" mask="url(#fo-fall)"/>${rings.join("")}
      ${lens(342, 233, "var(--rw-sub)", .18)}${lens(310, 207, "var(--rw-sub)", .33, "2 5")}
      ${lens(287, 191, "var(--rw-sub)", .12)}${lens(205, 135, "var(--rw-sub)", .23, "2 5")}${lens(140, 93, "var(--rw-sub)", .16)}
      ${rays.join("")}<ellipse cx="460" cy="310" rx="130" ry="83" fill="var(--fo-core)" opacity=".95"/>
      ${lens(114, 72, "var(--rw-gold)", .42, "3 4")}${lens(127, 80, "var(--rw-gold)", .32)}
      ${drawHub(local)}${tiles.join("")}</svg>
      ${groupButtons(scope, false)}
      <div id="orbitTip" role="tooltip" hidden></div>`;
  }

  function drawList(visible) {
    return `<div class="fo-list">
      <div class="fo-target fo-labels" aria-hidden="true"><span>Target</span><span>Lane</span><span>Status</span><span>Job slots used</span></div>
      ${visible.map(n => {
        const s = n.instance;
        const stats = count(s?.job_busy) && count(s?.job_total) ? s.job_busy + " / " + s.job_total : "—";
        return `<button class="fo-target" data-orbit-node="${esc(n.key)}" aria-pressed="${selected === n}">
          <span>${icon(groups[n.g].icon)}${esc(n.name)}</span><span>${esc(n.lane.label || n.lane.id)}</span>
          ${displayStatus(n)}<span class="fo-slots">${stats}</span>${icon("right")}</button>`;
      }).join("")}</div>`;
  }

  function meter(label, used, total) {
    const available = count(used) && count(total) && total >= used;
    const value = available ? (total ? used + " / " + total + " in use" : "Not available") : "Not reported";
    const width = available && total ? 100 * used / total : 0;
    return `<div class="fo-meter"><div class="fo-row"><span>${label}</span><b>${value}</b></div>
      ${available && total ? `<div aria-hidden="true"><span style="width:${width}%"></span></div>` : ""}</div>`;
  }

  function details(n) {
    if (!n) return `<p class="fo-note">${nodes.length ? "No matching targets." : "No configured targets."}</p>`;
    const lane = n.lane, inst = n.instance;
    const reason = inst?.health?.reason || (n.status === "other" && lane.ready_reason);
    const info = [["Lane", lane.label || lane.id], ["Provider", lane.provider], ["Type", n.kind]];
    if (n.g === 0 && data.host?.cores) info.push(["CPU", data.host.cores + " cores"]);
    return `<div class="fo-identity">${mini(n)}<div><h2>${esc(n.name)}</h2>${displayStatus(n)}</div></div>
      <div class="fo-fields">${info.map(([k, v]) => `<div class="fo-row"><span>${k}</span><b>${esc(v || "Unknown")}</b></div>`).join("")}</div>
      ${reason ? `<p class="fo-note">${esc(reason)}</p>` : ""}
      ${inst ? meter("Job slots", inst.job_busy, inst.job_total) + meter("Browser slots", inst.browser_busy, inst.browser_total)
        : '<p class="fo-note">No instances reported by this lane.</p>'}
      <button class="fo-link" id="orbitOpenLane" type="button" ${stale ? "disabled" : ""}>View lane details ${icon("arrow")}</button>`;
  }

  function drawJobs() {
    const signature = JSON.stringify([stale, liveJobs.map(j => [j.slot_id, j.lane_id, j.instance, j.workload, j.project])]);
    if (signature === lastJobs) return;
    lastJobs = signature;
    $("orbitJobTitle").textContent = stale ? "Jobs at last update" : "Active jobs";
    $("orbitJobCount").textContent = String(liveJobs.length);
    $("orbitJobs").innerHTML = liveJobs.length ? liveJobs.map(job => `
      <button class="fo-job" data-orbit-job="${esc(job.slot_id)}" ${stale || !job.slot_id ? "disabled" : ""}>
        <i class="fo-busy"></i><span>${esc(job.instance || job.lane_label || job.lane_id)}</span>
        <small>${esc(job.workload || job.project || job.kind || "Job")}</small>${icon("right")}
      </button>`).join("") : '<p class="fo-note">No jobs running.</p>';
  }

  function updateMarkup(id, html) {
    const el = $(id);
    if (el._orbitMarkup === html) return;
    el.innerHTML = html;
    el._orbitMarkup = html;
  }

  function drawControls(filtered, size) {
    const options = Object.entries(labels).map(([id, label]) => {
      const num = id === "all" ? filtered.length : filtered.filter(n => n.status === id).length;
      return `<button class="fo-button fo-${id}" data-orbit-filter="${id}" aria-pressed="${filter === id}" ${id === "other" ? 'title="Degraded, unavailable or unknown targets"' : ""}>
        ${id === "all" ? "" : "<i></i>"}<b>${num}</b> ${label}</button>`;
    }).join("");
    updateMarkup("orbitLegend", options);
    const map = mode === "map";
    $("orbitMap").setAttribute("aria-pressed", String(map));
    $("orbitList").setAttribute("aria-pressed", String(!map));
    $("orbitMotion").hidden = !map || !matches.length || reduce.matches || stale;
    updateMarkup("orbitMotion", paused ? icon("play") + "Resume motion" : icon("pause") + "Pause motion");
    root.classList.toggle("fo-paused", paused || stale);
    const back = group !== "all" ? `<button class="fo-link" data-orbit-group="all">${icon("back")} All groups</button> / ${groups[group].name} · ` : "";
    const paged = map && matches.length > size;
    const start = page * size;
    const num = paged
      ? (start + 1) + "–" + Math.min(start + size, matches.length) + " of " + plural(matches.length, "target")
      : matches.length === nodes.length ? plural(matches.length, "target") : matches.length + " of " + plural(nodes.length, "target");
    const pager = paged ? `<button class="fo-arrow" data-orbit-page="-1" aria-label="Previous page" ${page === 0 ? "disabled" : ""}>${icon("left")}</button>
      <button class="fo-arrow" data-orbit-page="1" aria-label="Next page" ${start + size >= matches.length ? "disabled" : ""}>${icon("right")}</button>` : "";
    updateMarkup("orbitCounter", `${back || icon("stack")}${num} ${pager}`);
    root.querySelector(".fo-hint").hidden = Boolean(back || pager || !matches.length);
    $("orbitPrev").disabled = $("orbitNext").disabled = matches.length < 2;
    $("orbitFocus").hidden = !selected;
    if (selected) {
      const focus = group === "all" ? icon("orbit") + "Focus on " + groups[selected.g].name : icon("back") + "Show all groups";
      updateMarkup("orbitFocus", focus);
    }
  }

  function render() {
    if (!data || !nodes.length) return;
    const active = document.activeElement;
    const focus = root.contains(active) ? active : null;
    const q = search.value.trim().toLowerCase();
    const scope = nodes.filter(n => !q || n.terms.includes(q));
    const filtered = scope.filter(n => group === "all" || group === n.g);
    matches = filtered.filter(n => filter === "all" || filter === n.status);
    const size = pageSize();
    const selectedIndex = matches.findIndex(n => n.key === selected?.key);
    if (selectedIndex < 0) {
      selected = matches.find(n => n.status === "busy") || matches[0] || null;
    } else {
      selected = matches[selectedIndex];
    }
    page = Math.floor(Math.max(0, matches.indexOf(selected)) / size);
    const visible = mode === "list" ? matches : matches.slice(page * size, (page + 1) * size);
    const signature = JSON.stringify([
      mode, group, stale, selected?.key, data.host?.hostname,
      scope.map(n => n.g), visible.map(n => [
        n.key, n.g, n.name, n.label, n.lane.label,
        n.instance?.job_busy, n.instance?.job_total,
      ]),
    ]);
    if (lastStage !== signature) {
      lastStage = signature;
      const scroll = stage.querySelector(".fo-list")?.scrollTop || 0;
      stage.classList.toggle("fo-listing", mode === "list");
      if (!matches.length) {
        stage.innerHTML = '<div class="fo-empty"><h2>No matching targets</h2><button class="fo-link" id="orbitClear">Clear filters</button></div>';
      } else {
        stage.innerHTML = mode === "map" ? drawMap(visible, scope) : drawList(visible);
      }
      if (scroll && stage.querySelector(".fo-list")) stage.querySelector(".fo-list").scrollTop = scroll;
      updateMarkup("orbitGroups", mode === "map" && matches.length ? groupButtons(scope, true) : "");
    }
    drawControls(filtered, size);
    updateMarkup("orbitSelection", details(selected));
    drawJobs();
    if (focus && !focus.isConnected) {
      // Keep keyboard position through an SSE update, even if the list reordered.
      const key = Object.keys(focus.dataset).find(k => k.startsWith("orbit"));
      const replacement = focus.id ? $(focus.id) : key && [...root.querySelectorAll('button, [role="button"]')]
        .find(el => el.dataset[key] === focus.dataset[key] && el.getClientRects().length);
      (replacement || search).focus({ preventScroll: true });
    }
  }

  function update(snapshot, offline) {
    stale = offline;
    data = snapshot;
    liveJobs = snapshot?.active_jobs || [];
    nodes = snapshot ? targets(snapshot) : [];
    const ready = nodes.length > 0;
    $("orbitLayout").hidden = !ready;
    $("orbitCount").hidden = !snapshot;
    $("orbitCount").textContent = plural(nodes.length, "target");
    $("orbitCount").title = "Provider instances, pool profiles and lanes without reported instances.";
    search.disabled = !ready;
    const message = !snapshot ? (stale ? "Fleet unavailable. Waiting for a fresh snapshot." : "Loading fleet…")
      : stale ? "Last known fleet · Updates interrupted. Status and capacity may be stale."
      : !ready ? "No compute lanes configured." : "";
    $("orbitMessage").hidden = !message;
    updateMarkup("orbitMessage", message + (snapshot && !ready && !stale ? ' <button class="fo-link" id="orbitProviders">Browse providers</button>' : ""));
    if (!ready) {
      stage.replaceChildren();
      $("orbitJobs").replaceChildren();
      lastStage = lastJobs = "";
      selected = null;
      matches = [];
      return;
    }
    if (group !== "all" && !nodes.some(n => n.g === group)) group = "all";
    render();
  }

  function clearFilters() {
    group = filter = "all";
    search.value = "";
  }
  function focusGroup(key) {
    clearFilters();
    group = key;
    render();
    if (innerWidth <= 1040) stage.scrollIntoView({ block: "center" });
  }
  function showRouting() {
    $("routerTitle").focus({ preventScroll: true });
    $("routingControls").scrollIntoView({ block: "start", behavior: "instant" });
  }
  function revealRow() {
    const list = stage.querySelector(".fo-list");
    const row = list?.querySelector('[aria-pressed="true"]');
    if (row) list.scrollTop = row.offsetTop - list.offsetTop - list.clientHeight / 2;
  }
  function choose(n, visit = false) {
    if (!n) return;
    selected = n;
    render();
    if (visit && innerWidth <= 1040) {
      $("orbitInspector").focus({ preventScroll: true });
      $("orbitInspector").scrollIntoView({ block: "start" });
    }
  }

  root.insertAdjacentHTML("afterbegin", `<svg width="0" height="0" class="fo-defs" aria-hidden="true">${defs}</svg>`);
  $("orbitRouting").addEventListener("click", showRouting);
  root.addEventListener("click", event => {
    const el = event.target.closest('button, [data-orbit-node]');
    if (!el || el.disabled) return;
    const { orbitNode, orbitFilter, orbitGroup, orbitPage, orbitJob } = el.dataset;
    if (orbitNode) return choose(matches.find(n => n.key === orbitNode), true);
    if (orbitJob && !stale) return openJob(orbitJob);
    if (orbitGroup != null) return focusGroup(orbitGroup === "all" ? "all" : Number(orbitGroup));
    if (orbitPage) return choose(matches[(page + Number(orbitPage)) * pageSize()]);
    if (orbitFilter) {
      filter = orbitFilter;
      render();
      return;
    }
    switch (el.id) {
      case "orbitOpenLane":
        if (!stale && selected) openLane(selected.lane.id);
        return;
      case "orbitProviders": showProviders(); return;
      case "orbitClear": clearFilters(); render(); search.focus(); return;
      case "orbitMap": mode = "map"; break;
      case "orbitList": mode = "list"; break;
      case "orbitFocus": return focusGroup(group === "all" ? selected.g : "all");
      case "orbitMotion": paused = !paused; break;
      case "orbitPrev":
      case "orbitNext": {
        const step = el.id === "orbitNext" ? 1 : -1;
        choose(matches[(matches.indexOf(selected) + step + matches.length) % matches.length]);
        revealRow();
        return;
      }
      default: return;
    }
    render();
    if (mode === "list") revealRow();
  });

  search.addEventListener("input", () => {
    group = filter = "all";
    if (search.value.trim()) mode = "list";
    render();
    const list = stage.querySelector(".fo-list");
    if (list) list.scrollTop = 0;
  });
  root.addEventListener("keydown", event => {
    const el = event.target;
    if (event.key === "Escape") {
      clearFilters();
      render();
      search.focus();
    } else if (el === search && event.key === "Enter" && matches.length) {
      const first = matches[0];
      clearFilters();
      mode = "map";
      choose(first);
      const chosen = stage.querySelector('[data-orbit-node][aria-pressed="true"]');
      chosen?.focus();
    } else if (el.matches("g[data-orbit-node]") && ["Enter", " "].includes(event.key)) {
      event.preventDefault();
      choose(matches.find(n => n.key === el.dataset.orbitNode), true);
    }
  });
  function tooltip(event) {
    const item = event.target.closest("g[data-orbit-node]");
    const tip = $("orbitTip");
    if (!item || !tip || event.pointerType === "touch") return;
    const n = matches.find(n => n.key === item.dataset.orbitNode);
    if (!n) return;
    const a = item.getBoundingClientRect(), b = stage.getBoundingClientRect();
    tip.innerHTML = `${esc(n.name)} ${displayStatus(n)}`;
    tip.hidden = false;
    const edge = tip.offsetWidth / 2 + 8;
    tip.style.left = Math.max(edge, Math.min(b.width - edge, a.left + a.width / 2 - b.left)) + "px";
    tip.style.top = (a.top - b.top > tip.offsetHeight + 10 ? a.top - b.top - tip.offsetHeight - 6 : a.bottom - b.top + 6) + "px";
  }
  stage.addEventListener("pointerover", tooltip);
  stage.addEventListener("focusin", tooltip);
  for (const type of ["pointerout", "focusout"]) {
    stage.addEventListener(type, () => { if ($("orbitTip")) $("orbitTip").hidden = true; });
  }
  reduce.addEventListener("change", render);
  if (typeof ResizeObserver !== "undefined") {
    let size;
    new ResizeObserver(() => {
      if (stage.clientWidth && size !== pageSize()) {
        size = pageSize();
        render();
      }
    }).observe(stage);
  }
  return {
    update, showRouting,
    inspectLane(id) {
      clearFilters();
      choose(nodes.find(n => n.lane.id === id));
      root.scrollIntoView({ block: "start" });
    },
  };
};
