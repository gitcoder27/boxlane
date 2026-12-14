"""Multi-lane compute router, failover cascade engine, and fleet snapshot builder."""
from __future__ import annotations

import datetime
import pathlib
import sys
import threading
import time
from typing import Any

from boxlane import __version__, config, gate, health, ledger, platform as bl_platform, slots
from boxlane.providers import get_driver, list_catalog
from boxlane.providers.base import RunRequest, RunResult
from boxlane.security import redacted_credentials_summary


def detect_flags(cmd: str, explicit_browser: bool = False, explicit_docker: bool = False) -> tuple[bool, bool]:
    return ledger.detect_workload_flags(cmd, is_browser=explicit_browser, uses_docker=explicit_docker)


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
    if (
        is_browser
        and provider != "modal"
        and "browser_slots" in lane
        and lane.get("browser_slots") is not None
        and int(lane.get("browser_slots", 1)) <= 0
    ):
        return "no browser slots configured"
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


def _health_check_from_map(health_map: dict[str, dict[str, Any]], key: str) -> tuple[bool, str]:
    entry = health_map.get(key)
    if not isinstance(entry, dict) or not entry.get("tripped"):
        return True, ""
    rem = max(1, int(entry.get("remaining_sec") or 1))
    reason = str(entry.get("reason") or "unhealthy").strip()
    return False, f"{reason} (cooldown {rem}s)"


def _slot_accepts(sinfo: dict[str, Any], *, is_browser: bool, exclusive_browser: bool = True) -> bool:
    if exclusive_browser:
        if is_browser:
            return int(sinfo.get("browser_total", 0)) > 0 and not bool(sinfo.get("any_busy"))
        return int(sinfo.get("browser_busy", 0)) == 0 and int(sinfo.get("job_busy", 0)) < int(sinfo.get("job_total", 0))
    if is_browser:
        return int(sinfo.get("browser_total", 0)) > 0 and int(sinfo.get("browser_busy", 0)) < int(sinfo.get("browser_total", 0))
    return int(sinfo.get("job_busy", 0)) < int(sinfo.get("job_total", 0))


def _check_instabox_live_memo(
    drv: Any,
    lane: dict[str, Any],
    entry: dict[str, Any],
    *,
    non_blocking: bool,
) -> tuple[bool, str]:
    cached = entry.get("instabox_live")
    if cached is not None:
        return cached
    box_info, err = drv._get_info(lane, non_blocking=non_blocking)
    if box_info is None:
        res = (False, f"unreachable: {err}")
        entry["instabox_live"] = res
        return res
    cooldown_until = box_info.get("cooldown_until") or box_info.get("cooldownUntil")
    if isinstance(cooldown_until, str) and cooldown_until:
        try:
            dt = datetime.datetime.fromisoformat(cooldown_until.replace("Z", "+00:00"))
            if dt.timestamp() > time.time():
                res = (False, "cooldown active")
                entry["instabox_live"] = res
                return res
        except ValueError:
            pass
    min_rw = float(lane.get("min_runway_min", 10.0) or 0.0)
    if min_rw > 0:
        rem_min = None
        for key in ("remaining_minutes", "runway_minutes", "session_remaining_min"):
            val = box_info.get(key)
            if isinstance(val, (int, float)):
                rem_min = float(val)
                break
        if rem_min is None:
            for key in ("remaining_seconds", "session_remaining_sec"):
                val = box_info.get(key)
                if isinstance(val, (int, float)):
                    rem_min = float(val) / 60.0
                    break
        if rem_min is None:
            max_m = box_info.get("max_runtime_minutes") or box_info.get("session_limit_minutes")
            used_m = box_info.get("runtime_minutes") or box_info.get("uptime_minutes")
            if isinstance(max_m, (int, float)) and isinstance(used_m, (int, float)):
                rem_min = float(max_m) - float(used_m)
        if rem_min is not None and rem_min < min_rw:
            res = (False, f"low runway ({rem_min:.1f}m < {min_rw:.0f}m)")
            entry["instabox_live"] = res
            return res
    res = (True, "ready")
    entry["instabox_live"] = res
    return res


def _check_lane_ready_memoized(
    drv: Any,
    lane: dict[str, Any],
    *,
    is_browser: bool,
    uses_docker: bool,
    cwd: str,
    non_blocking: bool,
    memo: dict[str, Any] | None,
) -> tuple[bool, str, str | None]:
    if memo is None or cwd:
        return _call_check_ready(
            drv,
            lane,
            is_browser=is_browser,
            uses_docker=uses_docker,
            cwd=cwd,
            non_blocking=non_blocking,
        )

    lane_id = str(lane.get("id") or "")
    cache_key = (lane_id, bool(is_browser), bool(uses_docker))
    ready_cache: dict[tuple[str, bool, bool], tuple[bool, str, str | None]] = memo["ready_cache"]
    if cache_key in ready_cache:
        return ready_cache[cache_key]

    entry = memo["lanes"].get(lane_id)
    # Honor direct monkeypatches on driver instances or lanes missing from memo
    if entry is None or "check_ready" in getattr(drv, "__dict__", {}):
        res = _call_check_ready(
            drv,
            lane,
            is_browser=is_browser,
            uses_docker=uses_docker,
            cwd=cwd,
            non_blocking=non_blocking,
        )
        ready_cache[cache_key] = res
        return res

    provider = str(lane.get("provider") or "")
    ok_cfg, cfg_reason = entry["configured"]
    insts: list[str] = entry["instances"]
    budget: dict[str, Any] = entry["budget"]
    inst_slots: dict[str, dict[str, Any]] = entry["inst_slots"]
    health_map: dict[str, dict[str, Any]] = memo["health_map"]
    host: dict[str, Any] = memo["host"]

    res: tuple[bool, str, str | None]
    if provider == "local":
        min_ram = float(lane.get("min_free_ram_gib", 1.5))
        avail_ram = float(host.get("mem_available_gib") if host.get("mem_available_gib") is not None else 8.0)
        if avail_ram < min_ram:
            res = (False, f"low free RAM ({avail_ram:.1f} < {min_ram:.1f} GiB)", None)
        else:
            max_load = float(lane.get("spillover_max_load", 3.0))
            l1 = float((host.get("load") or [0.0])[0])
            if l1 > max_load:
                res = (False, f"high host load ({l1:.2f} > {max_load:.1f})", None)
            else:
                sinfo = inst_slots.get("host") or {}
                if is_browser:
                    if int(sinfo.get("browser_busy", 0)) >= int(sinfo.get("browser_total", 0)):
                        res = (False, "local browser slot busy", None)
                    else:
                        res = (True, "ready", "host")
                else:
                    if int(sinfo.get("job_busy", 0)) >= int(sinfo.get("job_total", 0)):
                        res = (False, "local test slots busy", None)
                    else:
                        res = (True, "ready", "host")
    elif not ok_cfg:
        res = (False, cfg_reason, None)
    elif provider == "instabox":
        box = insts[0] if insts else str(lane.get("box") or "boxlane-worker")
        h_ok, h_reason = _health_check_from_map(health_map, f"instabox:{lane_id}:{box}")
        if not h_ok:
            res = (False, h_reason, None)
        else:
            sinfo = inst_slots.get(box) or {}
            if not _slot_accepts(sinfo, is_browser=is_browser, exclusive_browser=True):
                res = (False, "busy", None)
            else:
                live_ok, live_reason = _check_instabox_live_memo(drv, lane, entry, non_blocking=non_blocking)
                res = (True, "ready", box) if live_ok else (False, live_reason, None)
    elif provider == "modal":
        h_ok, h_reason = _health_check_from_map(health_map, f"modal:{lane_id}")
        if not h_ok:
            res = (False, h_reason, None)
        elif not budget.get("ok", True):
            res = (False, str(budget.get("reason") or "all Modal slots busy"), None)
        else:
            cap_per = float(lane.get("local_budget_usd_per_profile", 25.0))
            max_slots = drv._max_slots(lane) if hasattr(drv, "_max_slots") else max(1, int(lane.get("job_slots", lane.get("max_slots_per_profile", 8))))
            total_used = float(budget.get("used") or 0.0)
            chosen: str | None = None
            last_health_reason = ""
            for prof in insts:
                p_ok, p_reason = _health_check_from_map(health_map, f"modal:{lane_id}:{prof}")
                if not p_ok:
                    last_health_reason = p_reason
                    continue
                if len(insts) > 1 and total_used >= cap_per:
                    prof_used = entry.setdefault("modal_prof_used", {})
                    if prof not in prof_used:
                        prof_used[prof], _ = ledger.sum_usage("modal", "est_usd", monthly=True, filter_key="profile", filter_val=prof)
                    if prof_used[prof] >= cap_per:
                        continue
                sinfo = inst_slots.get(prof) or {}
                if int(sinfo.get("job_busy", 0)) < max_slots:
                    chosen = prof
                    break
            if chosen is not None:
                res = (True, "ready", chosen)
            else:
                res = (False, str(budget.get("reason") or last_health_reason or "all Modal slots busy"), None)
    elif provider == "freestyle":
        cap = float(lane.get("monthly_vcpu_hrs_cap", 180.0))
        used = float(budget.get("used") or 0.0)
        if uses_docker:
            bud_ok = used < cap
            bud_reason = "" if bud_ok else "Freestyle monthly cap reached"
        else:
            bud_ok = bool(budget.get("ok", True))
            bud_reason = str(budget.get("reason") or "Freestyle reserved for Docker jobs")
        if not bud_ok:
            res = (False, bud_reason, None)
        else:
            chosen = None
            for vm in insts:
                h_ok, _ = _health_check_from_map(health_map, f"freestyle:{lane_id}:{vm}")
                if not h_ok:
                    continue
                sinfo = inst_slots.get(vm) or {}
                if _slot_accepts(sinfo, is_browser=is_browser, exclusive_browser=True):
                    chosen = vm
                    break
            res = (True, "ready", chosen) if chosen is not None else (False, "all Freestyle VMs busy or unhealthy", None)
    elif provider == "e2b":
        if not budget.get("ok", True):
            res = (False, str(budget.get("reason") or "E2B local spend cap reached"), None)
        else:
            chosen = None
            for sb in insts:
                h_ok, _ = _health_check_from_map(health_map, f"e2b:{lane_id}:{sb}")
                if not h_ok:
                    continue
                sinfo = inst_slots.get(sb) or {}
                if _slot_accepts(sinfo, is_browser=is_browser, exclusive_browser=True):
                    chosen = sb
                    break
            res = (True, "ready", chosen) if chosen is not None else (False, "all E2B sandboxes busy or unhealthy", None)
    elif provider in ("simular", "daytona"):
        if not budget.get("ok", True):
            res = (False, str(budget.get("reason") or "budget cap reached"), None)
        else:
            inst = insts[0] if insts else lane_id
            h_ok, h_reason = _health_check_from_map(health_map, f"{provider}:{lane_id}:{inst}")
            if not h_ok:
                res = (False, h_reason, None)
            else:
                sinfo = inst_slots.get(inst) or {}
                if not _slot_accepts(sinfo, is_browser=is_browser, exclusive_browser=True):
                    res = (False, "busy", None)
                else:
                    res = (True, "ready", inst)
    elif provider == "codespaces":
        if not budget.get("ok", True):
            res = (False, str(budget.get("reason") or "GitHub Codespaces monthly core-hr cap reached"), None)
        else:
            inst = insts[0] if insts else lane_id
            h_ok, h_reason = _health_check_from_map(health_map, f"codespaces:{lane_id}")
            if not h_ok:
                res = (False, h_reason, None)
            else:
                sinfo = inst_slots.get(inst) or {}
                if not _slot_accepts(sinfo, is_browser=is_browser, exclusive_browser=True):
                    res = (False, "busy", None)
                else:
                    res = (True, "ready", inst)
    elif provider in ("ssh", "altare"):
        inst = insts[0] if insts else lane_id
        h_ok, h_reason = _health_check_from_map(health_map, f"{provider}:{lane_id}")
        if not h_ok:
            res = (False, h_reason, None)
        else:
            sinfo = inst_slots.get(inst) or {}
            if not _slot_accepts(sinfo, is_browser=is_browser, exclusive_browser=True):
                res = (False, "busy", None)
            else:
                res = (True, "ready", inst)
    else:
        res = _call_check_ready(
            drv,
            lane,
            is_browser=is_browser,
            uses_docker=uses_docker,
            cwd=cwd,
            non_blocking=non_blocking,
        )

    ready_cache[cache_key] = res
    return res


def simulate_route(
    lanes: list[dict[str, Any]],
    *,
    is_browser: bool = False,
    uses_docker: bool = False,
    timeout_sec: int = 300,
    cwd: str = "",
    pin_lane: str | None = None,
    allow_local: bool = True,
    non_blocking: bool = False,
    _snapshot_memo: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dry-run routing decision for a workload scenario (used by CLI & live topology UI)."""
    skipped: list[dict[str, Any]] = []
    last_reason = "no eligible lane available"
    pin_missing = bool(pin_lane) and not any(l.get("id") == pin_lane for l in lanes)
    if pin_missing:
        last_reason = f"lane '{pin_lane}' not found"

    for idx, lane in enumerate([] if pin_missing else lanes, start=1):
        why = lane_skip_reason(
            lane,
            is_browser=is_browser,
            uses_docker=uses_docker,
            timeout_sec=timeout_sec,
            allow_local=allow_local,
            pin_lane=pin_lane,
        )
        if why:
            if not pin_lane or lane["id"] == pin_lane:
                skipped.append({"stage": idx, "lane_id": lane["id"], "provider": lane["provider"], "reason": why})
                last_reason = f"{lane['id']}: {why}"
            continue
        drv = get_driver(lane["provider"])
        if drv is None:
            skipped.append({"stage": idx, "lane_id": lane["id"], "provider": lane["provider"], "reason": "unknown driver"})
            last_reason = f"{lane['id']}: unknown driver"
            continue
        ready, reason, inst = _check_lane_ready_memoized(
            drv,
            lane,
            is_browser=is_browser,
            uses_docker=uses_docker,
            cwd=cwd,
            non_blocking=non_blocking,
            memo=_snapshot_memo,
        )
        if ready:
            return {
                "selected_lane": lane["id"],
                "selected_stage": idx,
                "provider": lane["provider"],
                "instance": inst,
                "skipped": skipped,
                "pinned": bool(pin_lane),
                "reason": "",
            }
        skipped.append({"stage": idx, "lane_id": lane["id"], "provider": lane["provider"], "reason": reason})
        last_reason = f"{lane['id']}: {reason}"

    return {
        "selected_lane": None,
        "selected_stage": None,
        "provider": None,
        "instance": None,
        "skipped": skipped,
        "pinned": bool(pin_lane),
        "reason": last_reason,
    }


def _pick_untried_instance(
    drv: Any,
    lane: dict[str, Any],
    remaining: list[str],
    *,
    is_browser: bool,
    uses_docker: bool,
    cwd: str,
) -> str | None:
    """Pick the first healthy, slot-available candidate from `remaining` untried instances."""
    provider = str(lane.get("provider") or "")
    lane_id = str(lane.get("id") or "")
    h_lane_ok, _ = health.check(f"{provider}:{lane_id}")
    if not h_lane_ok:
        return None
    if provider == "modal":
        cap_per = float(lane.get("local_budget_usd_per_profile", 25.0))
        max_slots = drv._max_slots(lane) if hasattr(drv, "_max_slots") else int(lane.get("job_slots", 8))
        for cand in remaining:
            h_ok, _ = health.check(f"modal:{lane_id}:{cand}")
            if not h_ok:
                continue
            used, _ = ledger.sum_usage("modal", "est_usd", monthly=True, filter_key="profile", filter_val=cand)
            if used >= cap_per:
                continue
            info = slots.inspect_instance_slots(lane_id, cand, job_slots=max_slots, browser_slots=0)
            if info["job_busy"] < max_slots:
                return cand
        return None

    job_slots = int(lane.get("job_slots", 2))
    raw_bs = lane.get("browser_slots")
    browser_slots = int(1 if raw_bs is None else raw_bs)
    if is_browser and browser_slots <= 0:
        return None
    for cand in remaining:
        h_ok, _ = health.check(f"{provider}:{lane_id}:{cand}")
        if not h_ok:
            continue
        info = slots.inspect_instance_slots(lane_id, cand, job_slots=job_slots, browser_slots=browser_slots)
        if is_browser:
            if int(info.get("browser_total", 0)) > 0 and not info["any_busy"]:
                return cand
        else:
            if info["browser_busy"] == 0 and info["job_busy"] < info["job_total"]:
                jpaths = [slots.slot_lock_path(lane_id, cand, "job", i) for i in range(1, info["job_total"] + 1)]
                if not (cwd and slots.instance_has_active_cwd(jpaths, cwd)):
                    return cand
    return None


def dispatch(
    req: RunRequest,
    *,
    pin_lane: str | None = None,
    allow_local_fallback: bool = True,
    source: str = "router",
    verbose: bool = True,
    cancel_event: threading.Event | None = None,
) -> RunResult:
    """Route a RunRequest through configured lanes in priority order with automatic failover cascade."""
    t_route = time.monotonic()
    t_start_wall = time.time()
    cfg = config.load_config()
    lanes = cfg["lanes"]
    is_browser, uses_docker = detect_flags(req.cmd, req.is_browser, req.uses_docker)
    req.is_browser = is_browser
    req.uses_docker = uses_docker

    skipped: list[dict[str, Any]] = []
    last_reason = "no eligible lane available"
    pin_missing = bool(pin_lane) and not any(l.get("id") == pin_lane for l in lanes)
    if pin_missing:
        last_reason = f"lane '{pin_lane}' not found"

    for idx, lane in enumerate([] if pin_missing else lanes, start=1):
        if cancel_event is not None and cancel_event.is_set():
            return RunResult(
                rc=130,
                lane_id="none",
                provider="none",
                instance="none",
                duration_sec=round(time.monotonic() - t_route, 2),
                reason="cancelled by user",
                skipped=list(skipped),
            )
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
            elif lane["id"] == pin_lane:
                skipped.append({"stage": idx, "lane_id": lane["id"], "provider": lane["provider"], "reason": why})
                last_reason = f"{lane['id']}: {why}"
            continue

        drv = get_driver(lane["provider"])
        if drv is None:
            continue

        ready, reason, inst = drv.check_ready(lane, is_browser=is_browser, uses_docker=uses_docker, cwd=str(req.workdir))
        if not ready:
            skipped.append({"stage": idx, "lane_id": lane["id"], "provider": lane["provider"], "reason": reason})
            last_reason = f"{lane['id']}: {reason}"
            continue

        all_instances = list(dict.fromkeys(drv.instances(lane)))
        if inst and inst not in all_instances:
            all_instances.insert(0, inst)
        max_attempts = max(1, len(all_instances))
        tried_instances: set[str] = set()
        candidate = inst

        for _attempt in range(max_attempts):
            if cancel_event is not None and cancel_event.is_set():
                return RunResult(
                    rc=130,
                    lane_id="none",
                    provider="none",
                    instance="none",
                    duration_sec=round(time.monotonic() - t_route, 2),
                    reason="cancelled by user",
                    skipped=list(skipped),
                )
            wait_sec = round(time.monotonic() - t_route, 2)
            if verbose and not req.capture_output:
                sys.stderr.write(f"[boxlane] lane #{idx} `{lane['id']}` ({lane['provider']}:{candidate}) ← {req.cmd[:100]}\n")
                sys.stderr.flush()

            job_t0 = time.time()
            slots.set_dispatch_context(source=source, skipped=skipped)
            try:
                res = drv.run(lane, req, instance=candidate)
            finally:
                slots.clear_dispatch_context()

            if candidate:
                tried_instances.add(candidate)
            if res.instance:
                tried_instances.add(res.instance)

            if res.slot_busy:
                remaining = [i for i in all_instances if i not in tried_instances]
                next_candidate: str | None = None
                if remaining:
                    re_ready, _re_reason, re_inst = drv.check_ready(
                        lane,
                        is_browser=is_browser,
                        uses_docker=uses_docker,
                        cwd=str(req.workdir),
                    )
                    if re_ready:
                        if re_inst and re_inst not in tried_instances:
                            next_candidate = re_inst
                        else:
                            next_candidate = _pick_untried_instance(
                                drv,
                                lane,
                                remaining,
                                is_browser=is_browser,
                                uses_docker=uses_docker,
                                cwd=str(req.workdir),
                            )
                if next_candidate:
                    candidate = next_candidate
                    continue
                skipped.append({"stage": idx, "lane_id": lane["id"], "provider": lane["provider"], "reason": res.reason or "slot busy"})
                last_reason = f"{lane['id']}: {res.reason or 'slot busy'}"
                break

            if res.infra_error:
                failed_inst = res.instance or candidate or ""
                err_msg = res.reason or "infra error"
                skip_reason = f"{failed_inst}: {err_msg}" if (len(all_instances) > 1 and failed_inst) else err_msg
                skipped.append({"stage": idx, "lane_id": lane["id"], "provider": lane["provider"], "reason": skip_reason})
                last_reason = f"{lane['id']}: {skip_reason}"
                remaining = [i for i in all_instances if i not in tried_instances]
                next_candidate = (
                    _pick_untried_instance(
                        drv,
                        lane,
                        remaining,
                        is_browser=is_browser,
                        uses_docker=uses_docker,
                        cwd=str(req.workdir),
                    )
                    if remaining
                    else None
                )
                if next_candidate:
                    if verbose and not req.capture_output:
                        sys.stderr.write(
                            f"[boxlane] lane `{lane['id']}` instance `{failed_inst}` failed ({err_msg}); "
                            f"retrying sibling `{next_candidate}`...\n"
                        )
                        sys.stderr.flush()
                    candidate = next_candidate
                    continue
                if verbose and not req.capture_output:
                    sys.stderr.write(f"[boxlane] lane `{lane['id']}` failed ({err_msg}); cascading to next lane...\n")
                    sys.stderr.flush()
                break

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
            res.skipped = list(skipped)
            return res

    dur = round(time.monotonic() - t_route, 2)
    ledger.record_event(
        lane_id="none",
        provider="none",
        instance="none",
        cmd=req.cmd,
        cwd=str(req.workdir),
        rc=125,
        started_epoch=t_start_wall,
        ended_epoch=time.time(),
        is_browser=is_browser,
        stage_idx=None,
        wait_sec=dur,
        skipped=skipped,
        source=source,
        pinned=bool(pin_lane),
    )
    return RunResult(
        rc=125,
        lane_id="none",
        provider="none",
        instance="none",
        duration_sec=dur,
        stderr=f"[boxlane] no available lane could execute job ({last_reason})\n",
        reason=last_reason,
        skipped=list(skipped),
    )


def fleet_snapshot() -> dict[str, Any]:
    """Assemble full live state of the Boxlane fleet for CLI `status` and Web UI `/api/fleet`."""
    cfg = config.load_config()
    lanes = cfg["lanes"]
    flocks = slots.read_proc_flocks()
    health_map = health.read_all()
    host = bl_platform.host_snapshot()
    memo: dict[str, Any] = {
        "flocks": flocks,
        "health_map": health_map,
        "host": host,
        "lanes": {},
        "ready_cache": {},
    }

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
        inst_slots: dict[str, dict[str, Any]] = {}
        total_job_busy = 0
        total_job_cap = 0
        total_browser_busy = 0
        total_browser_cap = 0

        lane_label = lane.get("label") or meta.get("name") or lane["id"]
        lane_jobs: list[dict[str, Any]] = []
        for inst in insts:
            if lane["provider"] == "modal" and drv and hasattr(drv, "_max_slots"):
                job_cap_eff = drv._max_slots(lane)
            else:
                job_cap_eff = int(lane.get("job_slots", lane.get("max_slots_per_profile", 2)))
            if lane["provider"] == "modal":
                browser_cap_eff = job_cap_eff if lane.get("supports_browser", True) else 0
                probe_browser_slots = 0
            else:
                raw_bs = lane.get("browser_slots")
                browser_cap_eff = int((1 if lane.get("supports_browser", True) else 0) if raw_bs is None else raw_bs)
                probe_browser_slots = browser_cap_eff
            sinfo = slots.inspect_instance_slots(
                lane["id"],
                inst,
                job_slots=job_cap_eff,
                browser_slots=probe_browser_slots,
                flocks=flocks,
            )
            if lane["provider"] == "modal":
                sinfo["browser_total"] = browser_cap_eff
            inst_slots[inst] = sinfo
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
            h_entry = (
                next((health_map[k] for k in hkey_candidates if k in health_map and health_map[k].get("tripped")), None)
                or next((health_map[k] for k in hkey_candidates if k in health_map), {"ok": True, "tripped": False})
            )
            inst_states.append({
                **sinfo,
                "health": h_entry,
            })

        memo["lanes"][lane["id"]] = {
            "configured": (ok_cfg, cfg_reason),
            "instances": insts,
            "budget": budget,
            "inst_slots": inst_slots,
        }

        tripped_states = [s for s in inst_states if s["health"].get("tripped")]
        all_tripped = bool(inst_states) and all(s["health"].get("tripped") for s in inst_states)
        partial_degraded = bool(tripped_states) and not all_tripped
        partial_reason = ""
        if partial_degraded:
            degraded_names = ", ".join(str(s.get("instance") or "") for s in tripped_states)
            degraded_msg = tripped_states[0]["health"].get("reason") or "circuit breaker tripped"
            partial_reason = f"{len(tripped_states)}/{len(inst_states)} instances degraded ({degraded_names}: {degraded_msg})"

        ready_reason = ""
        if not lane.get("enabled", True):
            state = "disabled"
        elif not ok_cfg:
            state = "unconfigured"
            ready_reason = cfg_reason
        elif all_tripped:
            state = "degraded"
            tripped_entry = tripped_states[0]["health"]
            ready_reason = tripped_entry.get("reason") or "circuit breaker tripped"
        elif not budget.get("ok", True):
            state = "capped"
            ready_reason = str(budget.get("reason") or "budget cap reached")
        elif total_job_busy > 0 or total_browser_busy > 0:
            state = "busy"
            ready_reason = partial_reason
        else:
            is_rdy, r_reason, _ = (
                _check_lane_ready_memoized(
                    drv,
                    lane,
                    is_browser=False,
                    uses_docker=False,
                    cwd="",
                    non_blocking=True,
                    memo=memo,
                )
                if drv
                else (False, "unknown driver", None)
            )
            if not is_rdy and r_reason not in ("busy", "local test slots busy"):
                state = "throttled"
                ready_reason = r_reason
            else:
                state = "ready"
                ready_reason = partial_reason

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
        "job": simulate_route(lanes, is_browser=False, uses_docker=False, timeout_sec=300, non_blocking=True, _snapshot_memo=memo),
        "browser": simulate_route(lanes, is_browser=True, uses_docker=False, timeout_sec=300, non_blocking=True, _snapshot_memo=memo),
        "docker": simulate_route(lanes, is_browser=False, uses_docker=True, timeout_sec=300, non_blocking=True, _snapshot_memo=memo),
        "long": simulate_route(lanes, is_browser=False, uses_docker=False, timeout_sec=720, non_blocking=True, _snapshot_memo=memo),
        "xlong": simulate_route(lanes, is_browser=False, uses_docker=False, timeout_sec=1000, non_blocking=True, _snapshot_memo=memo),
    }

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
