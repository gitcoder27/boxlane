(() => {
"use strict";

// An isometric depiction of the job stages. All data labels are HTML below the art.
function illustration(phase, failed = false){
 const noRoute = phase < 2, complete = phase === 3, running = phase === 2;
 const idle = phase < 0;
 const repeat=(n,f)=>Array.from({length:n},(_,i)=>f(i)).join('');
 const grad=(name,colors,dir='x2="100%" y2="100%"')=>'<linearGradient id="'+name+'" '+dir+'>'+colors.map((c,i)=>'<stop offset="'+100*i/(colors.length-1)+'%" stop-color="'+c+'"/>').join('')+'</linearGradient>';
 const defs='<defs>'+
  grad('titanium',['#6a7079','#3f444c','#2a2e34','#545861'])+grad('top',['#4f555e','#373b45','#282c32'])+
  grad('near',['#393e46','#202329','#121416'])+grad('far',['#141619','#24262a','#111316'])+
  grad('glass',['#32363d','#1a1c20','#101113'])+grad('shine',['#fff9e1','#ffd193','#ff9d32'])+
  grad('orange',['#ffc056','#ff8523','#d6520d'])+grad('side',['#e37918','#a53c0d','#5c2508'])+
  grad('silver',['#d1d2d5','#8a909c','#4e5359'])+grad('copper',['#fbb761','#ae722b','#4a2d0a'])+
  '<radialGradient id="fade"><stop stop-color="#ffa43f" stop-opacity=".45"/><stop offset=".4" stop-color="#ff8115" stop-opacity=".17"/><stop offset="1" stop-color="#ec6812" stop-opacity="0"/></radialGradient>'+
  '<radialGradient id="black"><stop stop-color="#000" stop-opacity=".75"/><stop offset="1" stop-color="#060708" stop-opacity="0"/></radialGradient>'+
  '<filter id="glow" x="-100%" y="-400%" width="300%" height="900%"><feGaussianBlur stdDeviation="3"/></filter>'+
  '<pattern id="pips" width="8" height="8" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r=".65" fill="#ffcf8a" opacity=".56"/></pattern></defs>';
 const unit=(x,y,body,attr='')=>'<g transform="translate('+x+' '+y+')" '+attr+'>'+body+'</g>';
 const path=(d,fill,stroke,width=1,attr='')=>'<path d="'+d+'" fill="'+ (fill ? (fill[0]==='#'||fill==='none'?fill:'url(#'+fill+')'):'none')+'" stroke="'+(stroke||'none')+'" stroke-width="'+width+'" '+attr+'/>';
 const line=(d,c,width=1,attr='')=>path(d,null,c,width,attr);
 const diamond=(w,h)=>'M-'+w+' 0L0 -'+h+' '+w+' 0 0 '+h+'Z';
 const halo=(x,y,rx,ry,fill,op)=>'<ellipse cx="'+x+'" cy="'+y+'" rx="'+rx+'" ry="'+ry+'" fill="url(#'+fill+')" opacity="'+op+'"/>';
 function slab(w,h,d,mode='dark'){
  let gold=mode==='gold',hot=mode==='hot',s=gold?'#ffb347':hot?'#a36928':'#595d65';
  return path('M-'+w+' 0L0 '+h+'v'+d+'L-'+w+' '+d+'Z',gold?'orange':'near',s,.6)+
  path('M0 '+h+'L'+w+' 0v'+d+'L0 '+(h+d)+'Z',gold?'side':'far',hot?'#65431c':'#35383e',.8)+
  path(diamond(w,h),gold?'shine':hot?'copper':'top',gold?'#ffdda5':hot?'#ffad44':'#767a82',1)+
  line('M-'+w+' .2L0 '+(h+.2)+' '+w+' .2',gold?'#fff2c8':hot?'#ffd38b':'#989ea9',.9);
 }
 function socket(x,active,ghost=false){
  let base=halo(0,14,86,37,'black',.9)+(active?halo(0,-13,117,86,'fade',.9):'');
  if(ghost) return unit(x,112,base+path(diamond(64,31),'#232529','#666970',1,'stroke-dasharray="4 4"')+line(diamond(46,22),'#767981',1,'stroke-dasharray="3 4"')+line('M-64 0v9L0 40 64 9V0M0 31v9','#565b61',1,'stroke-dasharray="4 4"'));
  base+=unit(0,4,slab(64,30,7))+unit(0,-1,slab(64,30,4,active?'hot':'dark'))+
   unit(0,-2,line(diamond(56,26),active?'#ffd492':'#777e88',.9)+
   path(diamond(48,22),'glass',active?'#ffb04a':'#16171a'))+
   repeat(7,i=>line('M'+(-49+5*i)+' '+(14+2.345*i)+'l1 .5',active?'#ffb34e':'#959aa1',1.5))+
   unit(0,4,line('M20 21l23-11',active?'#fff4c4':'#ffc169',2)+line('M20 21l23-11','#ff9010',4,'filter="url(#glow)"'));
  return unit(x,111,base);
 }
 function terminal(x){
  let top=path('M-34 32l8-5L43 60l-8 5Z','silver','#9ca1a7')+
   path('M35 65l8-5v48l-8 5Z','far','#80858d')+
   '<g transform="matrix(1 .473 0 1 -35 32)"><rect width="70" height="49" rx="3" fill="url(#titanium)" stroke="#b7bbc3"/><rect x="3" y="3" width="64" height="42" rx="1.8" fill="url(#glass)" stroke="#131416"/>'+
   line('M4 12h62','#51555e')+repeat(3,i=>'<circle cx="'+(9+i*5)+'" cy="8" r="1.1" fill="'+(i===0?'#ffb652':'#888e99')+'"/>')+
   line('m12 21 7 6-7 6M23 34h10','#ffe0ae',2.7)+line('M39 24h17M39 29h11M39 34h15','#717780',1.6)+'</g>';
  return unit(x,0,unit(0,103,slab(37,17,3))+unit(0,95,slab(10,5,5))+unit(0,-8,top));
 }
 function rack(x){
  let obj=repeat(3,k=>unit(0,93-20*k,slab(43,20,13)+
   repeat(6,i=>line('M'+(-36+3*i)+' '+(7+1.4*i)+'v5','#131519',1.8))+
   line('M-12 21l6 2.8','#fada9a',2)+line('M6 23l28-13','#ff9e2c',1.5)+line('M6 23l28-13','#ff8e23',3,'filter="url(#glow)"')+
   line(diamond(36,16.5),'#7b8189',.8)));
  return unit(x,0,obj+unit(0,53,path(diamond(18,8.5),'near','#8e9399')+line('M-7 -1l7 3 8-4M1 5l6-3','#ffc066',1.6)));
 }
 function chip(x,active){
  const dark=active?'#85400c':'#52545a',light=active?'#ffde9b':'#7c838e';
  let pins='<g transform="matrix(1 .47 -1 .47 0 58)">'+repeat(9,i=>
   line('M'+(4+4*i)+' -7v6M'+(4+4*i)+' 40v6M-7 '+(4+i*4)+'h6M40 '+(4+i*4)+'h6',active?'#ffc366':'#747985',1.8))+'</g>';
  let block=unit(0,98,slab(46,22,6,active?'hot':'dark'))+unit(0,91,slab(43,20,6))+
   line('M-37 89L0 107 37 89',light,1.3)+
   unit(0,82,slab(41,19,6,active?'gold':'dark'))+unit(0,74,slab(44,21,7))+
   pins+unit(0,54,slab(35,16.5,16,active?'gold':'dark')+
   line('M-35 9 0 25.5 35 9',light,1.3)+
   line(diamond(28,13),dark,.8)+path(diamond(20,9.5),active?'orange':'glass',light,1.1)+
   path(diamond(9,4.3),active?'shine':'silver',light,1)+
   repeat(7,i=>line('M'+(-31+4.2*i)+' '+(8+1.98*i)+'v6',dark,1.6)));
  if(active)block+=halo(0,65,98,70,'fade',.58)+
   unit(0,0,line('M-35 79 0 95.5 35 79','#ff9416',5,'filter="url(#glow)"')+line('M-35 79 0 95.5 35 79','#fff4be',1.8),'class="rw-warm"')+
   unit(0,45,line(diamond(38,18),'#ffc877',.95)+line(diamond(38,18),'#ff9017',2,'filter="url(#glow)"'),'class="rw-scan"')+
   line('M-35 54V28M0 70V44M35 54V28M0 36V11','#ffbc63',.8,'stroke-dasharray="2 4" opacity=".6"')+
   path('M-36 28L0 10 36 28v21L0 68-36 50Z','pips');
  return unit(x,0,block,active?'':'opacity=".62"');
 }
 function result(x,done){
  const c=done ? (failed ? '#ff93a1' : '#94e1c3') : '#90949e';
  let doc='<g transform="matrix(1 .47 0 1 -24 34)">'+
   path('M0 0h34l14 14v45H0Z','glass',c,1.4)+line('M34 0v14h14M8 12h15M8 20h29M8 26h22',c,1.4)+
   (done?line(failed?'M15 33l15 15m0-15L15 48':'m15 40 6 6 12-12',c,2.6):repeat(3,i=>'<circle cx="'+(11+6*i)+'" cy="42" r="1.7" fill="'+c+'"/>'))+'</g>';
  return unit(x,0,line('M-17 33l32 15 14 20v55l-5 3M-24 34l7-1',c,1)+doc,done?'':'opacity=".78"');
 }
 function rail(x,powered,animated,delayed){
  let stripe=powered?'#ffae45':'#686d76';
  let body=repeat(2,i=>line('M43 '+(i===0?-10:10)+'H72l11 '+(i?6:-6)+'h48l11 '+(i?-6:6)+'h29',powered?'#ac6c2a':'#4c5057',1.1)+
   '<circle cx="107" cy="'+(i?-16:16)+'" r="2.1" fill="'+stripe+'"/>')+
   line('M45 0h124',stripe,1.45,powered?'':'stroke-dasharray="4 6"');
  if(powered)body+=line('M49 0h116','#ff830f',3,'filter="url(#glow)"')+
   line('M60 0h94','#ffcd75',1.2)+
   line('M90 4v-8m34 8v-8','#c28239',1);
  if(animated) body+=unit(36,0,unit(0,0,line('M-16 0h19','#ff9c29',5,'filter="url(#glow)"')+line('M-10 0h12','#fff3d6',2.5),'class="rw-wave '+(delayed?'rw-wave2':'')+'"'));
  return unit(x,111,body);
 }
 let art=rail(107,!noRoute,running,false)+rail(321,!noRoute,running,true)+rail(535,complete,false,false)+
  socket(107,false)+socket(321,false,noRoute)+socket(535,running,noRoute)+socket(749,complete,!complete)+terminal(107)+rack(321)+chip(535,running)+result(749,complete);
 return ('<svg viewBox="0 0 856 168" aria-hidden="true" fill="none" stroke-linecap="round" stroke-linejoin="round">'+defs+(idle ? '<g opacity=".63">'+art+'</g>' : art)+'</svg>')
   .replace(/id="/g, 'id="rw-svg-').replace(/url\(#/g, 'url(#rw-svg-');
}

// Dispatch is a read-only projection of the existing fleet snapshots. The
// active list and recorded event tail deliberately are not a queue.
window.createRunway = function createRunway({ $, esc, icons, providerIcon, jobIcon, duration, api, navigate, openJob, openEvent, openLane, openDrawer, showTopologySimulation }) {
  const labels = { running: "Running", passed: "Passed", failed: "Failed", unrouted: "Unrouted", unobserved: "No result" };
  const laneStates = { ready:"Ready", busy:"Busy", degraded:"Degraded", capped:"Capped", throttled:"Throttled", disabled:"Disabled", unconfigured:"Unconfigured" };
  const renderCache = new Map();
  let fleet = null, rows = [], selected = null, filter = "all", expanded = false, paused = false, selectionLocked = false;
  let offline = false;
  const routeIcon = $("rwSimButton").querySelector("svg").outerHTML;
  const set = (id, html) => {
    if (renderCache.get(id) === html) return;
    renderCache.set(id, html);
    $(id).innerHTML = html;
  };
  const plain = (id, contents) => {
    if ($(id).textContent !== contents) $(id).textContent = contents;
  };
  const activeKey = job => "running:" + JSON.stringify([job.slot_id, job.pid || job.started_epoch || "", job.cmd]);
  const laneName = id => fleet?.lanes?.find(l => l.id === id)?.label || id;
  const destination = row => row.status === "unrouted" ? "No lane" : (row.data.lane_label || laneName(row.data.lane_id) || row.data.provider || "Unknown lane");
  const labelFor = row => row.data.summary || row.data.cmd || "Job";
  const workNames = { browser:"Browser tests", build:"Build", test:"Tests", docker:"Docker job", job:"Job" };
  const traceTitle = row => [row.data.project, workNames[row.data.workload] || "Dispatch"].filter(Boolean).join(" · ");
  const origin = row => row.data.origin_label || "Unknown agent";
  const dateLabel = (ts, useTimeOnly = false) => {
    const d = new Date(Number(ts) * 1000);
    return ts && Number.isFinite(d.getTime()) ? (useTimeOnly ? d.toLocaleTimeString() : d.toLocaleString()) : "";
  };
  const statusTag = status => `<span class="rw-status rw-${status}">${status === "running" ? icons.pulse : status === "passed" ? icons.done : status === "failed" || status === "unrouted" ? icons.warn : icons.clock}${labels[status]}</span>`;
  const usd = new Intl.NumberFormat(undefined, {style:"currency", currency:"USD"});
  const recent = row => row.status !== "running" && row.status !== "unobserved";
  const isRouted = evt => Boolean(evt.lane_id && evt.lane_id !== "none") || Boolean(evt.provider && !["none","unknown"].includes(evt.provider));
  const elapsed = row => {
    const value = row.status === "running"
      ? row.data.started_epoch && fleet?.ts != null ? Number(fleet.ts) - Number(row.data.started_epoch) : null
      : recent(row) ? row.data.duration_sec : null;
    return value == null || !Number.isFinite(Number(value)) ? "—" : duration(value);
  };
  const skipped = data => (data.skipped || []).filter(s => s && s.lane_id && s.reason);
  function skipItem(data) {
    return skipped(data).map(s => `<li><span>Skipped ${esc(laneName(s.lane_id))}</span><span>${esc(s.reason)}</span></li>`).join("");
  }

  function explain(row) {
    const data = row.data, to = destination(row);
    if (row.status === "unobserved") return [ "Execution no longer reported", "The job is no longer in the active list. No matching result was recorded in this snapshot." ];
    if (data.pinned && row.status !== "unrouted") return [ `Why ${to}?`, `The job was pinned to ${to}. The router did not choose a different lane.` ];
    if (row.status === "unrouted") return [ "No lane selected", skipped(data).length ?
      "Boxlane didn’t assign a lane. The recorded skip reasons are shown below." : "Boxlane didn’t assign a lane. No reason was recorded for this attempt." ];
    if (skipped(data).length) return [ `Why ${to}?`, `Boxlane skipped one or more lanes before matching ${to}. Here’s what the router recorded.` ];
    return [ `Why ${to}?`, `Boxlane assigned this job to ${to}. No lane skips were recorded.` ];
  }

  function phases(row) {
    const to = row && destination(row);
    const routed = row && row.status !== "unrouted";
    const terminal = row && recent(row);
    const running = row?.status === "running";
    const phaseMeta = [
      ["Incoming", row ? origin(row) : "Waiting for work", row ? "done" : "pending"],
      ["Matched", to || "Not assigned", routed ? "done" : "pending"],
      [running ? "Running" : "Execution", !routed ? "Not started" : row.status === "unobserved" ? "No longer active" : running ? (row.data.instance || "In progress") : "Finished", running ? "current" : routed ? "done" : "pending"],
      ["Result", terminal ? labels[row.status] : row?.status === "unobserved" ? "Not recorded" : "Pending", terminal ? row.status === "passed" ? "done" : "error" : "pending"]
    ];
    return phaseMeta.map(([name, description, status], i) => `<li${running && i === 2 ? ' aria-current="step"' : ""}><span class="rw-phase rw-${status}">${status === "done" ? icons.done : status === "current" ? icons.pulse : status === "error" ? icons.warn : icons.pending}<span>${esc(name)}</span></span><span class="rw-phase-note">${esc(description)}</span></li>`).join("");
  }

  function paintTrace(animate = false) {
    const row = selected;
    const ready = Boolean(fleet), missing = !row;
    const live = row?.status === "running";
    const [title, reason] = missing
      ? [ "Routing decision", !ready ? offline ? "The view will update when Boxlane reconnects." : "Waiting for the fleet snapshot." : offline ? "No jobs found in the last available snapshot." : "When a job is detected or a result is recorded, select it here to see its route." ]
      : explain(row);
    plain("rwJobTitle", row ? traceTitle(row) : !ready ? offline ? "Fleet unavailable" : "Loading jobs…" : "No jobs to show");
    plain("rwProject", row?.data.worktree && row.data.worktree !== row.data.project ? row.data.worktree : "");
    set("rwStatus", row ? statusTag(row.status) : "");
    plain("rwDuration", row ? elapsed(row) : "");
    set("rwCommand", row && row.data.cmd ? icons.terminal + `<code>${esc(row.data.cmd)}</code>` : "");
    set("rwWhy", routeIcon + `<span>${esc(title)}</span>`);
    plain("rwReason", reason);
    const stamp = row ? dateLabel(live ? row.data.started_epoch : row.data.ts, true) : "";
    const time = stamp ? `<span class="mono">${esc(stamp)}</span>` : "";
    const routed = row && row.status !== "unrouted";
    set("rwEvents", row ? skipItem(row.data) + (routed ? `<li><span>Matched ${esc(destination(row))}</span><span>${esc(row.data.provider)}</span></li>` : "") +
      `<li><span>${live ? "Running" : labels[row.status]}${row.data.rc != null && row.status !== "unrouted" ? ` · exit ${esc(row.data.rc)}` : ""}</span>${time}</li>` : "");
    // Keep the SVG and its running animation alive across identical SSE updates.
    const stage = !row ? -1 : row.status === "unrouted" ? 0 : live ? 2 : row.status === "unobserved" ? 1 : 3;
    const trackState = `${stage}:${row?.status || ""}`;
    if (renderCache.get("rwTrackStage") !== trackState) {
      renderCache.set("rwTrackStage", trackState);
      $("rwTrack").innerHTML = illustration(stage, row?.status === "failed");
    }
    set("rwPhases", phases(row));
    $("rwMotion").hidden = !live;
    $("rwScene").classList.toggle("rw-lit", live);
    $("rwTraceButton").disabled = missing;
    if (animate && !paused) {
      const track = $("rwTrack");
      track.classList.remove("rw-reveal"); void track.offsetWidth; track.classList.add("rw-reveal");
    }
  }

  function paintLedger() {
    const visible = rows.filter(row => filter === "all" || (filter === "running" ? row.status === "running" : recent(row)));
    const shown = visible.slice(0, expanded ? visible.length : 4);
    // Only reconcile keyed rows (timers are patched separately). In particular a
    // focused row must not be replaced on an unrelated fleet tick.
    const list = $("rwJobs");
    if (list.querySelector(".rw-empty") && shown.length) list.replaceChildren();
    if (!shown.length) {
      const msg = !fleet ? offline ? "Unable to load jobs." : "Loading jobs…" : filter === "running" ? "No active jobs." : filter === "finished" ? "No recorded results." : "No recent jobs detected.";
      if (list.textContent !== msg) list.innerHTML = `<p class="rw-empty">${esc(msg)}</p>`;
    } else {
      const focused = document.activeElement;
      const hadFocus = list.contains(focused);
      const existing = new Map(Array.from(list.children, b => [b.dataset.rwRow, b]));
      shown.forEach((row, i) => {
        let b = existing.get(row.key);
        if (!b) {
          b = document.createElement("button");
          b.type = "button"; b.className = "rw-cols rw-row"; b.dataset.rwRow = row.key;
        }
        const to = destination(row), title = labelFor(row);
        const signature = JSON.stringify([title, origin(row), to, row.status, row.data.origin_id, row.data.provider]);
        if (b.dataset.signature !== signature) {
          b.dataset.signature = signature;
          b.innerHTML = `<span class="rw-row-label">${jobIcon(row.data.origin_id)}<span>${esc(title)}</span></span><span class="rw-row-agent">${esc(origin(row))}</span>
            <span class="rw-row-lane">${row.status === "unrouted" ? "" : providerIcon(row.data.provider)}<span>${esc(to)}</span></span>${statusTag(row.status)}<span class="rw-row-duration mono"></span>`;
        }
        const t = elapsed(row);
        b.querySelector(".rw-row-duration").textContent = t;
        b.setAttribute("aria-label", `Trace ${title}, ${origin(row)}, ${to}, ${labels[row.status]}`);
        b.title = row.data.cmd || title;
        b.setAttribute("aria-pressed", String(selected?.key === row.key));
        if (list.children[i] !== b) list.insertBefore(b, list.children[i] || null);
        existing.delete(row.key);
      });
      existing.forEach(b => b.remove());
      if (hadFocus && focused.isConnected && document.activeElement !== focused) focused.focus({preventScroll:true});
      else if (hadFocus && !focused.isConnected) document.querySelector(`[data-rw-filter="${filter}"]`)?.focus();
    }
    $("rwMore").hidden = visible.length <= 4;
    $("rwMore").setAttribute("aria-expanded", String(expanded && visible.length > 4));
    set("rwMore", expanded ? "Show fewer jobs" : `Show ${Math.max(0, visible.length - 4)} more jobs`);
  }

  function paintFleet() {
    const lanes = fleet?.lanes || [];
    const budget = fleet?.budgets;
    const count = rows.filter(row => row.status === "running").length;
    const runningInfo = fleet ? `<span>${icons.pulse}<b>${count}</b> active</span>` : "";
    const lastResultInfo = offline && fleet ? '<span class="rw-stale">Showing last snapshot</span>' : "";
    set("rwMetrics", runningInfo + lastResultInfo);
    const metered = (budget?.items || []).filter(b => b.unit === "USD");
    if (metered.length && metered.every(b => b.used != null && b.cap > 0)) {
      const used = Number(budget.usd_used), cap = Number(budget.usd_cap);
      const ratio = Math.max(0, Math.min(100, (used / cap) * 100));
      set("rwBudget", `<svg aria-hidden="true" viewBox="0 0 40 40" fill="none" stroke-width="3.5"><circle cx="20" cy="20" r="16" class="rw-gauge-track"/><circle cx="20" cy="20" r="16" pathLength="100" class="rw-gauge-value" stroke-dasharray="${ratio} 100" stroke-linecap="round" transform="rotate(-90 20 20)"/></svg>
        <div><span>Metered lane spend</span><b>${usd.format(used)} <span>/ ${usd.format(cap)}</span></b></div>`);
    } else {
      set("rwBudget", budget?.items?.length ? `<div><span>Metered lanes</span><b>${budget.items.length} tracked</b></div>` : "");
    }
    const summary = ["ready","busy"].map(s => `<span><b>${lanes.filter(l => l.state === s).length}</b> ${laneStates[s].toLowerCase()}</span>`);
    const unavailable = lanes.filter(l => !["ready","busy"].includes(l.state)).length;
    if (unavailable) summary.push(`<span><b>${unavailable}</b> other</span>`);
    set("rwLaneSummary", lanes.length ? summary.join("") : "");
    $("rwLaneSummary").hidden = !lanes.length;
    plain("rwLaneCount", fleet ? String(lanes.length) : "");
    const focused = $("rwLanes").contains(document.activeElement) && document.activeElement.dataset.rwLane;
    set("rwLanes", lanes.length ? lanes.map(l => `<button type="button" class="rw-lane" data-rw-lane="${esc(l.id)}" aria-label="${esc(l.label)} lane details, ${esc(laneStates[l.state] || l.state)}">
      <span class="rw-lane-name">${providerIcon(l.provider)}<span>${esc(l.label)}</span></span><span class="rw-lane-state rw-lane-${esc(l.state)}">${esc(laneStates[l.state] || l.state)}</span></button>`).join("")
      : `<p class="rw-empty">${fleet ? "No compute lanes configured." : offline ? "Unable to load lanes." : "Loading lanes…"}</p>`);
    if (focused && !$("rwLanes").contains(document.activeElement)) {
      (Array.from($("rwLanes").querySelectorAll("button")).find(b => b.dataset.rwLane === focused) || $("rwTopologyButton")).focus({preventScroll:true});
    }
  }

  function update(next, isOffline = false) {
    offline = isOffline;
    fleet = next;
    const active = (fleet?.active_jobs || []).map(data => ({ data, key:activeKey(data), status:"running" }));
    const eventKeys = new Map();
    const events = (fleet?.recent_events || []).map(data => {
      const key = JSON.stringify([data.ts, data.lane_id, data.instance, data.cmd, data.cwd, data.rc]);
      const count = eventKeys.get(key) || 0;
      eventKeys.set(key, count + 1);
      return { data, key:`event:${key}:${count}`, status:!isRouted(data) ? "unrouted" : data.ok ? "passed" : "failed" };
    });
    rows = [...active, ...events];
    if (selected && selectionLocked) {
      const match = rows.find(row => row.key === selected.key);
      if (match) selected = match;
      else if (selected.status === "running" || selected.status === "unobserved") {
        // Recent events and active processes have no shared job ID. Retain
        // the last observed job but never guess a result from similar jobs.
        selected = { ...selected, status:"unobserved" };
      }
    } else selected = rows[0] || null;
    paintFleet(); paintTrace(); paintLedger();
  }

  function simulation() {
    const presets = [["test","Unit / build"], ["browser","Browser"], ["docker","Docker"]];
    const wl = selected?.data.workload;
    let preset = wl === "browser" || wl === "docker" ? wl : "test";
    let sequence = 0;
    const tabs = presets.map(([key, text]) => `<button type="button" class="rw-button" data-rw-preset="${key}" aria-pressed="${preset === key}">${text}</button>`).join("");
    const modal = openDrawer("Simulate route", "Preview only · no job is started", `
      <div class="rw-sim">
        <p>See which lane Boxlane would pick at the current limits and availability.</p>
        <div class="rw-presets" role="group" aria-label="Workload">${tabs}</div>
        <label class="rw-range-label" for="rwTimeout">Timeout <output id="rwTimeoutValue" for="rwTimeout">5 min</output></label>
        <input id="rwTimeout" type="range" min="60" max="1800" value="300" step="60">
        <div id="rwPrediction" role="status" aria-live="polite"></div>
        <button class="rw-button" type="button" id="rwSimTopology">Open in Topology</button>
      </div>`);
    const range = modal.querySelector("#rwTimeout"), prediction = modal.querySelector("#rwPrediction");
    const config = () => ({ browser:preset === "browser", docker:preset === "docker", timeout:Number(range.value) });
    const request = async () => {
      if (!prediction.isConnected || modal.closest("#detailModal")?.hidden) return;
      const seq = ++sequence;
      const c = config();
      modal.querySelector("#rwTimeoutValue").textContent = `${c.timeout/60} min`;
      prediction.textContent = "Checking eligible lanes…";
      const params = new URLSearchParams({browser:c.browser ? "1" : "0", docker:c.docker ? "1" : "0", timeout:String(c.timeout)});
      try {
        const result = await api(`/api/route/simulate?${params}`);
        if (seq !== sequence || !prediction.isConnected) return;
        prediction.innerHTML = `<h3>${result.selected_lane ? `Predicted lane: ${esc(laneName(result.selected_lane))}` : "No eligible lane"}</h3>
          ${result.reason ? `<p>${esc(result.reason)}</p>` : ""}<ul class="rw-events">${skipItem(result)}</ul>`;
      } catch (e) {
        if (seq === sequence && prediction.isConnected) prediction.textContent = "Route preview unavailable. Try adjusting the settings or reopen this panel.";
      }
    };
    let timer;
    const schedule = () => {
      ++sequence; clearTimeout(timer);
      modal.querySelector("#rwTimeoutValue").textContent = `${Number(range.value)/60} min`;
      prediction.textContent = "Checking eligible lanes…";
      timer = setTimeout(request, 160);
    };
    range.addEventListener("input", schedule);
    modal.querySelectorAll("[data-rw-preset]").forEach(b => b.addEventListener("click", () => {
      preset = b.dataset.rwPreset;
      modal.querySelectorAll("[data-rw-preset]").forEach(x => x.setAttribute("aria-pressed", String(x === b)));
      clearTimeout(timer); request();
    }));
    modal.querySelector("#rwSimTopology").addEventListener("click", () => {
      clearTimeout(timer); ++sequence; showTopologySimulation(config());
    });
    request();
  }

  $("rwJobs").addEventListener("click", e => {
    const row = rows.find(row => row.key === e.target.closest("[data-rw-row]")?.dataset.rwRow);
    if (!row) return;
    selected = row; selectionLocked = true; paintTrace(true); paintLedger();
    if (e.detail === 0 || matchMedia("(max-width: 720px)").matches || $("rwScene").getBoundingClientRect().top < 64) {
      $("rwJobTitle").focus({preventScroll:true});
      $("rwScene").scrollIntoView({block:"start", behavior:paused || matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
    }
  });
  $("rwLanes").addEventListener("click", e => {
    const lane = e.target.closest("[data-rw-lane]")?.dataset.rwLane;
    if (lane) openLane(lane);
  });
  $("rwMotion").innerHTML = icons.pause;
  $("rwMotion").onclick = () => {
    paused = !paused;
    $("rwScene").classList.toggle("rw-paused", paused);
    $("rwMotion").setAttribute("aria-pressed", String(paused));
    $("rwMotion").innerHTML = paused ? icons.play : icons.pause;
    const label = paused ? "Resume trace animation" : "Pause trace animation";
    $("rwMotion").setAttribute("aria-label", label); $("rwMotion").title = label;
  };
  $("rwMore").onclick = () => { expanded = !expanded; paintLedger(); };
  $("rwTraceButton").onclick = () => {
    if (selected?.status === "running") openJob(selected.data.slot_id);
    else if (selected && recent(selected)) openEvent(selected.data);
    else if (selected) openDrawer("Last observed job", "No result recorded", `<div class="rw-sim"><p>${esc(explain(selected)[1])}</p><p><code>${esc(selected.data.cmd)}</code></p></div>`);
  };
  $("rwHistoryButton").onclick = () => navigate("history");
  $("rwTopologyButton").onclick = () => navigate("topology");
  $("rwSimButton").onclick = simulation;
  document.querySelectorAll("[data-rw-filter]").forEach(b => b.addEventListener("click", () => {
    filter = b.dataset.rwFilter; expanded = false;
    document.querySelectorAll("[data-rw-filter]").forEach(el => el.setAttribute("aria-pressed", String(el === b)));
    paintLedger();
  }));
  return { update, simulation };
};
})();
