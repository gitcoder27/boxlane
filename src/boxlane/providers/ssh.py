"""Generic SSH / Docker Server provider — plug in ANY Linux VPS, Hetzner box, or home server."""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
from typing import Any

from boxlane import health, slots, sync
from boxlane.health import EXIT_INFRA_UNAVAILABLE, EXIT_SLOT_BUSY
from boxlane.providers.base import AuthField, ConfigField, ProviderDriver, ProviderMeta, RunRequest, RunResult
from boxlane.security import load_credentials


def _ssh_base_args(lane: dict[str, Any], creds: dict[str, Any]) -> tuple[list[str], str]:
    host = str(lane.get("host") or creds.get("host") or "").strip()
    user = str(lane.get("user") or creds.get("user") or "root").strip()
    port = int(lane.get("port") or creds.get("port") or 22)
    key_path = str(lane.get("identity_file") or creds.get("identity_file") or "").strip()

    args = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=30",
        "-p", str(port),
    ]
    if key_path:
        args.extend(["-i", os.path.expanduser(key_path)])
    target = f"{user}@{host}" if user and "@" not in host else host
    return args, target


class SSHProvider(ProviderDriver):
    meta = ProviderMeta(
        kind="ssh",
        name="SSH Server (BYO Host)",
        tagline="Connect any Linux VPS, Hetzner bare-metal box, or homelab server over SSH",
        category="ssh",
        specs="Any x86_64/ARM Linux host",
        pricing="Your own server (e.g. $5/mo VPS or Hetzner)",
        docs_url="",
        supports_docker=True,
        supports_browser=True,
        default_max_timeout_sec=1800,
        default_job_slots=2,
        default_browser_slots=1,
        supports_provision=True,
        supports_pause=False,
        supports_prune=True,
        auth_fields=[
            AuthField("host", "Host / IP", "text", True, "build.example.com", "Hostname or IP address"),
            AuthField("user", "SSH User", "text", True, "ubuntu", "SSH username (e.g. ubuntu, root)"),
            AuthField("port", "SSH Port", "text", False, "22", "Default 22"),
            AuthField("identity_file", "Private Key Path", "path", False, "~/.ssh/id_ed25519", "Optional path to SSH private key"),
        ],
        config_fields=[
            ConfigField("remote_root", "Remote workspace root", "text", "/tmp/boxlane-offload"),
            ConfigField("supports_docker", "Supports Docker", "boolean", True),
            ConfigField("supports_browser", "Supports Playwright / Chromium", "boolean", True),
            ConfigField("job_slots", "Concurrent job slots", "number", 2),
            ConfigField("max_timeout_sec", "Max timeout (seconds)", "number", 1800),
        ],
        default_lane={
            "id": "ssh-box",
            "provider": "ssh",
            "label": "SSH Worker",
            "enabled": True,
            "host": "",
            "user": "ubuntu",
            "port": 22,
            "remote_root": "/tmp/boxlane-offload",
            "max_timeout_sec": 1800,
            "supports_docker": True,
            "supports_browser": True,
            "browser_slots": 1,
            "job_slots": 2,
        },
    )

    def _creds(self, lane: dict[str, Any]) -> dict[str, Any]:
        return load_credentials(f"ssh-{lane['id']}") or load_credentials("ssh")

    def instances(self, lane: dict[str, Any]) -> list[str]:
        creds = self._creds(lane)
        host = str(lane.get("host") or creds.get("host") or lane["id"])
        return [host]

    def is_configured(self, lane: dict[str, Any]) -> tuple[bool, str]:
        if not shutil.which("ssh"):
            return False, "ssh binary not found in PATH"
        creds = self._creds(lane)
        host = str(lane.get("host") or creds.get("host") or "").strip()
        if not host:
            return False, "SSH host not configured"
        return True, "configured"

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
        inst = self.instances(lane)[0]
        kind = self.meta.kind
        h_ok, h_reason = health.check(f"{kind}:{lane['id']}")
        if not h_ok:
            return False, h_reason, None
        info = slots.inspect_instance_slots(
            lane["id"],
            inst,
            job_slots=int(lane.get("job_slots", 2)),
            browser_slots=int(lane.get("browser_slots", 1)),
        )
        if is_browser:
            if info["any_busy"]:
                return False, "busy", None
        else:
            if info["browser_busy"] > 0 or info["job_busy"] >= info["job_total"]:
                return False, "busy", None
            jpaths = [slots.slot_lock_path(lane["id"], inst, "job", i) for i in range(1, info["job_total"] + 1)]
            if cwd and slots.instance_has_active_cwd(jpaths, cwd):
                return False, "same-repo busy", None
        return True, "ready", inst

    def run(self, lane: dict[str, Any], req: RunRequest, *, instance: str | None = None) -> RunResult:
        t0 = time.monotonic()
        kind = self.meta.kind
        creds = self._creds(lane)
        inst = instance or self.instances(lane)[0]
        lease = slots.try_acquire_slot(
            lane_id=lane["id"],
            provider=kind,
            instance=inst,
            is_browser=req.is_browser,
            job_slots=int(lane.get("job_slots", 2)),
            browser_slots=int(lane.get("browser_slots", 1)),
            exclusive_browser=True,
            cwd=str(req.workdir),
            cmd=req.cmd,
        )
        if lease is None:
            return RunResult(
                rc=EXIT_SLOT_BUSY,
                lane_id=lane["id"],
                provider=kind,
                instance=inst,
                duration_sec=round(time.monotonic() - t0, 2),
                slot_busy=True,
                reason="slot busy",
            )

        ssh_args, target = _ssh_base_args(lane, creds)
        remote_root = str(lane.get("remote_root") or "/tmp/boxlane-offload").rstrip("/")
        slug = sync.slugify_project(req.workdir)
        remote_dir = f"{remote_root}/{slug}"

        try:
            with lease:
                # 1. Sync workspace tarball over SSH stdin
                if not req.no_sync:
                    tar_bytes, _count = sync.build_sync_tar_bytes(req.workdir, extra_includes=req.extra_includes)
                    sync_cmd = sync.build_sync_extract_cmd(remote_dir)
                    sp = subprocess.run(
                        ssh_args + [target, sync_cmd],
                        input=tar_bytes,
                        capture_output=True,
                        timeout=120,
                        check=False,
                    )
                    if sp.returncode != 0:
                        msg = (sp.stderr or sp.stdout or b"").decode("utf-8", errors="replace").strip()[:200]
                        health.record(f"{kind}:{lane['id']}", False, f"sync failed: {msg}")
                        return RunResult(
                            rc=EXIT_INFRA_UNAVAILABLE,
                            lane_id=lane["id"],
                            provider=kind,
                            instance=inst,
                            duration_sec=round(time.monotonic() - t0, 2),
                            infra_error=True,
                            stderr=msg,
                            reason=f"SSH sync failed: {msg}",
                        )

                # 2. Execute remote script
                script = sync.build_remote_exec_script(
                    remote_dir,
                    req.cmd,
                    install_mode=req.install_mode,
                    is_browser=req.is_browser,
                    extra_env=req.extra_env,
                    cache_root=f"{remote_root}/_caches",
                )
                try:
                    ep = subprocess.run(
                        ssh_args + [target, "bash", "-s"],
                        input=script.encode("utf-8"),
                        stdout=subprocess.PIPE if req.capture_output else None,
                        stderr=subprocess.PIPE if req.capture_output else None,
                        timeout=max(10, int(req.timeout_sec) + 30),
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
                        provider=kind,
                        instance=inst,
                        duration_sec=round(time.monotonic() - t0, 2),
                        stdout=out_str,
                        stderr=err_str,
                        reason="command timed out",
                    )

                if ep.returncode == 255:
                    health.record(f"{kind}:{lane['id']}", False, "SSH transport error (exit 255)")
                    return RunResult(
                        rc=EXIT_INFRA_UNAVAILABLE,
                        lane_id=lane["id"],
                        provider=kind,
                        instance=inst,
                        duration_sec=round(time.monotonic() - t0, 2),
                        infra_error=True,
                        reason="SSH transport error",
                    )

                # 3. Pull requested artifacts even on non-zero exit
                pull_warn = ""
                specs = sync.parse_pull_specs(req.pull_specs)
                if specs:
                    pack_cmd = sync.build_pull_pack_cmd(remote_dir, specs, base64_output=False)
                    try:
                        pp = subprocess.run(
                            ssh_args + [target, pack_cmd],
                            capture_output=True,
                            timeout=120,
                            check=False,
                        )
                        if pp.returncode == 0 and pp.stdout:
                            sync.unpack_pull_tar(pp.stdout, req.workdir, specs)
                    except Exception as pull_exc:
                        pull_warn = f"boxlane: artifact pull failed: {pull_exc}"
                        if not req.capture_output:
                            sys.stderr.write(pull_warn + "\n")
                            sys.stderr.flush()

                health.record(f"{kind}:{lane['id']}", True)
                stderr_out = (ep.stderr or b"").decode("utf-8", errors="replace") if req.capture_output else ""
                if pull_warn and req.capture_output:
                    stderr_out = f"{stderr_out}\n{pull_warn}" if stderr_out else pull_warn
                return RunResult(
                    rc=int(ep.returncode),
                    lane_id=lane["id"],
                    provider=kind,
                    instance=inst,
                    duration_sec=round(time.monotonic() - t0, 2),
                    stdout=(ep.stdout or b"").decode("utf-8", errors="replace") if req.capture_output else "",
                    stderr=stderr_out,
                    reason=pull_warn,
                )
        except Exception as exc:
            health.record(f"{kind}:{lane['id']}", False, str(exc))
            return RunResult(
                rc=EXIT_INFRA_UNAVAILABLE,
                lane_id=lane["id"],
                provider=kind,
                instance=inst,
                duration_sec=round(time.monotonic() - t0, 2),
                infra_error=True,
                stderr=str(exc),
                reason=str(exc),
            )

    def test_connection(self, lane: dict[str, Any]) -> tuple[bool, str]:
        ok, reason = self.is_configured(lane)
        if not ok:
            return False, reason
        kind = self.meta.kind
        ssh_args, target = _ssh_base_args(lane, self._creds(lane))
        try:
            p = subprocess.run(
                ssh_args + [target, "echo ok $(uname -m) $(nproc)c $(command -v docker >/dev/null && echo docker || echo nodocker)"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if p.returncode == 0 and p.stdout.strip().startswith("ok"):
                health.record(f"{kind}:{lane['id']}", True)
                return True, f"Connected: {p.stdout.strip()}"
            return False, (p.stderr or p.stdout or f"exit {p.returncode}").strip()[:200]
        except Exception as exc:
            return False, str(exc)

    def prune(self, lane: dict[str, Any], *, prune_all: bool = False, instance: str | None = None) -> tuple[bool, str]:
        ok, reason = self.is_configured(lane)
        if not ok:
            return False, reason
        ssh_args, target = _ssh_base_args(lane, self._creds(lane))
        root = str(lane.get("remote_root") or "/tmp/boxlane-offload").rstrip("/")
        cmd = (
            f"rm -rf {shlex.quote(root)}/* && mkdir -p {shlex.quote(root)}"
            if prune_all
            else f"find {shlex.quote(root)} -mindepth 1 -maxdepth 1 -not -name '_caches' -mtime +3 -exec rm -rf {{}} +"
        )
        try:
            p = subprocess.run(ssh_args + [target, cmd], capture_output=True, text=True, timeout=60, check=False)
            if p.returncode == 0:
                return True, f"Pruned {root} on {target}"
            return False, (p.stderr or f"exit {p.returncode}").strip()[:200]
        except Exception as exc:
            return False, str(exc)

    def provision(self, lane: dict[str, Any]) -> tuple[bool, str]:
        ok, reason = self.is_configured(lane)
        if not ok:
            return False, reason
        ssh_args, target = _ssh_base_args(lane, self._creds(lane))
        root = str(lane.get("remote_root") or "/tmp/boxlane-offload").rstrip("/")
        cmd = f"mkdir -p {shlex.quote(root)} {shlex.quote(root + '/_caches')}/{{pnpm,npm,uv,bun}} && echo provisioned"
        try:
            p = subprocess.run(ssh_args + [target, cmd], capture_output=True, text=True, timeout=30, check=False)
            if p.returncode == 0:
                return True, f"Prepared workspace & cache dirs under {root} on {target}"
            return False, (p.stderr or f"exit {p.returncode}").strip()[:200]
        except Exception as exc:
            return False, str(exc)
