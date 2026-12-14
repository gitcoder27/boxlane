"""Local host fallback provider (browser-slot & test-slot concurrency gate + resource caps)."""
from __future__ import annotations

import os
import signal
import subprocess
import time
from typing import Any

from boxlane import platform as bl_platform
from boxlane import slots
from boxlane.health import EXIT_SLOT_BUSY
from boxlane.providers.base import ConfigField, ProviderDriver, ProviderMeta, RunRequest, RunResult

WORKER_CAP_ENV = {
    "UV_THREADPOOL_SIZE": "2",
    "GOMAXPROCS": "2",
    "RAYON_NUM_THREADS": "2",
    "CARGO_BUILD_JOBS": "2",
    "MAKEFLAGS": "-j2",
    "VITEST_MAX_WORKERS": "1",
    "JEST_WORKERS": "1",
    "PLAYWRIGHT_WORKERS": "1",
    "NEXT_TELEMETRY_DISABLED": "1",
}


class LocalProvider(ProviderDriver):
    meta = ProviderMeta(
        kind="local",
        name="Local Host",
        tagline="Built-in local fallback with flock concurrency slots, nice/ionice, and worker caps",
        category="local",
        specs="Local CPU/RAM (flock gated)",
        pricing="$0 (uses local machine)",
        docs_url="",
        supports_docker=True,
        supports_browser=True,
        default_max_timeout_sec=900,
        default_job_slots=2,
        default_browser_slots=1,
        supports_provision=False,
        supports_pause=False,
        supports_prune=False,
        auth_fields=[],
        config_fields=[
            ConfigField("job_slots", "Max concurrent test/build slots", "number", 2),
            ConfigField("browser_slots", "Max concurrent browser slots", "number", 1),
            ConfigField("spillover_max_load", "Max 1m load for unit spillover", "number", 3.0),
            ConfigField("min_free_ram_gib", "Min free RAM (GiB) to accept jobs", "number", 1.5),
            ConfigField("max_timeout_sec", "Max runtime (seconds)", "number", 900),
        ],
        default_lane={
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
        },
    )

    def instances(self, lane: dict[str, Any]) -> list[str]:
        return ["host"]

    def check_ready(
        self,
        lane: dict[str, Any],
        *,
        is_browser: bool = False,
        uses_docker: bool = False,
        cwd: str = "",
    ) -> tuple[bool, str, str | None]:
        min_ram = float(lane.get("min_free_ram_gib", 1.5))
        avail_ram = bl_platform.mem_available_gib()
        if avail_ram < min_ram:
            return False, f"low free RAM ({avail_ram:.1f} < {min_ram:.1f} GiB)", None

        max_load = float(lane.get("spillover_max_load", 3.0))
        l1 = bl_platform.load_1m()
        if l1 > max_load:
            return False, f"high host load ({l1:.2f} > {max_load:.1f})", None

        info = slots.inspect_instance_slots(
            lane["id"],
            "host",
            job_slots=int(lane.get("job_slots", 2)),
            browser_slots=int(lane.get("browser_slots", 1)),
        )
        if is_browser:
            if info["browser_busy"] >= info["browser_total"]:
                return False, "local browser slot busy", None
        else:
            if info["job_busy"] >= info["job_total"]:
                return False, "local test slots busy", None
        return True, "ready", "host"

    def run(self, lane: dict[str, Any], req: RunRequest, *, instance: str | None = None) -> RunResult:
        t0 = time.monotonic()
        inst = instance or "host"
        lease = slots.try_acquire_slot(
            lane_id=lane["id"],
            provider="local",
            instance=inst,
            is_browser=req.is_browser,
            job_slots=int(lane.get("job_slots", 2)),
            browser_slots=int(lane.get("browser_slots", 1)),
            exclusive_browser=False,
            cwd=str(req.workdir),
            cmd=req.cmd,
            prevent_same_cwd=False,
        )
        if lease is None:
            return RunResult(
                rc=EXIT_SLOT_BUSY,
                lane_id=lane["id"],
                provider="local",
                instance=inst,
                duration_sec=round(time.monotonic() - t0, 2),
                slot_busy=True,
                reason="local slot busy",
            )

        env = os.environ.copy()
        for k, v in WORKER_CAP_ENV.items():
            env.setdefault(k, v)
        for kv in req.extra_env:
            if "=" in kv:
                k, v = kv.split("=", 1)
                env[k] = v
        env["BOXLANE_LOCAL_SLOT"] = f"{'browser' if req.is_browser else 'job'}:{lease.slot_num}"

        nice_level = 10 if req.is_browser else 15
        prefix = bl_platform.low_priority_prefix(nice_level=nice_level, idle_io=True)
        argv = prefix + ["bash", "-lc", req.cmd]

        timeout = max(1, min(int(req.timeout_sec), int(lane.get("max_timeout_sec", 900))))

        try:
            with lease:
                proc = subprocess.Popen(
                    argv,
                    cwd=str(req.workdir),
                    env=env,
                    stdout=subprocess.PIPE if req.capture_output else None,
                    stderr=subprocess.PIPE if req.capture_output else None,
                    text=req.capture_output,
                    start_new_session=True,
                )
                try:
                    out, err = proc.communicate(timeout=timeout)
                    rc = int(proc.returncode or 0)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except OSError:
                            pass
                    try:
                        out, err = proc.communicate(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except OSError:
                            pass
                        out, err = proc.communicate()
                    rc = 124
            return RunResult(
                rc=rc,
                lane_id=lane["id"],
                provider="local",
                instance=inst,
                duration_sec=round(time.monotonic() - t0, 2),
                stdout=out or "",
                stderr=err or "",
                reason="command timed out" if rc == 124 else "",
            )
        except Exception as exc:
            return RunResult(
                rc=1,
                lane_id=lane["id"],
                provider="local",
                instance=inst,
                duration_sec=round(time.monotonic() - t0, 2),
                stderr=str(exc),
                reason=str(exc),
            )

    def test_connection(self, lane: dict[str, Any]) -> tuple[bool, str]:
        snap = bl_platform.host_snapshot()
        return True, f"Local host ready ({snap['cores']} cores, load {snap['load'][0]}, {snap['mem_available_gib']} GiB RAM free)"
