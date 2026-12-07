"""Safe in-memory interactive sandbox state for `boxlane ui --demo` (zero host shell execution)."""
from __future__ import annotations

import copy
import time
from typing import Any

from boxlane import __version__, gate, ledger
from boxlane.providers import list_catalog


class DemoSandbox:
    """Realistic 6-lane simulated Boxlane fleet safe for public online hosting."""

    def __init__(self) -> None:
        self.started_at = time.time()
        self.settings: dict[str, Any] = {
            "auto_offload_hooks": True,
            "default_timeout_sec": 600,
            "custom_offload_patterns": ["nx run-many"],
            "custom_local_patterns": ["prisma studio"],
        }
        self.lanes: list[dict[str, Any]] = [
            {
                "id": "instabox-1",
                "provider": "instabox",
                "label": "InstaBox Primary",
                "enabled": True,
                "box": "worker-eu-1",
                "max_timeout_sec": 600,
                "supports_docker": True,
                "supports_browser": True,
                "browser_slots": 1,
                "job_slots": 2,
                "min_runway_min": 10,
                "_specs": "4 vCPU AMD EPYC / 8 GiB RAM / 20 GiB /data",
                "_budget": {"ok": True, "label": "Unmetered", "used": None, "cap": None, "unit": "", "pct": None},
                "_latency_ms": 48,
            },
            {
                "id": "modal-burst",
                "provider": "modal",
                "label": "Modal Burst Pool",
                "enabled": True,
                "app_name": "boxlane-offload",
                "max_timeout_sec": 840,
                "supports_docker": False,
                "supports_browser": True,
                "browser_slots": 8,
                "job_slots": 8,
                "local_budget_usd_per_profile": 25.0,
                "_specs": "4 vCPU (2 phys) / 8 GiB RAM / persistent Volume",
                "_budget": {"ok": True, "label": "$6.40 / $50 mo", "used": 6.4, "cap": 50.0, "unit": "USD", "pct": 12.8},
                "_instances": ["primary", "overflow"],
                "_latency_ms": 112,
            },
            {
                "id": "freestyle-kvm",
                "provider": "freestyle",
                "label": "Freestyle KVM",
                "enabled": True,
                "vms": ["fs-offload-1", "fs-offload-2"],
                "max_timeout_sec": 1200,
                "supports_docker": True,
                "supports_browser": True,
                "browser_slots": 1,
                "job_slots": 2,
                "monthly_vcpu_hrs_cap": 180.0,
                "docker_reserve_vcpu_hrs": 20.0,
                "_specs": "4 vCPU AMD EPYC Milan / 8 GiB RAM / 32 GiB disk",
                "_budget": {"ok": True, "label": "24.6 / 180 vCPU-h mo", "used": 24.6, "cap": 180.0, "unit": "vCPU-h", "pct": 13.7},
                "_instances": ["fs-offload-1", "fs-offload-2"],
                "_latency_ms": 76,
            },
            {
                "id": "hetzner-ssh",
                "provider": "ssh",
                "label": "Hetzner AX42",
                "enabled": True,
                "host": "build.acme.dev",
                "user": "runner",
                "port": 22,
                "max_timeout_sec": 1800,
                "supports_docker": True,
                "supports_browser": True,
                "browser_slots": 1,
                "job_slots": 4,
                "_specs": "Any x86_64/ARM Linux host",
                "_budget": {"ok": True, "label": "Unmetered", "used": None, "cap": None, "unit": "", "pct": None},
                "_instances": ["build.acme.dev"],
                "_latency_ms": 29,
            },
            {
                "id": "e2b-firecracker",
                "provider": "e2b",
                "label": "E2B Sandboxes",
                "enabled": True,
                "sandboxes": ["boxlane-e2b-1", "boxlane-e2b-2"],
                "template": "boxlane-base",
                "max_timeout_sec": 1800,
                "supports_docker": False,
                "supports_browser": True,
                "browser_slots": 1,
                "job_slots": 2,
                "local_budget_usd": 85.0,
                "_specs": "4 vCPU / 8 GiB RAM Firecracker micro-VMs",
                "_budget": {"ok": True, "label": "$11.20 / $85", "used": 11.2, "cap": 85.0, "unit": "USD", "pct": 13.2},
                "_instances": ["boxlane-e2b-1", "boxlane-e2b-2"],
                "_latency_ms": 134,
            },
            {
                "id": "local",
                "provider": "local",
                "label": "Local Host",
                "enabled": True,
                "max_timeout_sec": 900,
                "supports_docker": True,
                "supports_browser": True,
                "browser_slots": 1,
                "job_slots": 2,
                "spillover_max_load": 3.0,
                "min_free_ram_gib": 1.5,
                "_specs": "Local CPU/RAM (flock gated)",
                "_budget": {"ok": True, "label": "Unmetered", "used": None, "cap": None, "unit": "", "pct": None},
                "_instances": ["host"],
                "_latency_ms": 1,
            },
        ]
        self.killed_demo_slots: set[str] = set()
        self.hooks = [
            {"id": "claude", "name": "Claude Code", "detected": True, "installed": True, "config_path": "~/.claude/settings.json"},
            {"id": "codex", "name": "Codex CLI", "detected": True, "installed": True, "config_path": "~/.codex/hooks.json"},
            {"id": "antigravity", "name": "Antigravity", "detected": True, "installed": True, "config_path": "~/.gemini/config/hooks.json"},
            {"id": "opencode", "name": "OpenCode", "detected": True, "installed": False, "config_path": "~/.config/opencode/boxlane-hook.json"},
        ]
        now = time.time()
        self.events: list[dict[str, Any]] = [
            {
                "v": 1, "ts": now - 140, "started": now - 178, "ended": now - 140, "duration_sec": 38.4, "wait_sec": 0.4,
                "lane_id": "freestyle-kvm", "provider": "freestyle", "instance": "fs-offload-1", "slot": 1, "stage_idx": 3,
                "workload": "docker", "rc": 0, "ok": True, "cwd": "/home/dev/payments-api", "project": "payments-api",
                "cmd": "docker compose run --rm integration-tests", "skipped": [{"lane_id": "modal-burst", "reason": "no Docker support"}],
                "pinned": False, "source": "claude-hook",
            },
            {
                "v": 1, "ts": now - 420, "started": now - 462, "ended": now - 420, "duration_sec": 42.1, "wait_sec": 0.6,
                "lane_id": "modal-burst", "provider": "modal", "instance": "primary", "slot": 2, "stage_idx": 2,
                "workload": "browser", "rc": 0, "ok": True, "cwd": "/home/dev/web-app", "project": "web-app",
                "cmd": "npx playwright test --workers=4", "skipped": [{"lane_id": "instabox-1", "reason": "busy"}],
                "pinned": False, "source": "codex-hook",
            },
            {
                "v": 1, "ts": now - 980, "started": now - 1004, "ended": now - 980, "duration_sec": 24.3, "wait_sec": 0.2,
                "lane_id": "instabox-1", "provider": "instabox", "instance": "worker-eu-1", "slot": 1, "stage_idx": 1,
                "workload": "build", "rc": 0, "ok": True, "cwd": "/home/dev/web-app", "project": "web-app",
                "cmd": "pnpm run build && pnpm run typecheck", "skipped": [], "pinned": False, "source": "claude-hook",
            },
            {
                "v": 1, "ts": now - 1850, "started": now - 1869, "ended": now - 1850, "duration_sec": 18.7, "wait_sec": 0.3,
                "lane_id": "hetzner-ssh", "provider": "ssh", "instance": "build.acme.dev", "slot": 1, "stage_idx": 4,
                "workload": "test", "rc": 1, "ok": False, "cwd": "/home/dev/rust-engine", "project": "rust-engine",
                "cmd": "cargo test --workspace", "skipped": [], "pinned": True, "source": "cli",
            },
            {
                "v": 1, "ts": now - 3100, "started": now - 3106, "ended": now - 3100, "duration_sec": 5.8, "wait_sec": 0.05,
                "lane_id": "local", "provider": "local", "instance": "host", "slot": 1, "stage_idx": 6,
                "workload": "test", "rc": 0, "ok": True, "cwd": "/home/dev/payments-api", "project": "payments-api",
                "cmd": "pytest tests/test_billing.py", "skipped": [], "pinned": True, "source": "local-test",
            },
            {
                "v": 1, "ts": now - 5400, "started": now - 5452, "ended": now - 5400, "duration_sec": 52.0, "wait_sec": 0.9,
                "lane_id": "e2b-firecracker", "provider": "e2b", "instance": "boxlane-e2b-1", "slot": 1, "stage_idx": 5,
                "workload": "browser", "rc": 0, "ok": True, "cwd": "/home/dev/marketing-site", "project": "marketing-site",
                "cmd": "npx playwright test e2e/checkout.spec.ts", "skipped": [{"lane_id": "instabox-1", "reason": "busy"}, {"lane_id": "modal-burst", "reason": "busy"}],
                "pinned": False, "source": "antigravity-hook",
            },
            {
                "v": 1, "ts": now - 8200, "started": now - 8231, "ended": now - 8200, "duration_sec": 31.2, "wait_sec": 0.3,
                "lane_id": "instabox-1", "provider": "instabox", "instance": "worker-eu-1", "slot": 1, "stage_idx": 1,
                "workload": "test", "rc": 0, "ok": True, "cwd": "/home/dev/payments-api", "project": "payments-api",
                "cmd": "pytest -q", "skipped": [], "pinned": False, "source": "claude-hook",
            },
            {
                "v": 1, "ts": now - 14200, "started": now - 14245, "ended": now - 14200, "duration_sec": 45.6, "wait_sec": 0.5,
                "lane_id": "modal-burst", "provider": "modal", "instance": "overflow", "slot": 1, "stage_idx": 2,
                "workload": "build", "rc": 0, "ok": True, "cwd": "/home/dev/web-app", "project": "web-app",
                "cmd": "next build", "skipped": [{"lane_id": "instabox-1", "reason": "low runway (6.2m < 10m)"}],
                "pinned": False, "source": "claude-hook",
            },
        ]

    def simulate(self, *, is_browser: bool = False, uses_docker: bool = False, timeout_sec: int = 300, pin_lane: str | None = None) -> dict[str, Any]:
        skipped: list[dict[str, Any]] = []
        for idx, l in enumerate(self.lanes, start=1):
            if pin_lane and l["id"] != pin_lane:
                continue
            if not l.get("enabled", True):
                skipped.append({"stage": idx, "lane_id": l["id"], "provider": l["provider"], "reason": "disabled"})
                continue
            if is_browser and not l.get("supports_browser", True):
                skipped.append({"stage": idx, "lane_id": l["id"], "provider": l["provider"], "reason": "no browser support"})
                continue
            if uses_docker and not l.get("supports_docker", False):
                skipped.append({"stage": idx, "lane_id": l["id"], "provider": l["provider"], "reason": "no Docker support"})
                continue
            if timeout_sec > int(l.get("max_timeout_sec", 600)):
                skipped.append({"stage": idx, "lane_id": l["id"], "provider": l["provider"], "reason": f"timeout {timeout_sec}s > {l['max_timeout_sec']}s"})
                continue
            insts = l.get("_instances") or [l.get("box") or l["id"]]
            return {
                "selected_lane": l["id"],
                "selected_stage": idx,
                "provider": l["provider"],
                "instance": insts[0],
                "skipped": skipped,
                "pinned": bool(pin_lane),
            }
        return {"selected_lane": None, "selected_stage": None, "provider": None, "instance": None, "skipped": skipped, "pinned": bool(pin_lane)}

    def fleet_snapshot(self) -> dict[str, Any]:
        from boxlane.slots import summarize_command

        catalog = list_catalog()
        meta_by_kind = {c["kind"]: c for c in catalog}
        lane_cards = []
        active_jobs = []
        now = time.time()

        demo_running_specs = [
            {
                "lane_id": "modal-burst",
                "instance": "primary",
                "kind": "browser",
                "slot": 1,
                "pid": 41208,
                "elapsed": 34,
                "project": "web-app",
                "worktree": "feat-checkout-flow",
                "origin_id": "claude",
                "origin_label": "Claude Code",
                "workload": "browser",
                "cwd": "/home/dev/web-app",
                "cmd": "npx playwright test e2e/checkout.spec.ts --workers=4",
                "skipped": [{"lane_id": "instabox-1", "reason": "slot busy"}],
            },
            {
                "lane_id": "modal-burst",
                "instance": "overflow",
                "kind": "job",
                "slot": 2,
                "pid": 41289,
                "elapsed": 19,
                "project": "marketing-site",
                "worktree": "feat-launch-hero",
                "origin_id": "codex",
                "origin_label": "Codex CLI",
                "workload": "build",
                "cwd": "/home/dev/marketing-site",
                "cmd": "pnpm run typecheck && pnpm run build",
                "skipped": [{"lane_id": "instabox-1", "reason": "same-repo busy"}],
            },
            {
                "lane_id": "freestyle-kvm",
                "instance": "fs-offload-1",
                "kind": "job",
                "slot": 1,
                "pid": 41312,
                "elapsed": 51,
                "project": "payments-api",
                "worktree": "main",
                "origin_id": "antigravity",
                "origin_label": "Antigravity",
                "workload": "docker",
                "cwd": "/home/dev/payments-api",
                "cmd": "docker compose run --rm integration-tests pytest -q",
                "skipped": [{"lane_id": "modal-burst", "reason": "no Docker support"}],
            },
        ]

        for idx, l in enumerate(self.lanes, start=1):
            meta = meta_by_kind.get(l["provider"], {})
            insts = l.get("_instances") or [l.get("box") or l["id"]]
            j_per = int(l.get("job_slots", 2))
            b_per = int(l.get("browser_slots", 1 if l.get("supports_browser", True) else 0))
            lane_label = l.get("label") or meta.get("name") or l["id"]
            inst_states = []
            lane_jobs = []
            j_busy_total = 0
            b_busy_total = 0

            for inst in insts:
                jobs = []
                jb = 0
                bb = 0
                if l.get("enabled", True):
                    for spec in demo_running_specs:
                        slot_id = f"{spec['lane_id']}:{spec['instance']}:{spec['kind']}:{spec['slot']}"
                        if spec["lane_id"] == l["id"] and spec["instance"] == inst and slot_id not in self.killed_demo_slots:
                            job_obj = {
                                "lane_id": l["id"],
                                "lane_label": lane_label,
                                "stage": idx,
                                "provider": l["provider"],
                                "instance": inst,
                                "kind": spec["kind"],
                                "slot": spec["slot"],
                                "pid": spec["pid"],
                                "started_epoch": round(now - spec["elapsed"], 1),
                                "cwd": spec["cwd"],
                                "project": spec["project"],
                                "worktree": spec["worktree"],
                                "origin_id": spec["origin_id"],
                                "origin_label": spec["origin_label"],
                                "workload": spec["workload"],
                                "cmd": spec["cmd"],
                                "summary": summarize_command(spec["cmd"]),
                                "skipped": spec["skipped"],
                                "slot_id": slot_id,
                            }
                            jobs.append(job_obj)
                            lane_jobs.append(job_obj)
                            active_jobs.append(job_obj)
                            if spec["kind"] == "browser":
                                bb += 1
                                jb += 1
                            else:
                                jb += 1
                j_busy_total += jb
                b_busy_total += bb
                inst_states.append({
                    "instance": inst,
                    "browser_busy": bb,
                    "browser_total": b_per,
                    "job_busy": jb,
                    "job_total": j_per,
                    "any_busy": (jb > 0 or bb > 0),
                    "jobs": jobs,
                    "health": {"ok": True, "tripped": False},
                })
            state = "disabled" if not l.get("enabled", True) else ("busy" if (j_busy_total > 0 or b_busy_total > 0) else "ready")
            clean_cfg = {k: v for k, v in l.items() if not k.startswith("_")}
            creds = {}
            if l["provider"] == "ssh":
                creds = {"host": {"set": True, "value": l.get("host", "build.acme.dev")}, "user": {"set": True, "value": l.get("user", "runner")}}
            elif l["provider"] != "local":
                creds = {"api_key": {"set": True, "preview": f"{l['provider'][:3]}_••••demo"}}
            lane_cards.append({
                "stage": idx,
                "id": l["id"],
                "provider": l["provider"],
                "label": lane_label,
                "enabled": bool(l.get("enabled", True)),
                "state": state,
                "ready_reason": "",
                "configured": True,
                "config_reason": "Demo sandbox ready",
                "specs": l.get("_specs") or meta.get("specs", ""),
                "pricing": meta.get("pricing", ""),
                "category": meta.get("category", "cloud-vm"),
                "supports_docker": bool(l.get("supports_docker", False)),
                "supports_browser": bool(l.get("supports_browser", True)),
                "supports_provision": bool(meta.get("supports_provision", False)),
                "supports_pause": bool(meta.get("supports_pause", False)),
                "supports_prune": bool(meta.get("supports_prune", False)),
                "max_timeout_sec": int(l.get("max_timeout_sec", 600)),
                "slots": {
                    "job_busy": j_busy_total,
                    "job_total": j_per * len(insts),
                    "browser_busy": b_busy_total,
                    "browser_total": b_per * len(insts),
                },
                "budget": l.get("_budget") or {"ok": True, "label": "Unmetered", "used": None, "cap": None, "unit": "", "pct": None},
                "instances": inst_states,
                "active_jobs": lane_jobs,
                "credentials": creds,
                "config": clean_cfg,
            })

        metered = []
        usd_used = 0.0
        usd_cap = 0.0
        for lc in lane_cards:
            b = lc["budget"]
            if b.get("cap") is not None:
                metered.append({
                    "lane_id": lc["id"], "label": lc["label"], "provider": lc["provider"],
                    "used": b["used"], "cap": b["cap"], "unit": b["unit"], "pct": b["pct"], "text": b["label"], "ok": b["ok"],
                })
                if b["unit"] == "USD":
                    usd_used += float(b["used"] or 0.0)
                    usd_cap += float(b["cap"] or 0.0)

        origin_map = {
            "claude-hook": ("claude", "Claude Code"),
            "codex-hook": ("codex", "Codex CLI"),
            "antigravity-hook": ("antigravity", "Antigravity"),
            "demo-playground": ("playground", "Playground"),
        }
        recent_events = []
        for e in self.events[:6]:
            oid, olabel = origin_map.get(str(e.get("source") or ""), ("cli", "Local CLI"))
            recent_events.append({
                "ts": e["ts"],
                "ok": bool(e["ok"]),
                "rc": int(e["rc"]),
                "duration_sec": float(e["duration_sec"]),
                "lane_id": e["lane_id"],
                "provider": e["provider"],
                "instance": e["instance"],
                "workload": e["workload"],
                "project": e["project"],
                "worktree": "",
                "origin_id": oid,
                "origin_label": olabel,
                "summary": summarize_command(e["cmd"]),
                "cmd": e["cmd"],
                "cwd": e["cwd"],
                "skipped": e.get("skipped") or [],
                "pinned": bool(e.get("pinned", False)),
                "source": e.get("source") or "",
            })
        cloud_runs = sum(1 for e in self.events if e["provider"] != "local")
        cpu_saved = sum(float(e["duration_sec"]) for e in self.events if e["provider"] != "local")

        return {
            "version": __version__,
            "demo": True,
            "ts": round(now, 2),
            "host": {
                "hostname": "demo-workstation",
                "os": "linux",
                "arch": "x86_64",
                "cores": 8,
                "load": [0.84, 0.92, 0.78],
                "load_status": "ok",
                "mem_total_gib": 32.0,
                "mem_available_gib": 21.4,
                "mem_used_pct": 33.1,
                "psi": {"avg10": 0.0, "avg60": 0.1, "avg300": 0.2},
            },
            "settings": copy.deepcopy(self.settings),
            "lanes": lane_cards,
            "active_jobs": active_jobs,
            "recent_events": recent_events,
            "recent_stats": {
                "window_runs": len(self.events),
                "cloud_runs": cloud_runs,
                "local_runs": len(self.events) - cloud_runs,
                "offload_pct": round(100.0 * cloud_runs / len(self.events), 1) if self.events else None,
                "cpu_saved_sec": round(cpu_saved, 1),
                "ok_runs": sum(1 for e in self.events if e["ok"]),
            },
            "hooks_summary": [
                {"id": h["id"], "name": h["name"], "detected": bool(h.get("detected")), "installed": bool(h.get("installed"))}
                for h in self.hooks
            ],
            "scenarios": {
                "job": self.simulate(is_browser=False, uses_docker=False, timeout_sec=300),
                "browser": self.simulate(is_browser=True, uses_docker=False, timeout_sec=300),
                "docker": self.simulate(is_browser=False, uses_docker=True, timeout_sec=300),
                "long": self.simulate(is_browser=False, uses_docker=False, timeout_sec=720),
                "xlong": self.simulate(is_browser=False, uses_docker=False, timeout_sec=1000),
            },
            "budgets": {"items": metered, "usd_used": round(usd_used, 2), "usd_cap": round(usd_cap, 2)},
            "catalog": catalog,
        }

    def history_summary(
        self,
        *,
        range_sec: float = 21600.0,
        provider: str | None = None,
        lane_id: str | None = None,
        status: str | None = None,
        workload: str | None = None,
        source: str | None = None,
        q: str | None = None,
        limit: int = 120,
    ) -> dict[str, Any]:
        cutoff = time.time() - range_sec
        q_low = (q or "").strip().lower()
        evs = []
        for e in self.events:
            if e["ts"] < cutoff:
                continue
            if provider and e["provider"] != provider:
                continue
            if lane_id and e["lane_id"] != lane_id:
                continue
            if status == "ok" and not e["ok"]:
                continue
            if status == "failed" and e["ok"]:
                continue
            if workload and e["workload"] != workload:
                continue
            if source and e["source"] != source:
                continue
            if q_low and q_low not in f"{e['cmd']} {e['project']} {e['lane_id']}".lower():
                continue
            evs.append(e)
        evs.sort(key=lambda x: x["ts"], reverse=True)
        total = len(evs)
        ok_cnt = sum(1 for e in evs if e["ok"])
        spill = sum(1 for e in evs if e.get("skipped"))
        cloud_runs = sum(1 for e in evs if e["provider"] != "local")
        local_runs = total - cloud_runs
        cloud_dur = sum(float(e["duration_sec"]) for e in evs if e["provider"] != "local")
        tot_dur = sum(float(e["duration_sec"]) for e in evs)
        by_wl: dict[str, int] = {}
        by_lane: dict[str, dict[str, Any]] = {}
        for e in evs:
            wl = e["workload"]
            by_wl[wl] = by_wl.get(wl, 0) + 1
            lid = e["lane_id"]
            if lid not in by_lane:
                by_lane[lid] = {"lane_id": lid, "provider": e["provider"], "count": 0, "ok": 0, "failed": 0, "total_duration_sec": 0.0}
            rec = by_lane[lid]
            rec["count"] += 1
            rec["ok"] += 1 if e["ok"] else 0
            rec["failed"] += 0 if e["ok"] else 1
            rec["total_duration_sec"] = round(rec["total_duration_sec"] + float(e["duration_sec"]), 1)
        shares = []
        for rec in sorted(by_lane.values(), key=lambda r: r["count"], reverse=True):
            rec["pct"] = round(100.0 * rec["count"] / total, 1) if total else 0.0
            rec["avg_duration_sec"] = round(rec["total_duration_sec"] / rec["count"], 2) if rec["count"] else 0.0
            shares.append(rec)
        return {
            "range_sec": range_sec,
            "total": total,
            "ok": ok_cnt,
            "failed": total - ok_cnt,
            "success_rate": round(100.0 * ok_cnt / total, 1) if total else None,
            "spillovers": spill,
            "cloud_runs": cloud_runs,
            "local_runs": local_runs,
            "offload_pct": round(100.0 * cloud_runs / total, 1) if total else 0.0,
            "local_cpu_saved_sec": round(cloud_dur, 1),
            "total_duration_sec": round(tot_dur, 1),
            "avg_duration_sec": round(tot_dur / total, 2) if total else 0.0,
            "by_workload": by_wl,
            "lane_shares": shares,
            "timeline": ledger._build_timeline(evs, range_sec),
            "events": evs[:limit],
        }

    def run_simulated(self, cmd: str, *, pin_lane: str | None = None, is_browser: bool = False, uses_docker: bool = False, timeout_sec: int = 60) -> dict[str, Any]:
        wl = ledger.classify_workload(cmd, is_browser=is_browser)
        sim = self.simulate(is_browser=is_browser or wl == "browser", uses_docker=uses_docker or wl == "docker", timeout_sec=timeout_sec, pin_lane=pin_lane)
        lid = sim["selected_lane"] or "local"
        prov = sim["provider"] or "local"
        inst = sim["instance"] or "host"
        stdout = (
            f"\x1b[32m[demo]\x1b[0m Simulated execution on \x1b[1m{lid}\x1b[0m ({prov}:{inst})\n"
            f"$ {cmd}\n"
            f"Linux {inst} 6.8.0-boxlane #1 SMP x86_64 GNU/Linux\n"
            f"4 vCPU · 8.0 GiB RAM · warm cache hit\n"
            f"\x1b[32m✓ Completed cleanly in interactive demo sandbox (0 host commands executed)\x1b[0m\n"
        )
        now = time.time()
        self.events.insert(0, {
            "v": 1, "ts": round(now, 2), "started": round(now - 0.42, 2), "ended": round(now, 2),
            "duration_sec": 0.42, "wait_sec": 0.04, "lane_id": lid, "provider": prov, "instance": inst,
            "slot": 1, "stage_idx": sim["selected_stage"], "workload": wl, "rc": 0, "ok": True,
            "cwd": "/workspace/demo-repo", "project": "demo-repo", "cmd": cmd[:280],
            "skipped": sim["skipped"], "pinned": bool(pin_lane), "source": "demo-playground",
        })
        return {
            "ok": True, "rc": 0, "lane_id": lid, "provider": prov, "instance": inst,
            "duration_sec": 0.42, "stdout": stdout, "stderr": "", "reason": "",
            "skipped": sim["skipped"],
        }
