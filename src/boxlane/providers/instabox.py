"""InstaBox cloud micro-VM provider driver (multi-account support, cooldown/runway aware)."""
from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import threading
import time
from typing import Any

from boxlane import health, platform as bl_platform, slots, sync
from boxlane.health import EXIT_INFRA_UNAVAILABLE, EXIT_SLOT_BUSY
from boxlane.providers.base import AuthField, ConfigField, ProviderDriver, ProviderMeta, RunRequest, RunResult
from boxlane.security import load_credentials


def _instabox_bin() -> str | None:
    return bl_platform.find_executable("instabox")


def _instabox_env(lane: dict[str, Any], creds: dict[str, Any]) -> dict[str, str]:
    env = os.environ.copy()
    ib = _instabox_bin()
    if ib:
        ib_dir = os.path.dirname(ib)
        if ib_dir and ib_dir not in env.get("PATH", "").split(os.pathsep):
            env["PATH"] = f"{ib_dir}{os.pathsep}{env.get('PATH', '')}"
    cfg_dir = str(lane.get("config_dir") or creds.get("config_dir") or "").strip()
    if cfg_dir:
        expanded = os.path.expanduser(cfg_dir)
        env["INSTABOX_CONFIG_DIR"] = expanded
        env["XDG_CONFIG_HOME"] = expanded
    api_key = str(creds.get("api_key") or "").strip()
    if api_key:
        env["INSTABOX_API_KEY"] = api_key
    return env


class InstaBoxProvider(ProviderDriver):
    meta = ProviderMeta(
        kind="instabox",
        name="InstaBox",
        tagline="Fast x86_64 AMD EPYC micro-VMs with persistent /data, Docker & streaming exec",
        category="cloud-vm",
        specs="4 vCPU AMD EPYC / 8 GiB RAM / 20 GiB /data",
        pricing="Free tier (session runway + cooldown) or paid",
        docs_url="https://instabox.dev",
        supports_docker=True,
        supports_browser=True,
        default_max_timeout_sec=600,
        default_job_slots=2,
        default_browser_slots=1,
        supports_provision=False,
        supports_pause=False,
        supports_prune=True,
        auth_fields=[
            AuthField("api_key", "InstaBox API Key (optional if CLI logged in)", "secret", False, "ib_...", "Or authenticate via `instabox login`"),
            AuthField("config_dir", "Config Directory (optional, for extra accounts)", "path", False, "~/.config/instabox", "Separate CLI config dir for secondary accounts"),
        ],
        config_fields=[
            ConfigField("box", "Box Name", "text", "boxlane-worker", "Name of your InstaBox machine"),
            ConfigField("min_runway_min", "Min runway before cooldown (min)", "number", 10),
            ConfigField("max_timeout_sec", "Max timeout (seconds)", "number", 600),
            ConfigField("job_slots", "Concurrent job slots", "number", 2),
        ],
        default_lane={
            "id": "instabox",
            "provider": "instabox",
            "label": "InstaBox",
            "enabled": True,
            "box": "boxlane-worker",
            "max_timeout_sec": 600,
            "supports_docker": True,
            "supports_browser": True,
            "browser_slots": 1,
            "job_slots": 2,
            "min_runway_min": 10,
        },
    )

    def _creds(self, lane: dict[str, Any]) -> dict[str, Any]:
        return load_credentials(f"instabox-{lane['id']}") or load_credentials("instabox")

    def instances(self, lane: dict[str, Any]) -> list[str]:
        return [str(lane.get("box") or "boxlane-worker")]

    def is_configured(self, lane: dict[str, Any]) -> tuple[bool, str]:
        if not _instabox_bin():
            return False, "instabox CLI not installed (`npm i -g instabox`)"
        if not str(lane.get("box") or "").strip():
            return False, "box name not configured"
        return True, "CLI installed"

    _info_cache: dict[tuple[str, str, str], tuple[float, dict[str, Any] | None, str]] = {}
    _refreshing: set[tuple[str, str, str]] = set()
    _cache_lock = threading.Lock()

    def _fetch_info_sync(self, lane: dict[str, Any], cache_key: tuple[str, str, str]) -> tuple[dict[str, Any] | None, str]:
        ib = _instabox_bin()
        if not ib:
            return None, "instabox CLI missing"
        box = cache_key[1]
        now = time.monotonic()
        try:
            p = subprocess.run(
                [ib, "get", box, "--json"],
                env=_instabox_env(lane, self._creds(lane)),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if p.returncode != 0:
                err = (p.stderr or p.stdout or f"exit {p.returncode}").strip()[:180]
                with self._cache_lock:
                    self._info_cache[cache_key] = (now, None, err)
                return None, err
            info = json.loads(p.stdout)
            with self._cache_lock:
                self._info_cache[cache_key] = (now, info, "")
            return info, ""
        except Exception as exc:
            err = str(exc)
            with self._cache_lock:
                self._info_cache[cache_key] = (now, None, err)
            return None, err

    def _trigger_bg_refresh(self, lane: dict[str, Any], cache_key: tuple[str, str, str]) -> None:
        with self._cache_lock:
            if cache_key in self._refreshing:
                return
            self._refreshing.add(cache_key)
        lane_copy = dict(lane)

        def _worker() -> None:
            try:
                self._fetch_info_sync(lane_copy, cache_key)
            finally:
                with self._cache_lock:
                    self._refreshing.discard(cache_key)

        threading.Thread(target=_worker, daemon=True).start()

    def _get_info(
        self,
        lane: dict[str, Any],
        *,
        max_age_sec: float = 30.0,
        non_blocking: bool = False,
    ) -> tuple[dict[str, Any] | None, str]:
        ib = _instabox_bin()
        if not ib:
            return None, "instabox CLI missing"
        box = self.instances(lane)[0]
        cfg_dir = str(lane.get("config_dir") or "")
        cache_key = (str(lane.get("id") or ""), box, cfg_dir)
        now = time.monotonic()
        with self._cache_lock:
            cached = self._info_cache.get(cache_key)
        if cached is not None:
            ts, cached_info, cached_err = cached
            if max_age_sec > 0 and (now - ts) < max_age_sec:
                return cached_info, cached_err
            if non_blocking:
                self._trigger_bg_refresh(lane, cache_key)
                return cached_info, cached_err
        if non_blocking:
            self._trigger_bg_refresh(lane, cache_key)
            return {"status": "probing"}, ""
        return self._fetch_info_sync(lane, cache_key)

    def check_ready(
        self,
        lane: dict[str, Any],
        *,
        is_browser: bool = False,
        uses_docker: bool = False,
        cwd: str = "",
        non_blocking: bool = False,
    ) -> tuple[bool, str, str | None]:
        ok, reason = self.is_configured(lane)
        if not ok:
            return False, reason, None
        box = self.instances(lane)[0]
        h_ok, h_reason = health.check(f"instabox:{lane['id']}:{box}")
        if not h_ok:
            return False, h_reason, None

        info = slots.inspect_instance_slots(
            lane["id"],
            box,
            job_slots=int(lane.get("job_slots", 2)),
            browser_slots=int(lane.get("browser_slots", 1)),
        )
        if is_browser:
            if info["any_busy"]:
                return False, "busy", None
        else:
            if info["browser_busy"] > 0 or info["job_busy"] >= info["job_total"]:
                return False, "busy", None
            jpaths = [slots.slot_lock_path(lane["id"], box, "job", i) for i in range(1, info["job_total"] + 1)]
            if cwd and slots.instance_has_active_cwd(jpaths, cwd):
                return False, "same-repo busy", None

        # Check live cooldown / runway if CLI responds
        box_info, err = self._get_info(lane, non_blocking=non_blocking)
        if box_info is None:
            return False, f"unreachable: {err}", None
        cooldown_until = box_info.get("cooldown_until") or box_info.get("cooldownUntil")
        if isinstance(cooldown_until, str) and cooldown_until:
            try:
                dt = datetime.datetime.fromisoformat(cooldown_until.replace("Z", "+00:00"))
                if dt.timestamp() > time.time():
                    return False, "cooldown active", None
            except ValueError:
                pass
        # Respect min_runway_min before session cooldown triggers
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
                return False, f"low runway ({rem_min:.1f}m < {min_rw:.0f}m)", None
        return True, "ready", box

    def run(self, lane: dict[str, Any], req: RunRequest, *, instance: str | None = None) -> RunResult:
        t0 = time.monotonic()
        ib = _instabox_bin()
        box = instance or self.instances(lane)[0]
        if not ib:
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "instabox", box, 0.0, infra_error=True, reason="instabox CLI missing")

        lease = slots.try_acquire_slot(
            lane_id=lane["id"],
            provider="instabox",
            instance=box,
            is_browser=req.is_browser,
            job_slots=int(lane.get("job_slots", 2)),
            browser_slots=int(lane.get("browser_slots", 1)),
            exclusive_browser=True,
            cwd=str(req.workdir),
            cmd=req.cmd,
        )
        if lease is None:
            return RunResult(EXIT_SLOT_BUSY, lane["id"], "instabox", box, round(time.monotonic() - t0, 2), slot_busy=True, reason="slot busy")

        env = _instabox_env(lane, self._creds(lane))
        slug = sync.slugify_project(req.workdir)
        remote_dir = f"/data/offload/{slug}"
        timeout = min(int(req.timeout_sec), int(lane.get("max_timeout_sec", 600)))

        try:
            with lease:
                if not req.no_sync:
                    tar_bytes, _ = sync.build_sync_tar_bytes(req.workdir, extra_includes=req.extra_includes)
                    sync_cmd = sync.build_sync_extract_cmd(remote_dir)
                    sp = subprocess.run(
                        [ib, "exec", box, "--stdin", "--timeout", "120", "--", "bash", "-c", sync_cmd],
                        input=tar_bytes,
                        env=env,
                        capture_output=True,
                        timeout=140,
                        check=False,
                    )
                    if sp.returncode != 0:
                        msg = (sp.stderr or sp.stdout or b"").decode("utf-8", errors="replace").strip()[:200]
                        health.record(f"instabox:{lane['id']}:{box}", False, msg)
                        return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "instabox", box, round(time.monotonic() - t0, 2), infra_error=True, stderr=msg, reason=msg)

                script = sync.build_remote_exec_script(
                    remote_dir,
                    req.cmd,
                    install_mode=req.install_mode,
                    is_browser=req.is_browser,
                    extra_env=req.extra_env,
                    cache_root="/data/caches",
                    playwright_path="/data/ms-playwright",
                )
                try:
                    ep = subprocess.run(
                        [ib, "exec", box, "--stream", "--stdin", "--timeout", str(timeout), "--", "bash", "-s"],
                        input=script.encode("utf-8"),
                        env=env,
                        stdout=subprocess.PIPE if req.capture_output else None,
                        stderr=subprocess.PIPE if req.capture_output else None,
                        timeout=timeout + 30,
                        check=False,
                    )
                except subprocess.TimeoutExpired as to_exc:
                    out_raw = to_exc.stdout if req.capture_output else b""
                    err_raw = to_exc.stderr if req.capture_output else b""
                    out_str = out_raw.decode("utf-8", errors="replace") if isinstance(out_raw, (bytes, bytearray)) else (out_raw or "")
                    err_str = err_raw.decode("utf-8", errors="replace") if isinstance(err_raw, (bytes, bytearray)) else (err_raw or "")
                    return RunResult(
                        rc=124,
                        lane_id=lane["id"],
                        provider="instabox",
                        instance=box,
                        duration_sec=round(time.monotonic() - t0, 2),
                        stdout=out_str,
                        stderr=err_str,
                        reason="command timed out",
                    )

                pull_warn = ""
                specs = sync.parse_pull_specs(req.pull_specs)
                if specs:
                    pack_cmd = sync.build_pull_pack_cmd(remote_dir, specs, base64_output=True)
                    try:
                        pp = subprocess.run(
                            [ib, "exec", box, "--stream", "--timeout", "120", "--", "bash", "-c", pack_cmd],
                            env=env,
                            capture_output=True,
                            text=True,
                            timeout=140,
                            check=False,
                        )
                        if pp.returncode == 0 and pp.stdout:
                            sync.unpack_pull_base64(pp.stdout, req.workdir, specs)
                    except Exception as pull_exc:
                        pull_warn = f"boxlane: artifact pull failed: {pull_exc}"
                        if not req.capture_output:
                            sys.stderr.write(pull_warn + "\n")
                            sys.stderr.flush()

                health.record(f"instabox:{lane['id']}:{box}", True)
                stderr_out = (ep.stderr or b"").decode("utf-8", errors="replace") if req.capture_output else ""
                if pull_warn and req.capture_output:
                    stderr_out = f"{stderr_out}\n{pull_warn}" if stderr_out else pull_warn
                return RunResult(
                    rc=int(ep.returncode),
                    lane_id=lane["id"],
                    provider="instabox",
                    instance=box,
                    duration_sec=round(time.monotonic() - t0, 2),
                    stdout=(ep.stdout or b"").decode("utf-8", errors="replace") if req.capture_output else "",
                    stderr=stderr_out,
                    reason=pull_warn,
                )
        except Exception as exc:
            health.record(f"instabox:{lane['id']}:{box}", False, str(exc))
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "instabox", box, round(time.monotonic() - t0, 2), infra_error=True, stderr=str(exc), reason=str(exc))

    def test_connection(self, lane: dict[str, Any]) -> tuple[bool, str]:
        info, err = self._get_info(lane, max_age_sec=0.0)
        if info is None:
            return False, err
        state = info.get("status") or info.get("state") or "ok"
        return True, f"Box `{self.instances(lane)[0]}` reachable (state: {state})"

    def prune(self, lane: dict[str, Any], *, prune_all: bool = False, instance: str | None = None) -> tuple[bool, str]:
        ib = _instabox_bin()
        if not ib:
            return False, "instabox CLI missing"
        box = instance or self.instances(lane)[0]
        cmd = "rm -rf /data/offload/* && mkdir -p /data/offload" if prune_all else "find /data/offload -mindepth 1 -maxdepth 1 -mtime +2 -exec rm -rf {} +"
        p = subprocess.run([ib, "exec", box, "--timeout", "60", "--", "bash", "-c", cmd], env=_instabox_env(lane, self._creds(lane)), capture_output=True, text=True, timeout=75, check=False)
        if p.returncode == 0:
            return True, f"Pruned /data/offload on {box}"
        return False, (p.stderr or f"exit {p.returncode}").strip()[:200]
