"""Freestyle KVM micro-VM pool provider (Docker + Playwright, <400ms resume, instant auto-pause)."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from typing import Any

from boxlane import health, ledger, platform as bl_platform, slots, sync
from boxlane.health import EXIT_INFRA_UNAVAILABLE, EXIT_SLOT_BUSY
from boxlane.providers.base import AuthField, ConfigField, ProviderDriver, ProviderMeta, RunRequest, RunResult
from boxlane.security import load_credentials


def _freestyle_bin() -> str | None:
    return bl_platform.find_executable("freestyle")


class FreestyleProvider(ProviderDriver):
    meta = ProviderMeta(
        kind="freestyle",
        name="Freestyle",
        tagline="Fast KVM micro-VMs (<400ms resume, Docker-in-Docker, Playwright, instant $0 idle pause)",
        category="cloud-vm",
        specs="4 vCPU AMD EPYC Milan / 8 GiB RAM / 32 GiB disk",
        pricing="200 vCPU-hrs & 400 GiB-hrs/mo free ($0 paused)",
        docs_url="https://www.freestyle.sh/docs",
        supports_docker=True,
        supports_browser=True,
        default_max_timeout_sec=1200,
        default_job_slots=2,
        default_browser_slots=1,
        supports_provision=False,
        supports_pause=True,
        supports_prune=True,
        auth_fields=[
            AuthField("api_key", "Freestyle API Key", "secret", True, "fs_...", "From freestyle.sh dashboard", "FREESTYLE_API_KEY"),
        ],
        config_fields=[
            ConfigField("vms", "VM Names (comma-separated)", "list", ["fs-offload", "fs-offload-2"]),
            ConfigField("monthly_vcpu_hrs_cap", "Monthly vCPU-hr cap", "number", 180.0),
            ConfigField("docker_reserve_vcpu_hrs", "Docker-only reserve (vCPU-hrs)", "number", 20.0),
            ConfigField("max_timeout_sec", "Max timeout (seconds)", "number", 1200),
        ],
        default_lane={
            "id": "freestyle",
            "provider": "freestyle",
            "label": "Freestyle Pool",
            "enabled": True,
            "vms": ["fs-offload", "fs-offload-2"],
            "max_timeout_sec": 1200,
            "supports_docker": True,
            "supports_browser": True,
            "browser_slots": 1,
            "job_slots": 2,
            "monthly_vcpu_hrs_cap": 180.0,
            "monthly_gib_hrs_cap": 360.0,
            "docker_reserve_vcpu_hrs": 20.0,
        },
    )

    def _api_key(self, lane: dict[str, Any]) -> str:
        creds = load_credentials(f"freestyle-{lane['id']}") or load_credentials("freestyle")
        return str(creds.get("api_key") or os.environ.get("FREESTYLE_API_KEY") or "").strip()

    def _env(self, lane: dict[str, Any]) -> dict[str, str]:
        env = os.environ.copy()
        fs = _freestyle_bin()
        if fs:
            fs_dir = os.path.dirname(fs)
            if fs_dir and fs_dir not in env.get("PATH", "").split(os.pathsep):
                env["PATH"] = f"{fs_dir}{os.pathsep}{env.get('PATH', '')}"
        key = self._api_key(lane)
        if key:
            env["FREESTYLE_API_KEY"] = key
        return env

    def instances(self, lane: dict[str, Any]) -> list[str]:
        vms = lane.get("vms")
        if isinstance(vms, list) and vms:
            return [str(v).strip() for v in vms if str(v).strip()]
        if isinstance(vms, str) and vms.strip():
            return [v.strip() for v in vms.split(",") if v.strip()]
        return ["fs-offload"]

    def is_configured(self, lane: dict[str, Any]) -> tuple[bool, str]:
        if not _freestyle_bin():
            return False, "freestyle CLI not installed"
        if not self._api_key(lane):
            return False, "FREESTYLE_API_KEY not configured"
        return True, "configured"

    def budget_status(self, lane: dict[str, Any], *, uses_docker: bool = False) -> dict[str, Any]:
        cap = float(lane.get("monthly_vcpu_hrs_cap", 180.0))
        reserve = float(lane.get("docker_reserve_vcpu_hrs", 20.0))
        used, _ = ledger.sum_usage("freestyle", "vcpu_hrs", monthly=True)
        eff_cap = cap if uses_docker else max(0.0, cap - reserve)
        ok = used < eff_cap
        return {
            "ok": ok,
            "label": f"{used:.1f} / {cap:.0f} vCPU-h mo",
            "used": round(used, 2),
            "cap": cap,
            "unit": "vCPU-h",
            "pct": round(100.0 * used / cap, 1) if cap > 0 else None,
            "reason": "" if ok else ("Freestyle monthly cap reached" if uses_docker else "Freestyle reserved for Docker jobs"),
        }

    def check_ready(
        self,
        lane: dict[str, Any],
        *,
        is_browser: bool = False,
        uses_docker: bool = False,
        cwd: str = "",
    ) -> tuple[bool, str, str | None]:
        ok, reason = self.is_configured(lane)
        if not ok:
            return False, reason, None
        bud = self.budget_status(lane, uses_docker=uses_docker)
        if not bud["ok"]:
            return False, bud["reason"], None

        for vm in self.instances(lane):
            h_ok, _ = health.check(f"freestyle:{lane['id']}:{vm}")
            if not h_ok:
                continue
            info = slots.inspect_instance_slots(
                lane["id"],
                vm,
                job_slots=int(lane.get("job_slots", 2)),
                browser_slots=int(lane.get("browser_slots", 1)),
            )
            if is_browser:
                if not info["any_busy"]:
                    return True, "ready", vm
            else:
                if info["browser_busy"] == 0 and info["job_busy"] < info["job_total"]:
                    jpaths = [slots.slot_lock_path(lane["id"], vm, "job", i) for i in range(1, info["job_total"] + 1)]
                    if not (cwd and slots.instance_has_active_cwd(jpaths, cwd)):
                        return True, "ready", vm
        return False, "all Freestyle VMs busy or unhealthy", None

    def _pause_if_idle(self, lane: dict[str, Any], vm: str) -> None:
        fs = _freestyle_bin()
        if not fs:
            return
        with slots.lifecycle_lock(f"freestyle-{lane['id']}-{vm}", timeout=30.0) as locked:
            if not locked:
                return
            info = slots.inspect_instance_slots(
                lane["id"],
                vm,
                job_slots=int(lane.get("job_slots", 2)),
                browser_slots=int(lane.get("browser_slots", 1)),
            )
            if not info["any_busy"]:
                try:
                    subprocess.run([fs, "vm", "pause", vm], env=self._env(lane), capture_output=True, timeout=45, check=False)
                except Exception:
                    pass

    def run(self, lane: dict[str, Any], req: RunRequest, *, instance: str | None = None) -> RunResult:
        t0 = time.monotonic()
        fs = _freestyle_bin()
        vm = instance or self.instances(lane)[0]
        if not fs:
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "freestyle", vm, 0.0, infra_error=True, reason="freestyle CLI missing")

        lease = slots.try_acquire_slot(
            lane_id=lane["id"],
            provider="freestyle",
            instance=vm,
            is_browser=req.is_browser,
            job_slots=int(lane.get("job_slots", 2)),
            browser_slots=int(lane.get("browser_slots", 1)),
            exclusive_browser=True,
            cwd=str(req.workdir),
            cmd=req.cmd,
        )
        if lease is None:
            return RunResult(EXIT_SLOT_BUSY, lane["id"], "freestyle", vm, round(time.monotonic() - t0, 2), slot_busy=True, reason="VM busy")

        env = self._env(lane)
        slug = sync.slugify_project(req.workdir)
        remote_dir = f"/srv/offload/{slug}"
        timeout_ms = min(int(req.timeout_sec), int(lane.get("max_timeout_sec", 1200))) * 1000

        try:
            with lease:
                with slots.lifecycle_lock(f"freestyle-{lane['id']}-{vm}", timeout=60.0):
                    subprocess.run([fs, "vm", "start", vm], env=env, capture_output=True, timeout=60, check=False)

                if not req.no_sync:
                    tar_path, _, _ = sync.build_sync_tarball(req.workdir, extra_includes=req.extra_includes)
                    remote_tar = f"/tmp/boxlane-sync-{os.getpid()}-{uuid.uuid4().hex[:8]}.tar.gz"
                    try:
                        wp = subprocess.run(
                            [fs, "vm", "fs", "write", vm, remote_tar, tar_path],
                            env=env,
                            capture_output=True,
                            text=True,
                            timeout=140,
                            check=False,
                        )
                    finally:
                        try:
                            os.unlink(tar_path)
                        except OSError:
                            pass
                    if wp.returncode != 0:
                        msg = (wp.stderr or wp.stdout or f"exit {wp.returncode}").strip()[:200]
                        health.record(f"freestyle:{lane['id']}:{vm}", False, msg)
                        return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "freestyle", vm, round(time.monotonic() - t0, 2), infra_error=True, stderr=msg, reason=msg)

                    sync_cmd = sync.build_sync_extract_cmd(remote_dir, tar_path=remote_tar)
                    sp = subprocess.run([fs, "vm", "exec", vm, "--timeout-ms", "120000", "--", "bash", "-c", sync_cmd], env=env, capture_output=True, text=True, timeout=140, check=False)
                    if sp.returncode != 0:
                        msg = (sp.stderr or sp.stdout or f"exit {sp.returncode}").strip()[:200]
                        health.record(f"freestyle:{lane['id']}:{vm}", False, msg)
                        return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "freestyle", vm, round(time.monotonic() - t0, 2), infra_error=True, stderr=msg, reason=msg)

                script = sync.build_remote_exec_script(
                    remote_dir,
                    req.cmd,
                    install_mode=req.install_mode,
                    is_browser=req.is_browser,
                    extra_env=req.extra_env,
                    cache_root="/srv/caches",
                    playwright_path="/srv/ms-playwright",
                )
                try:
                    ep = subprocess.run(
                        [fs, "vm", "exec", vm, "--timeout-ms", str(timeout_ms), "--", "bash", "-c", script],
                        env=env,
                        stdout=subprocess.PIPE if req.capture_output else None,
                        stderr=subprocess.PIPE if req.capture_output else None,
                        text=req.capture_output,
                        timeout=int(timeout_ms / 1000) + 45,
                        check=False,
                    )
                except subprocess.TimeoutExpired as to_exc:
                    dur = round(time.monotonic() - t0, 2)
                    ledger.record_usage(
                        "freestyle",
                        {
                            "vm": vm,
                            "duration_sec": dur,
                            "vcpu_hrs": round((dur / 3600.0) * 4, 5),
                            "gib_hrs": round((dur / 3600.0) * 8, 5),
                            "rc": 124,
                        },
                    )
                    out_raw = to_exc.stdout if req.capture_output else ""
                    err_raw = to_exc.stderr if req.capture_output else ""
                    out_str = out_raw.decode("utf-8", errors="replace") if isinstance(out_raw, (bytes, bytearray)) else (out_raw or "")
                    err_str = err_raw.decode("utf-8", errors="replace") if isinstance(err_raw, (bytes, bytearray)) else (err_raw or "")
                    return RunResult(
                        rc=124,
                        lane_id=lane["id"],
                        provider="freestyle",
                        instance=vm,
                        duration_sec=dur,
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
                            [fs, "vm", "exec", vm, "--timeout-ms", "120000", "--", "bash", "-c", pack_cmd],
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

                dur = round(time.monotonic() - t0, 2)
                ledger.record_usage("freestyle", {"vm": vm, "duration_sec": dur, "vcpu_hrs": round((dur / 3600.0) * 4, 5), "gib_hrs": round((dur / 3600.0) * 8, 5), "rc": ep.returncode})
                health.record(f"freestyle:{lane['id']}:{vm}", True)
                stderr_out = ep.stderr or "" if req.capture_output else ""
                if pull_warn and req.capture_output:
                    stderr_out = f"{stderr_out}\n{pull_warn}" if stderr_out else pull_warn
                return RunResult(
                    rc=int(ep.returncode),
                    lane_id=lane["id"],
                    provider="freestyle",
                    instance=vm,
                    duration_sec=dur,
                    stdout=ep.stdout or "" if req.capture_output else "",
                    stderr=stderr_out,
                    reason=pull_warn,
                )
        except Exception as exc:
            health.record(f"freestyle:{lane['id']}:{vm}", False, str(exc))
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "freestyle", vm, round(time.monotonic() - t0, 2), infra_error=True, stderr=str(exc), reason=str(exc))
        finally:
            lease.release()
            self._pause_if_idle(lane, vm)

    def pause(self, lane: dict[str, Any], *, instance: str | None = None, only_idle: bool = False) -> tuple[bool, str]:
        fs = _freestyle_bin()
        if not fs:
            return False, "freestyle CLI missing"
        targets = [instance] if instance else self.instances(lane)
        paused: list[str] = []
        skipped_busy: list[str] = []
        for vm in targets:
            if only_idle:
                with slots.lifecycle_lock(f"freestyle-{lane['id']}-{vm}", timeout=10.0) as locked:
                    if not locked:
                        skipped_busy.append(vm)
                        continue
                    info = slots.inspect_instance_slots(
                        lane["id"],
                        vm,
                        job_slots=int(lane.get("job_slots", 2)),
                        browser_slots=int(lane.get("browser_slots", 1)),
                    )
                    if info["any_busy"]:
                        skipped_busy.append(vm)
                        continue
                    p = subprocess.run([fs, "vm", "pause", vm], env=self._env(lane), capture_output=True, text=True, timeout=45, check=False)
                    if p.returncode == 0:
                        paused.append(vm)
            else:
                p = subprocess.run([fs, "vm", "pause", vm], env=self._env(lane), capture_output=True, text=True, timeout=45, check=False)
                if p.returncode == 0:
                    paused.append(vm)
        if paused and skipped_busy:
            return True, f"Paused {', '.join(paused)} (skipped busy: {', '.join(skipped_busy)})"
        if paused:
            return True, f"Paused {', '.join(paused)}"
        if skipped_busy:
            return False, f"Skipped busy Freestyle VM(s): {', '.join(skipped_busy)}"
        return False, "Failed to pause Freestyle VMs"

    def prune(self, lane: dict[str, Any], *, prune_all: bool = False, instance: str | None = None) -> tuple[bool, str]:
        fs = _freestyle_bin()
        if not fs:
            return False, "freestyle CLI missing"
        targets = [instance] if instance else self.instances(lane)
        cmd = "rm -rf /srv/offload/* && mkdir -p /srv/offload" if prune_all else "find /srv/offload -mindepth 1 -maxdepth 1 -mtime +2 -exec rm -rf {} +"
        env = self._env(lane)
        pruned: list[str] = []
        errors: list[str] = []
        for vm in targets:
            try:
                p = subprocess.run(
                    [fs, "vm", "exec", vm, "--timeout-ms", "60000", "--", "bash", "-c", cmd],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=75,
                    check=False,
                )
                if p.returncode == 0:
                    pruned.append(vm)
                else:
                    errors.append(f"{vm}: {(p.stderr or f'exit {p.returncode}').strip()[:140]}")
            except Exception as exc:
                errors.append(f"{vm}: {str(exc)[:140]}")
            finally:
                self._pause_if_idle(lane, vm)
        if pruned and not errors:
            return True, f"Pruned /srv/offload on {', '.join(pruned)}"
        if pruned and errors:
            return False, f"Pruned {', '.join(pruned)}; failed: {'; '.join(errors)}"[:200]
        return False, ("; ".join(errors) or "prune failed")[:200]

    def test_connection(self, lane: dict[str, Any]) -> tuple[bool, str]:
        ok, reason = self.is_configured(lane)
        if not ok:
            return False, reason
        fs = _freestyle_bin()
        vm = self.instances(lane)[0]
        p = subprocess.run([fs, "vm", "get", vm], env=self._env(lane), capture_output=True, text=True, timeout=15, check=False)
        if p.returncode == 0:
            return True, f"Freestyle VM `{vm}` reachable"
        return False, (p.stderr or p.stdout or f"exit {p.returncode}").strip()[:200]
