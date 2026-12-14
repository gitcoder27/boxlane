"""Safe in-memory interactive sandbox state for `boxlane ui --demo` (zero host shell execution)."""
from __future__ import annotations

import copy
import json
import shlex
import sys
import threading
import time
from typing import Any

from boxlane import __version__, ledger
from boxlane.providers import list_catalog

_DEMO_INSTANCE_KEYS = frozenset({"vms", "sandboxes", "profiles", "box", "sandbox", "host", "repo"})


def _compute_demo_instances(lane: dict[str, Any]) -> list[str]:
    """Derive synthetic instance list for a demo lane from its provider config fields."""
    prov = str(lane.get("provider") or "").strip().lower()
    if prov == "local":
        return ["host"]
    if prov == "freestyle":
        vms = lane.get("vms")
        if isinstance(vms, list):
            cleaned = [str(x).strip() for x in vms if str(x).strip()]
            if cleaned:
                return cleaned
    if prov == "e2b":
        sbs = lane.get("sandboxes")
        if isinstance(sbs, list):
            cleaned = [str(x).strip() for x in sbs if str(x).strip()]
            if cleaned:
                return cleaned
    if prov == "modal":
        profs = lane.get("profiles")
        if isinstance(profs, list):
            cleaned = [str(x).strip() for x in profs if str(x).strip()]
            if cleaned:
                return cleaned
        existing = lane.get("_instances")
        if isinstance(existing, list) and existing:
            return [str(x) for x in existing]
        return ["default"]
    if prov in ("ssh", "altare"):
        host = str(lane.get("host") or "").strip()
        if host:
            return [host]
    if prov in ("instabox", "simular"):
        box = str(lane.get("box") or "").strip()
        if box:
            return [box]
    if prov == "daytona":
        sb = str(lane.get("sandbox") or "").strip()
        if sb:
            return [sb]
    if prov == "codespaces":
        repo = str(lane.get("repo") or "").strip()
        if repo:
            return [repo]
    for list_key in ("vms", "sandboxes", "profiles"):
        vals = lane.get(list_key)
        if isinstance(vals, list):
            cleaned = [str(x).strip() for x in vals if str(x).strip()]
            if cleaned:
                return cleaned
    for scalar_key in ("box", "host", "sandbox", "repo"):
        val = str(lane.get(scalar_key) or "").strip()
        if val:
            return [val]
    return [str(lane.get("id") or "default")]


class DemoSandbox:
    """Realistic 6-lane simulated Boxlane fleet safe for public online hosting."""

    MAX_EVENTS = 200
    MAX_LANES = 16
    MAX_KILLED_SLOTS = 64

    def __init__(self) -> None:
        self._lock = threading.Lock()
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
        self.tripped_breakers: dict[str, dict[str, Any]] = {}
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

    def _simulate_unlocked(
        self,
        *,
        is_browser: bool = False,
        uses_docker: bool = False,
        timeout_sec: int = 300,
        pin_lane: str | None = None,
        allow_local: bool = True,
    ) -> dict[str, Any]:
        skipped: list[dict[str, Any]] = []
        last_reason = "no eligible lane available"
        pin_missing = bool(pin_lane) and not any(l.get("id") == pin_lane for l in self.lanes)
        if pin_missing:
            last_reason = f"lane '{pin_lane}' not found"

        for idx, l in enumerate([] if pin_missing else self.lanes, start=1):
            if pin_lane and l["id"] != pin_lane:
                continue
            if not l.get("enabled", True):
                reason = "disabled"
                skipped.append({"stage": idx, "lane_id": l["id"], "provider": l["provider"], "reason": reason})
                last_reason = f"{l['id']}: {reason}"
                continue
            if l["provider"] == "local" and not allow_local and not pin_lane:
                reason = "local fallback disabled"
                skipped.append({"stage": idx, "lane_id": l["id"], "provider": l["provider"], "reason": reason})
                last_reason = f"{l['id']}: {reason}"
                continue
            if is_browser and not l.get("supports_browser", True):
                reason = "no browser support"
                skipped.append({"stage": idx, "lane_id": l["id"], "provider": l["provider"], "reason": reason})
                last_reason = f"{l['id']}: {reason}"
                continue
            if (
                is_browser
                and l["provider"] != "modal"
                and "browser_slots" in l
                and l.get("browser_slots") is not None
                and int(l.get("browser_slots", 1)) <= 0
            ):
                reason = "no browser slots configured"
                skipped.append({"stage": idx, "lane_id": l["id"], "provider": l["provider"], "reason": reason})
                last_reason = f"{l['id']}: {reason}"
                continue
            if uses_docker and not l.get("supports_docker", False):
                reason = "no Docker support"
                skipped.append({"stage": idx, "lane_id": l["id"], "provider": l["provider"], "reason": reason})
                last_reason = f"{l['id']}: {reason}"
                continue
            if timeout_sec > int(l.get("max_timeout_sec", 600)):
                reason = f"timeout {timeout_sec}s > {l['max_timeout_sec']}s"
                skipped.append({"stage": idx, "lane_id": l["id"], "provider": l["provider"], "reason": reason})
                last_reason = f"{l['id']}: {reason}"
                continue
            lane_bkey = f"{l['provider']}:{l['id']}"
            lane_breaker = self.tripped_breakers.get(lane_bkey)
            if lane_breaker:
                reason = f"{lane_breaker.get('reason') or 'unhealthy'} (cooldown {int(lane_breaker.get('remaining_sec') or 60)}s)"
                skipped.append({"stage": idx, "lane_id": l["id"], "provider": l["provider"], "reason": reason})
                last_reason = f"{l['id']}: {reason}"
                continue
            insts = l.get("_instances") or _compute_demo_instances(l)
            healthy_inst = None
            last_inst_reason = ""
            for inst in insts:
                ib = self.tripped_breakers.get(f"{lane_bkey}:{inst}")
                if ib:
                    last_inst_reason = f"{ib.get('reason') or 'unhealthy'} (cooldown {int(ib.get('remaining_sec') or 60)}s)"
                    continue
                healthy_inst = inst
                break
            if healthy_inst is None:
                reason = last_inst_reason or "unhealthy"
                skipped.append({"stage": idx, "lane_id": l["id"], "provider": l["provider"], "reason": reason})
                last_reason = f"{l['id']}: {reason}"
                continue
            return {
                "selected_lane": l["id"],
                "selected_stage": idx,
                "provider": l["provider"],
                "instance": healthy_inst,
                "skipped": skipped,
                "pinned": bool(pin_lane),
                "reason": "",
            }
        return {
            "selected_lane": None,
            "selected_stage": None,
            "provider": None,
            "instance": None,
            "skipped": skipped,
            "pinned": bool(pin_lane),
            "reason": last_reason,
        }

    def has_lane(self, lane_id: str) -> bool:
        with self._lock:
            return any(l.get("id") == lane_id for l in self.lanes)

    def get_lane(self, lane_id: str) -> dict[str, Any] | None:
        with self._lock:
            lane = next((l for l in self.lanes if l.get("id") == lane_id), None)
            if not lane:
                return None
            return {k: copy.deepcopy(v) for k, v in lane.items() if not k.startswith("_")}

    def simulate(
        self,
        *,
        is_browser: bool = False,
        uses_docker: bool = False,
        timeout_sec: int = 300,
        pin_lane: str | None = None,
        allow_local: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            return self._simulate_unlocked(
                is_browser=is_browser,
                uses_docker=uses_docker,
                timeout_sec=timeout_sec,
                pin_lane=pin_lane,
                allow_local=allow_local,
            )

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self.settings)

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            for k, v in patch.items():
                if k == "auto_offload_hooks":
                    self.settings[k] = bool(v)
                elif k == "default_timeout_sec":
                    try:
                        self.settings[k] = max(30, min(7200, int(v)))
                    except (TypeError, ValueError):
                        pass
                elif k in ("custom_offload_patterns", "custom_local_patterns"):
                    if isinstance(v, list):
                        self.settings[k] = [str(x).strip() for x in v if str(x).strip()][:50]
                    elif isinstance(v, str):
                        self.settings[k] = [x.strip() for x in v.splitlines() if x.strip()][:50]
            return copy.deepcopy(self.settings)

    def get_hooks(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self.hooks)

    def toggle_hook(self, harness_id: str, enable: bool) -> tuple[bool, str, list[dict[str, Any]]]:
        hid = (harness_id or "").strip().lower()
        with self._lock:
            found = next((h for h in self.hooks if h["id"] == hid), None)
            if not found:
                return False, f"Unknown harness `{hid}`", []
            found["installed"] = bool(enable)
            msg = f"{'Installed' if enable else 'Removed'} demo hook for {found['name']}"
            return True, msg, copy.deepcopy(self.hooks)

    def preview_hook_diff(self, harness_id: str) -> dict[str, Any] | None:
        """Return synthetic before/after JSON diff for a harness without touching host dotfiles."""
        hid = (harness_id or "").strip().lower()
        with self._lock:
            h = next((item for item in self.hooks if item["id"] == hid), None)
            if not h:
                return None
            installed = bool(h.get("installed"))
            name = str(h["name"])
            cfg_path = str(h["config_path"])

        schema_map = {
            "claude": "claude",
            "codex": "codex",
            "antigravity": "antigravity",
            "opencode": "claude",
        }
        schema = schema_map.get(hid, "claude")
        cmd = f"boxlane-gate --harness {schema}"
        hook_key = "preToolUse" if schema == "antigravity" else "PreToolUse"
        entry: dict[str, Any] = (
            {"matcher": "run_command", "command": cmd}
            if schema == "antigravity"
            else {"matcher": "Bash", "hooks": [{"type": "command", "command": cmd}]}
        )
        base_before: dict[str, Any] = {}
        if hid == "claude":
            base_before = {"permissions": {"defaultMode": "default"}}
        elif hid == "codex":
            base_before = {"approval_policy": "on-request"}
        before = copy.deepcopy(base_before)
        if installed:
            before["hooks"] = {hook_key: [copy.deepcopy(entry)]}
        after = copy.deepcopy(base_before)
        after["hooks"] = {hook_key: [copy.deepcopy(entry)]}
        return {
            "id": hid,
            "name": name,
            "config_path": cfg_path,
            "installed": installed,
            "entry": entry,
            "before_json": json.dumps(before, indent=2),
            "after_json": json.dumps(after, indent=2),
        }

    def export_config(self) -> dict[str, Any]:
        with self._lock:
            return {
                "version": 1,
                "settings": copy.deepcopy(self.settings),
                "lanes": [
                    {k: copy.deepcopy(v) for k, v in l.items() if not k.startswith("_")}
                    for l in self.lanes
                ],
            }

    def upsert_lane(
        self,
        lane: dict[str, Any],
        *,
        position: int | None = None,
        create_only: bool = False,
    ) -> tuple[int, dict[str, Any]]:
        clean = {k: copy.deepcopy(v) for k, v in lane.items() if not k.startswith("_")}
        for list_field in ("vms", "sandboxes", "profiles"):
            if isinstance(clean.get(list_field), str):
                clean[list_field] = [x.strip() for x in clean[list_field].split(",") if x.strip()]
        lid = str(clean.get("id") or "")
        with self._lock:
            existing_idx = next((i for i, x in enumerate(self.lanes) if x["id"] == lid), None)
            if existing_idx is not None:
                if create_only:
                    return 409, {"ok": False, "error": f"lane `{lid}` already exists; choose a unique ID or edit the existing lane"}
                merged = {**self.lanes[existing_idx], **clean}
                if any(k in clean for k in _DEMO_INSTANCE_KEYS) or not merged.get("_instances"):
                    merged["_instances"] = _compute_demo_instances(merged)
                self.lanes[existing_idx] = merged
                out = {k: copy.deepcopy(v) for k, v in merged.items() if not k.startswith("_")}
                return 201, {"ok": True, "lane": out}
            if len(self.lanes) >= self.MAX_LANES:
                return 400, {"ok": False, "error": f"demo sandbox is limited to {self.MAX_LANES} lanes"}
            clean["_instances"] = _compute_demo_instances(clean)
            if position is not None:
                self.lanes.insert(max(0, min(len(self.lanes), int(position))), clean)
            else:
                loc_i = next((i for i, x in enumerate(self.lanes) if x["provider"] == "local"), len(self.lanes))
                self.lanes.insert(loc_i, clean)
            out = {k: copy.deepcopy(v) for k, v in clean.items() if not k.startswith("_")}
            return 201, {"ok": True, "lane": out}

    def update_lane(self, lane_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            lane = next((l for l in self.lanes if l["id"] == lane_id), None)
            if not lane:
                return None
            instance_changed = False
            for k, v in patch.items():
                if k in ("credentials", "id", "provider") or k.startswith("_"):
                    continue
                val = copy.deepcopy(v)
                if k in ("vms", "sandboxes", "profiles") and isinstance(val, str):
                    val = [x.strip() for x in val.split(",") if x.strip()]
                lane[k] = val
                if k in _DEMO_INSTANCE_KEYS:
                    instance_changed = True
            if instance_changed:
                lane["_instances"] = _compute_demo_instances(lane)
            return {k: copy.deepcopy(v) for k, v in lane.items() if not k.startswith("_")}

    def delete_lane(self, lane_id: str) -> bool:
        with self._lock:
            existing = next((l for l in self.lanes if l["id"] == lane_id), None)
            if not existing:
                return False
            self.lanes = [l for l in self.lanes if l["id"] != lane_id]
            prefix = f"{existing['provider']}:{lane_id}"
            for k in [bk for bk in self.tripped_breakers if bk == prefix or bk.startswith(f"{prefix}:")]:
                self.tripped_breakers.pop(k, None)
            return True

    def trip_breaker(
        self,
        lane_id: str,
        reason: str,
        *,
        instance: str = "",
        remaining_sec: float = 180.0,
        fails: int = 1,
    ) -> bool:
        """Toggle a synthetic tripped circuit breaker inside the isolated demo sandbox."""
        with self._lock:
            lane = next((l for l in self.lanes if l["id"] == lane_id), None)
            if not lane:
                return False
            prov = str(lane["provider"])
            bkey = f"{prov}:{lane_id}:{instance}" if instance else f"{prov}:{lane_id}"
            self.tripped_breakers[bkey] = {
                "key": bkey,
                "provider": prov,
                "lane_id": lane_id,
                "instance": instance,
                "remaining_sec": round(max(1.0, float(remaining_sec)), 1),
                "fails": max(1, int(fails)),
                "reason": str(reason or "demo breaker tripped")[:140],
            }
            return True

    def reset_health(self, lane_id: str | None = None) -> bool:
        """Clear synthetic demo circuit breakers for one lane or all lanes."""
        with self._lock:
            if not lane_id:
                self.tripped_breakers.clear()
                return True
            lane = next((l for l in self.lanes if l["id"] == lane_id), None)
            if not lane:
                return False
            prefix = f"{lane['provider']}:{lane_id}"
            for k in [bk for bk in self.tripped_breakers if bk == prefix or bk.startswith(f"{prefix}:")]:
                self.tripped_breakers.pop(k, None)
            return True

    def pause_all(self) -> dict[str, Any]:
        """Idle-safe demo pause_all reporting paused and skipped_busy cloud lanes."""
        snap = self.fleet_snapshot()
        paused: list[str] = []
        skipped_busy: list[str] = []
        for lc in snap["lanes"]:
            if not (lc.get("enabled") and lc.get("supports_pause")):
                continue
            insts = lc.get("instances") or []
            any_busy = any(i.get("any_busy") for i in insts)
            any_idle = any(not i.get("any_busy") for i in insts)
            if any_busy:
                skipped_busy.append(lc["id"])
            if any_idle:
                paused.append(lc["id"])
        if paused and skipped_busy:
            msg = f"Paused {len(paused)} idle demo cloud lane(s); skipped busy: {', '.join(skipped_busy)} ($0 idle)"
        elif paused:
            msg = f"Paused {len(paused)} idle demo cloud lane(s) ($0 idle)"
        elif skipped_busy:
            msg = f"Skipped {len(skipped_busy)} busy demo cloud lane(s): {', '.join(skipped_busy)}"
        else:
            msg = "No active demo cloud lanes needed pausing"
        return {"ok": True, "paused": paused, "skipped_busy": skipped_busy, "message": msg}

    def doctor_report(self) -> dict[str, Any]:
        """Return 100% host-isolated synthetic diagnostics matching `diagnostics.collect_diagnostics()`."""
        snap = self.fleet_snapshot()
        with self._lock:
            lanes_copy = [copy.deepcopy(l) for l in self.lanes]
            hooks_copy = [copy.deepcopy(h) for h in self.hooks]
            breakers_copy = copy.deepcopy(self.tripped_breakers)

        warnings: list[str] = []
        cred_files = [
            {
                "name": f"{l['provider']}-{l['id']}.json",
                "path": f"~/.config/boxlane/credentials/{l['provider']}-{l['id']}.json",
                "mode": "0o600",
                "ok": True,
            }
            for l in lanes_copy
            if l.get("provider") != "local"
        ]
        credentials_audit = {
            "dir": "~/.config/boxlane/credentials",
            "exists": True,
            "dir_mode": "0o700",
            "dir_ok": True,
            "files": cred_files,
            "warnings": [],
            "ok": True,
        }

        tripped_breakers: list[dict[str, Any]] = []
        for bkey in sorted(breakers_copy):
            bval = breakers_copy[bkey]
            lid = str(bval.get("lane_id") or "")
            rem = float(bval.get("remaining_sec") or 0.0)
            fails = int(bval.get("fails") or 1)
            reason = str(bval.get("reason") or "")
            cli_hint = (
                f"boxlane lanes reset-health {shlex.quote(lid)}"
                if lid
                else "boxlane lanes reset-health"
            )
            py_hint = f"python3 -c \"from boxlane import health; health.reset({bkey!r})\""
            tripped_breakers.append({
                "key": bkey,
                "provider": str(bval.get("provider") or ""),
                "lane_id": lid,
                "instance": str(bval.get("instance") or ""),
                "remaining_sec": rem,
                "fails": fails,
                "failures": fails,
                "reason": reason,
                "reset_hint": f"{cli_hint}  (or: {py_hint})",
            })
            warnings.append(f"Circuit breaker tripped for {bkey}: {reason} (cooldown {rem}s)")

        lanes_summary = [
            {
                "stage": lc["stage"],
                "id": lc["id"],
                "provider": lc["provider"],
                "enabled": lc["enabled"],
                "state": lc["state"],
                "ready_reason": lc.get("ready_reason", ""),
                "config_reason": lc.get("config_reason", ""),
            }
            for lc in snap["lanes"]
        ]

        hooks_info = [
            {
                **h,
                "config_exists": bool(h.get("detected")),
                "json_valid": True,
                "json_error": "",
            }
            for h in hooks_copy
        ]

        return {
            "version": __version__,
            "python": sys.version.split()[0],
            "ok": len(warnings) == 0,
            "paths": {
                "config_file": "~/.config/boxlane/routing.json",
                "config_exists": True,
                "credentials_dir": "~/.config/boxlane/credentials",
                "credentials_dir_exists": True,
                "events_log": "~/.local/state/boxlane/events.jsonl",
                "lock_dir": "~/.local/state/boxlane/locks",
                "health_file": "~/.local/state/boxlane/health.json",
            },
            "host": snap["host"],
            "cli_tools": {
                tool: {"available": True, "path": f"/usr/local/bin/{tool}"}
                for tool in ("ssh", "rsync", "git", "gh", "freestyle", "instabox", "modal")
            },
            "python_sdks": {
                sdk: {"installed": True, "origin": f"/opt/boxlane-demo/lib/python/site-packages/{sdk}/__init__.py"}
                for sdk in ("modal", "e2b", "daytona")
            },
            "credentials": credentials_audit,
            "tripped_breakers": tripped_breakers,
            "lanes": lanes_summary,
            "hooks": hooks_info,
            "warnings": warnings,
        }

    def reorder_lanes(self, ids: list[str]) -> list[str]:
        with self._lock:
            by_id = {l["id"]: l for l in self.lanes}
            new_ord: list[dict[str, Any]] = []
            seen: set[str] = set()
            for lid in ids:
                if lid in by_id and lid not in seen:
                    new_ord.append(by_id[lid])
                    seen.add(lid)
            for l in self.lanes:
                if l["id"] not in seen:
                    new_ord.append(l)
            self.lanes = new_ord
            return [l["id"] for l in self.lanes]

    def kill_demo_slot(self, slot_id: str) -> None:
        sid = (slot_id or "").strip()
        if not sid:
            return
        with self._lock:
            if len(self.killed_demo_slots) < self.MAX_KILLED_SLOTS:
                self.killed_demo_slots.add(sid)

    def test_all_results(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "lane_id": l["id"],
                    "provider": l["provider"],
                    "ok": bool(l.get("enabled", True)),
                    "latency_ms": l.get("_latency_ms", 55),
                    "message": "Demo link healthy" if l.get("enabled", True) else "Disabled",
                }
                for l in self.lanes
            ]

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

        with self._lock:
            for idx, l in enumerate(self.lanes, start=1):
                meta = meta_by_kind.get(l["provider"], {})
                insts = l.get("_instances") or _compute_demo_instances(l)
                j_per = int(l.get("job_slots", 2))
                b_per = int(l.get("browser_slots", 1 if l.get("supports_browser", True) else 0))
                lane_label = l.get("label") or meta.get("name") or l["id"]
                lane_bkey = f"{l['provider']}:{l['id']}"
                lane_breaker = self.tripped_breakers.get(lane_bkey)
                inst_states = []
                lane_jobs = []
                j_busy_total = 0
                b_busy_total = 0
                tripped_inst_count = 0
                last_breaker_reason = ""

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
                                    "skipped": copy.deepcopy(spec["skipped"]),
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
                    ib = self.tripped_breakers.get(f"{lane_bkey}:{inst}") or lane_breaker
                    if ib:
                        tripped_inst_count += 1
                        last_breaker_reason = str(ib.get("reason") or "unhealthy")
                        inst_health = {
                            "ok": False,
                            "tripped": True,
                            "remaining_sec": float(ib.get("remaining_sec") or 0.0),
                            "fails": int(ib.get("fails") or 1),
                            "reason": last_breaker_reason,
                        }
                    else:
                        inst_health = {"ok": True, "tripped": False}
                    inst_states.append({
                        "instance": inst,
                        "browser_busy": bb,
                        "browser_total": b_per,
                        "job_busy": jb,
                        "job_total": j_per,
                        "any_busy": (jb > 0 or bb > 0),
                        "jobs": jobs,
                        "health": inst_health,
                    })
                all_tripped = bool(lane_breaker) or (bool(insts) and tripped_inst_count == len(insts))
                if not l.get("enabled", True):
                    state = "disabled"
                    ready_reason = ""
                elif all_tripped:
                    state = "degraded"
                    ready_reason = last_breaker_reason
                elif j_busy_total > 0 or b_busy_total > 0:
                    state = "busy"
                    ready_reason = ""
                else:
                    state = "ready"
                    ready_reason = ""
                clean_cfg = {k: copy.deepcopy(v) for k, v in l.items() if not k.startswith("_")}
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
                    "ready_reason": ready_reason,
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
                    "budget": copy.deepcopy(l.get("_budget") or {"ok": True, "label": "Unmetered", "used": None, "cap": None, "unit": "", "pct": None}),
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
                    "skipped": copy.deepcopy(e.get("skipped") or []),
                    "pinned": bool(e.get("pinned", False)),
                    "source": e.get("source") or "",
                })
            cloud_runs = 0
            local_runs = 0
            unrouted_runs = 0
            cpu_saved = 0.0
            for e in self.events:
                prov_norm = str(e.get("provider") or "").strip().lower()
                if prov_norm == "local":
                    local_runs += 1
                elif prov_norm not in ("", "local", "none", "unknown"):
                    cloud_runs += 1
                    cpu_saved += float(e["duration_sec"])
                else:
                    unrouted_runs += 1
            window_runs = len(self.events)
            ok_runs = sum(1 for e in self.events if e["ok"])
            settings_snap = copy.deepcopy(self.settings)
            hooks_summary = [
                {"id": h["id"], "name": h["name"], "detected": bool(h.get("detected")), "installed": bool(h.get("installed"))}
                for h in self.hooks
            ]
            scenarios = {
                "job": self._simulate_unlocked(is_browser=False, uses_docker=False, timeout_sec=300),
                "browser": self._simulate_unlocked(is_browser=True, uses_docker=False, timeout_sec=300),
                "docker": self._simulate_unlocked(is_browser=False, uses_docker=True, timeout_sec=300),
                "long": self._simulate_unlocked(is_browser=False, uses_docker=False, timeout_sec=720),
                "xlong": self._simulate_unlocked(is_browser=False, uses_docker=False, timeout_sec=1000),
            }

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
            "settings": settings_snap,
            "lanes": lane_cards,
            "active_jobs": active_jobs,
            "recent_events": recent_events,
            "recent_stats": {
                "window_runs": window_runs,
                "cloud_runs": cloud_runs,
                "local_runs": local_runs,
                "unrouted_runs": unrouted_runs,
                "offload_pct": round(100.0 * cloud_runs / window_runs, 1) if window_runs else None,
                "cpu_saved_sec": round(cpu_saved, 1),
                "ok_runs": ok_runs,
            },
            "hooks_summary": hooks_summary,
            "scenarios": scenarios,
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
        with self._lock:
            events_snapshot = [copy.deepcopy(e) for e in self.events]
        evs = []
        for e in events_snapshot:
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
        cloud_runs = 0
        local_runs = 0
        unrouted_runs = 0
        cloud_dur = 0.0
        for e in evs:
            prov_norm = str(e.get("provider") or "").strip().lower()
            if prov_norm == "local":
                local_runs += 1
            elif prov_norm not in ("", "local", "none", "unknown"):
                cloud_runs += 1
                cloud_dur += float(e["duration_sec"])
            else:
                unrouted_runs += 1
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
            "unrouted_runs": unrouted_runs,
            "offload_pct": round(100.0 * cloud_runs / total, 1) if total else 0.0,
            "local_cpu_saved_sec": round(cloud_dur, 1),
            "total_duration_sec": round(tot_dur, 1),
            "avg_duration_sec": round(tot_dur / total, 2) if total else 0.0,
            "by_workload": by_wl,
            "lane_shares": shares,
            "timeline": ledger._build_timeline(evs, range_sec),
            "events": evs[:limit],
        }

    def run_simulated(
        self,
        cmd: str,
        *,
        pin_lane: str | None = None,
        is_browser: bool = False,
        uses_docker: bool = False,
        timeout_sec: int = 60,
        allow_local: bool = True,
    ) -> dict[str, Any]:
        det_b, det_d = ledger.detect_workload_flags(cmd, is_browser=is_browser, uses_docker=uses_docker)
        wl = ledger.classify_workload(cmd, is_browser=det_b)
        now = time.time()
        with self._lock:
            sim = self._simulate_unlocked(
                is_browser=det_b,
                uses_docker=det_d,
                timeout_sec=timeout_sec,
                pin_lane=pin_lane,
                allow_local=allow_local,
            )
            if sim["selected_lane"] is None:
                reason = sim.get("reason") or "no eligible lane"
                self.events.insert(0, {
                    "v": 1, "ts": round(now, 2), "started": round(now - 0.05, 2), "ended": round(now, 2),
                    "duration_sec": 0.05, "wait_sec": 0.0, "lane_id": "none", "provider": "none", "instance": "none",
                    "slot": 0, "stage_idx": None, "workload": wl, "rc": 125, "ok": False,
                    "cwd": "/workspace/demo-repo", "project": "demo-repo", "cmd": cmd[:280],
                    "skipped": copy.deepcopy(sim["skipped"]), "pinned": bool(pin_lane), "source": "demo-playground",
                })
                if len(self.events) > self.MAX_EVENTS:
                    del self.events[self.MAX_EVENTS :]
                return {
                    "ok": False,
                    "rc": 125,
                    "lane_id": "none",
                    "provider": "none",
                    "instance": "none",
                    "duration_sec": 0.05,
                    "stdout": "",
                    "stderr": f"[boxlane] {reason}\n",
                    "reason": reason,
                    "skipped": copy.deepcopy(sim["skipped"]),
                }
            lid = sim["selected_lane"]
            prov = sim["provider"]
            inst = sim["instance"]
            self.events.insert(0, {
                "v": 1, "ts": round(now, 2), "started": round(now - 0.42, 2), "ended": round(now, 2),
                "duration_sec": 0.42, "wait_sec": 0.04, "lane_id": lid, "provider": prov, "instance": inst,
                "slot": 1, "stage_idx": sim["selected_stage"], "workload": wl, "rc": 0, "ok": True,
                "cwd": "/workspace/demo-repo", "project": "demo-repo", "cmd": cmd[:280],
                "skipped": copy.deepcopy(sim["skipped"]), "pinned": bool(pin_lane), "source": "demo-playground",
            })
            if len(self.events) > self.MAX_EVENTS:
                del self.events[self.MAX_EVENTS :]
        stdout = (
            f"\x1b[32m[demo]\x1b[0m Simulated execution on \x1b[1m{lid}\x1b[0m ({prov}:{inst})\n"
            f"$ {cmd}\n"
            f"Linux {inst} 6.8.0-boxlane #1 SMP x86_64 GNU/Linux\n"
            f"4 vCPU · 8.0 GiB RAM · warm cache hit\n"
            f"\x1b[32m✓ Completed cleanly in interactive demo sandbox (0 host commands executed)\x1b[0m\n"
        )
        return {
            "ok": True, "rc": 0, "lane_id": lid, "provider": prov, "instance": inst,
            "duration_sec": 0.42, "stdout": stdout, "stderr": "", "reason": "",
            "skipped": sim["skipped"],
        }
