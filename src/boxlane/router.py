"""Multi-lane compute router, failover cascade engine, and fleet snapshot builder."""
from __future__ import annotations

import pathlib
import sys
import time
from typing import Any

from boxlane import __version__, config, gate, health, ledger, platform as bl_platform, slots
from boxlane.providers import get_driver, list_catalog
from boxlane.providers.base import RunRequest, RunResult
from boxlane.security import redacted_credentials_summary


def detect_flags(cmd: str, explicit_browser: bool = False, explicit_docker: bool = False) -> tuple[bool, bool]:
    wl = ledger.classify_workload(cmd, is_browser=explicit_browser)
    is_browser = explicit_browser or wl == "browser"
    uses_docker = explicit_docker or wl == "docker"
    return is_browser, uses_docker


def lane_skip_reason(
    lane: dict[str, Any],
    *,
    is_browser: bool,
    uses_docker: bool,
    timeout_sec: int,
    allow_local: bool = True,
    pin_lane: str | None = None,
) -> str | None:
    if pin_lane and lane["id"] != pin_lane:
        return f"pinned to {pin_lane}"
    if not lane.get("enabled", True):
        return "disabled"
    provider = str(lane.get("provider") or "")
    if provider == "local" and not allow_local and not pin_lane:
        return "local fallback disabled"
    if get_driver(provider) is None:
        return f"unknown provider `{provider}`"
    if is_browser and not lane.get("supports_browser", True):
        return "no browser support"
    if uses_docker and not lane.get("supports_docker", False):
        return "no Docker support"
    max_t = int(lane.get("max_timeout_sec", 600))
    if timeout_sec > max_t:
        return f"timeout {timeout_sec}s > {max_t}s"
    return None


def _call_check_ready(
    drv: Any,
    lane: dict[str, Any],
    *,
    is_browser: bool,
    uses_docker: bool,
    cwd: str,
    non_blocking: bool = False,
) -> tuple[bool, str, str | None]:
    if non_blocking and getattr(drv.meta, "kind", "") == "instabox":
        try:
            return drv.check_ready(lane, is_browser=is_browser, uses_docker=uses_docker, cwd=cwd, non_blocking=True)
        except TypeError:
            pass
    return drv.check_ready(lane, is_browser=is_browser, uses_docker=uses_docker, cwd=cwd)


def simulate_route(
    lanes: list[dict[str, Any]],
    *,
    is_browser: bool = False,
    uses_docker: bool = False,
    timeout_sec: int = 300,
    cwd: str = "",
    pin_lane: str | None = None,
    non_blocking: bool = False,
) -> dict[str, Any]:
    """Dry-run routing decision for a workload scenario (used by CLI & live topology UI)."""
    skipped: list[dict[str, Any]] = []
    for idx, lane in enumerate(lanes, start=1):
        why = lane_skip_reason(
            lane,
            is_browser=is_browser,
            uses_docker=uses_docker,
            timeout_sec=timeout_sec,
            pin_lane=pin_lane,
        )
        if why:
            if not pin_lane:
                skipped.append({"stage": idx, "lane_id": lane["id"], "provider": lane["provider"], "reason": why})
            continue
        drv = get_driver(lane["provider"])
        if drv is None:
            skipped.append({"stage": idx, "lane_id": lane["id"], "provider": lane["provider"], "reason": "unknown driver"})
            continue
        ready, reason, inst = _call_check_ready(
            drv,
            lane,
            is_browser=is_browser,
            uses_docker=uses_docker,
            cwd=cwd,
            non_blocking=non_blocking,
        )
        if ready:
            return {
                "selected_lane": lane["id"],
                "selected_stage": idx,
                "provider": lane["provider"],
                "instance": inst,
                "skipped": skipped,
                "pinned": bool(pin_lane),
            }
        skipped.append({"stage": idx, "lane_id": lane["id"], "provider": lane["provider"], "reason": reason})

    return {
        "selected_lane": None,
        "selected_stage": None,
        "provider": None,
        "instance": None,
        "skipped": skipped,
        "pinned": bool(pin_lane),
    }


def dispatch(
    req: RunRequest,
    *,
    pin_lane: str | None = None,
    allow_local_fallback: bool = True,
    source: str = "router",
    verbose: bool = True,
) -> RunResult:
    """Route a RunRequest through configured lanes in priority order with automatic failover cascade."""
    t_route = time.monotonic()
    cfg = config.load_config()
    lanes = cfg["lanes"]
    is_browser, uses_docker = detect_flags(req.cmd, req.is_browser, req.uses_docker)
    req.is_browser = is_browser
    req.uses_docker = uses_docker

    skipped: list[dict[str, Any]] = []
    last_reason = "no eligible lane available"

    for idx, lane in enumerate(lanes, start=1):
        why = lane_skip_reason(
            lane,
            is_browser=is_browser,
            uses_docker=uses_docker,
            timeout_sec=req.timeout_sec,
            allow_local=allow_local_fallback,
            pin_lane=pin_lane,
        )
        if why:
            if not pin_lane:
                skipped.append({"stage": idx, "lane_id": lane["id"], "provider": lane["provider"], "reason": why})
            continue

        drv = get_driver(lane["provider"])
        if drv is None:
            continue

        ready, reason, inst = drv.check_ready(lane, is_browser=is_browser, uses_docker=uses_docker, cwd=str(req.workdir))
        if not ready:
            skipped.append({"stage": idx, "lane_id": lane["id"], "provider": lane["provider"], "reason": reason})
            last_reason = f"{lane['id']}: {reason}"
            continue

        wait_sec = round(time.monotonic() - t_route, 2)
        if verbose and not req.capture_output:
            sys.stderr.write(f"[boxlane] lane #{idx} `{lane['id']}` ({lane['provider']}:{inst}) ← {req.cmd[:100]}\n")
            sys.stderr.flush()

        job_t0 = time.time()
        slots.set_dispatch_context(source=source, skipped=skipped)
        try:
            res = drv.run(lane, req, instance=inst)
        finally:
            slots.clear_dispatch_context()

        if res.slot_busy:
            skipped.append({"stage": idx, "lane_id": lane["id"], "provider": lane["provider"], "reason": res.reason or "slot busy"})
            last_reason = f"{lane['id']}: slot busy"
            continue

        if res.infra_error:
            skipped.append({"stage": idx, "lane_id": lane["id"], "provider": lane["provider"], "reason": res.reason or "infra error"})
            last_reason = f"{lane['id']}: {res.reason or 'infra error'}"
            if verbose and not req.capture_output:
                sys.stderr.write(f"[boxlane] lane `{lane['id']}` failed ({res.reason}); cascading to next lane...\n")
                sys.stderr.flush()
            continue

        ledger.record_event(
            lane_id=lane["id"],
            provider=lane["provider"],
            instance=res.instance,
            cmd=req.cmd,
            cwd=str(req.workdir),
            rc=res.rc,
            started_epoch=job_t0,
            ended_epoch=time.time(),
            is_browser=is_browser,
            stage_idx=idx,
            wait_sec=wait_sec,
            skipped=skipped,
            source=source,
            pinned=bool(pin_lane),
        )
        return res

    return RunResult(
        rc=125,
        lane_id="none",
        provider="none",
        instance="none",
        duration_sec=round(time.monotonic() - t_route, 2),
        stderr=f"[boxlane] no available lane could execute job ({last_reason})\n",
        reason=last_reason,
    )


def fleet_snapshot() -> dict[str, Any]:
    """Assemble full live state of the Boxlane fleet for CLI `status` and Web UI `/api/fleet`."""
    cfg = config.load_config()
    lanes = cfg["lanes"]
    flocks = slots.read_proc_flocks()
    health_map = health.read_all()

    lane_cards: list[dict[str, Any]] = []
    all_jobs: list[dict[str, Any]] = []

    for idx, lane in enumerate(lanes, start=1):
        drv = get_driver(lane["provider"])
        meta = drv.meta.to_dict() if drv else {}
        if drv:
            ok_cfg, cfg_reason = drv.is_configured(lane)
            insts = drv.instances(lane)
            budget = drv.budget_status(lane)
        else:
            ok_cfg, cfg_reason, insts, budget = False, "unknown driver", [], {"ok": False, "label": "Unknown"}

        inst_states: list[dict[str, Any]] = []
        total_job_busy = 0
        total_job_cap = 0
        total_browser_busy = 0
        total_browser_cap = 0

        lane_label = lane.get("label") or meta.get("name") or lane["id"]
        lane_jobs: list[dict[str, Any]] = []
        for inst in insts:
            job_cap_eff = int(lane.get("job_slots", lane.get("max_slots_per_profile", 2)))
            browser_cap_eff = (
                job_cap_eff
                if lane["provider"] == "modal"
                else int(lane.get("browser_slots", 1 if lane.get("supports_browser", True) else 0))
            )
            sinfo = slots.inspect_instance_slots(
                lane["id"],
                inst,
                job_slots=job_cap_eff,
                browser_slots=browser_cap_eff,
                flocks=flocks,
            )
            total_job_busy += sinfo["job_busy"]
            total_job_cap += sinfo["job_total"]
            total_browser_busy += sinfo["browser_busy"]
            total_browser_cap += sinfo["browser_total"]
            for job in sinfo["jobs"]:
                job["lane_label"] = lane_label
                job["stage"] = idx
                job["provider"] = lane["provider"]
                job["workload"] = ledger.classify_workload(job.get("cmd"), is_browser=(job.get("kind") == "browser"))
                lane_jobs.append(job)
                all_jobs.append(job)

            hkey_candidates = [f"{lane['provider']}:{lane['id']}:{inst}", f"{lane['provider']}:{lane['id']}"]
            h_entry = next((health_map[k] for k in hkey_candidates if k in health_map), {"ok": True, "tripped": False})
            inst_states.append({
                **sinfo,
                "health": h_entry,
            })

        tripped = any(s["health"].get("tripped") for s in inst_states)
        ready_reason = ""
        if not lane.get("enabled", True):
            state = "disabled"
        elif not ok_cfg:
            state = "unconfigured"
            ready_reason = cfg_reason
        elif tripped:
            state = "degraded"
            tripped_entry = next((s["health"] for s in inst_states if s["health"].get("tripped")), {})
            ready_reason = tripped_entry.get("reason") or "circuit breaker tripped"
        elif not budget.get("ok", True):
            state = "capped"
            ready_reason = str(budget.get("reason") or "budget cap reached")
        elif total_job_busy > 0 or total_browser_busy > 0:
            state = "busy"
        else:
            is_rdy, r_reason, _ = (
                _call_check_ready(drv, lane, is_browser=False, uses_docker=False, cwd="", non_blocking=True)
                if drv
                else (False, "unknown driver", None)
            )
            if not is_rdy and r_reason not in ("busy", "local test slots busy"):
                state = "throttled"
                ready_reason = r_reason
            else:
                state = "ready"

        cred_key = f"{lane['provider']}-{lane['id']}"
        cred_summary = redacted_credentials_summary(cred_key) or redacted_credentials_summary(lane["provider"])

        lane_cards.append({
            "stage": idx,
            "id": lane["id"],
            "provider": lane["provider"],
            "label": lane.get("label") or meta.get("name") or lane["id"],
            "enabled": bool(lane.get("enabled", True)),
            "state": state,
            "ready_reason": ready_reason,
            "configured": ok_cfg,
            "config_reason": cfg_reason,
            "specs": meta.get("specs", ""),
            "pricing": meta.get("pricing", ""),
            "category": meta.get("category", "cloud-vm"),
            "supports_docker": bool(lane.get("supports_docker", False)),
            "supports_browser": bool(lane.get("supports_browser", True)),
            "supports_provision": bool(meta.get("supports_provision", False)),
            "supports_pause": bool(meta.get("supports_pause", False)),
            "supports_prune": bool(meta.get("supports_prune", False)),
            "max_timeout_sec": int(lane.get("max_timeout_sec", 600)),
            "slots": {
                "job_busy": total_job_busy,
                "job_total": total_job_cap,
                "browser_busy": total_browser_busy,
                "browser_total": total_browser_cap,
            },
            "budget": budget,
            "instances": inst_states,
            "active_jobs": lane_jobs,
            "credentials": cred_summary,
            "config": lane,
        })

    scenarios = {
        "job": simulate_route(lanes, is_browser=False, uses_docker=False, timeout_sec=300, non_blocking=True),
        "browser": simulate_route(lanes, is_browser=True, uses_docker=False, timeout_sec=300, non_blocking=True),
        "docker": simulate_route(lanes, is_browser=False, uses_docker=True, timeout_sec=300, non_blocking=True),
        "long": simulate_route(lanes, is_browser=False, uses_docker=False, timeout_sec=720, non_blocking=True),
        "xlong": simulate_route(lanes, is_browser=False, uses_docker=False, timeout_sec=1000, non_blocking=True),
    }

    host = bl_platform.host_snapshot()
    cores = max(1, int(host.get("cores") or 1))
    l1 = float((host.get("load") or [0.0])[0])
    avail_ram = float(host.get("mem_available_gib") or 8.0)
    if l1 >= cores * 1.15 or avail_ram < 1.0:
        host["load_status"] = "danger"
    elif l1 >= cores * 0.75 or avail_ram < 2.0:
        host["load_status"] = "warn"
    else:
        host["load_status"] = "ok"

    metered = []
    total_usd_used = 0.0
    total_usd_cap = 0.0
    for lc in lane_cards:
        b = lc["budget"] or {}
        if b.get("cap") is not None:
            metered.append({
                "lane_id": lc["id"],
                "label": lc["label"],
                "provider": lc["provider"],
                "used": b.get("used"),
                "cap": b.get("cap"),
                "unit": b.get("unit", ""),
                "pct": b.get("pct"),
                "text": b.get("label", ""),
                "ok": bool(b.get("ok", True)),
            })
            if b.get("unit") == "USD":
                total_usd_used += float(b.get("used") or 0.0)
                total_usd_cap += float(b.get("cap") or 0.0)

    recent_events, recent_stats = ledger.read_recent_tail(limit=8)
    try:
        hooks_summary = [
            {"id": h["id"], "name": h["name"], "detected": bool(h.get("detected")), "installed": bool(h.get("installed"))}
            for h in gate.detect_harnesses()
        ]
    except Exception:
        hooks_summary = []

    return {
        "version": __version__,
        "ts": round(time.time(), 2),
        "host": host,
        "settings": cfg["settings"],
        "lanes": lane_cards,
        "active_jobs": all_jobs,
        "recent_events": recent_events,
        "recent_stats": recent_stats,
        "hooks_summary": hooks_summary,
        "scenarios": scenarios,
        "budgets": {
            "items": metered,
            "usd_used": round(total_usd_used, 2),
            "usd_cap": round(total_usd_cap, 2),
        },
        "catalog": list_catalog(),
    }
