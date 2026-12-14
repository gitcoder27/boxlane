"""GitHub Codespaces provider (4-core/16 GiB RAM, Docker + Playwright, monthly core-hr cap, auto-delete)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from typing import Any

from boxlane import health, ledger, platform as bl_platform, slots, sync
from boxlane.health import EXIT_INFRA_UNAVAILABLE, EXIT_SLOT_BUSY
from boxlane.providers.base import AuthField, ConfigField, ProviderDriver, ProviderMeta, RunRequest, RunResult
from boxlane.security import load_credentials

MACHINE_CORES = {
    "basicLinux32gb": 2,
    "standardLinux32gb": 4,
    "premiumLinux": 8,
    "largePremiumLinux": 16,
}


def _gh_bin() -> str | None:
    return bl_platform.find_executable("gh")


class CodespacesProvider(ProviderDriver):
    meta = ProviderMeta(
        kind="codespaces",
        name="GitHub Codespaces",
        tagline="On-demand 4-core / 16 GiB RAM cloud devboxes with Docker-in-Docker & idle auto-delete",
        category="cloud-vm",
        specs="4 vCPU / 16 GiB RAM / 32 GiB disk (Docker + Playwright)",
        pricing="120 core-hrs/mo & 15 GB-mo free on GitHub Free",
        docs_url="https://docs.github.com/en/codespaces",
        supports_docker=True,
        supports_browser=True,
        default_max_timeout_sec=1800,
        default_job_slots=2,
        default_browser_slots=1,
        supports_provision=False,
        supports_pause=True,
        supports_prune=True,
        auth_fields=[
            AuthField("github_token", "GitHub Token (optional if `gh auth login` set)", "secret", False, "ghp_...", "Needs `codespace` scope; leave blank to use `gh` CLI auth", "GH_TOKEN"),
        ],
        config_fields=[
            ConfigField("repo", "Devcontainer Repo (owner/repo)", "text", "", "Repo containing your Codespaces devcontainer image"),
            ConfigField("machine", "Machine Type", "text", "standardLinux32gb"),
            ConfigField("monthly_core_hrs_cap", "Monthly core-hr cap", "number", 108.0),
            ConfigField("max_timeout_sec", "Max timeout (seconds)", "number", 1800),
        ],
        default_lane={
            "id": "codespaces",
            "provider": "codespaces",
            "label": "GitHub Codespaces",
            "enabled": True,
            "repo": "",
            "machine": "standardLinux32gb",
            "max_timeout_sec": 1800,
            "supports_docker": True,
            "supports_browser": True,
            "browser_slots": 1,
            "job_slots": 2,
            "monthly_core_hrs_cap": 108.0,
        },
    )

    def _env(self, lane: dict[str, Any]) -> dict[str, str]:
        env = os.environ.copy()
        creds = load_credentials(f"codespaces-{lane['id']}") or load_credentials("codespaces")
        tok = str(creds.get("github_token") or "").strip()
        if tok:
            env["GH_TOKEN"] = tok
        return env

    def instances(self, lane: dict[str, Any]) -> list[str]:
        return [str(lane.get("repo") or "codespace")]

    def is_configured(self, lane: dict[str, Any]) -> tuple[bool, str]:
        if not _gh_bin():
            return False, "GitHub CLI `gh` not installed"
        if not str(lane.get("repo") or "").strip():
            return False, "devcontainer repo (`owner/repo`) not configured"
        return True, "configured"

    def budget_status(self, lane: dict[str, Any]) -> dict[str, Any]:
        cap = float(lane.get("monthly_core_hrs_cap", 108.0))
        used, _ = ledger.sum_usage("codespaces", "core_hrs", monthly=True)
        ok = used < cap
        return {
            "ok": ok,
            "label": f"{used:.1f} / {cap:.0f} core-h mo",
            "used": round(used, 2),
            "cap": cap,
            "unit": "core-h",
            "pct": round(100.0 * used / cap, 1) if cap > 0 else None,
            "reason": "" if ok else "GitHub Codespaces monthly core-hr cap reached",
        }

    def _find_or_create(self, lane: dict[str, Any]) -> tuple[str | None, str]:
        gh = _gh_bin()
        if not gh:
            return None, "gh CLI missing"
        repo = str(lane.get("repo") or "").strip()
        machine = str(lane.get("machine") or "standardLinux32gb")
        env = self._env(lane)
        p = subprocess.run([gh, "cs", "list", "--repo", repo, "--json", "name,state"], env=env, capture_output=True, text=True, timeout=20, check=False)
        if p.returncode == 0:
            try:
                items = json.loads(p.stdout or "[]")
                for it in items:
                    if it.get("state") in ("Available", "Starting"):
                        return str(it["name"]), ""
                if items:
                    return str(items[0]["name"]), ""
            except Exception:
                pass
        cp = subprocess.run(
            [gh, "cs", "create", "--repo", repo, "--machine", machine, "--idle-timeout", "8m"],
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if cp.returncode == 0 and cp.stdout.strip():
            return cp.stdout.strip().splitlines()[-1].strip(), ""
        return None, (cp.stderr or cp.stdout or f"exit {cp.returncode}").strip()[:200]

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
        bud = self.budget_status(lane)
        if not bud["ok"]:
            return False, bud["reason"], None
        inst = self.instances(lane)[0]
        h_ok, h_reason = health.check(f"codespaces:{lane['id']}")
        if not h_ok:
            return False, h_reason, None
        info = slots.inspect_instance_slots(lane["id"], inst, job_slots=int(lane.get("job_slots", 2)), browser_slots=int(lane.get("browser_slots", 1)))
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
        gh = _gh_bin()
        inst = instance or self.instances(lane)[0]
        if not gh:
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "codespaces", inst, 0.0, infra_error=True, reason="gh CLI missing")

        lease = slots.try_acquire_slot(
            lane_id=lane["id"],
            provider="codespaces",
            instance=inst,
            is_browser=req.is_browser,
            job_slots=int(lane.get("job_slots", 2)),
            browser_slots=int(lane.get("browser_slots", 1)),
            exclusive_browser=True,
            cwd=str(req.workdir),
            cmd=req.cmd,
        )
        if lease is None:
            return RunResult(EXIT_SLOT_BUSY, lane["id"], "codespaces", inst, round(time.monotonic() - t0, 2), slot_busy=True, reason="codespace busy")

        env = self._env(lane)
        cores = MACHINE_CORES.get(str(lane.get("machine") or "standardLinux32gb"), 4)
        slug = sync.slugify_project(req.workdir)
        remote_dir = f"/srv/offload/{slug}"
        cs_name: str | None = None

        try:
            with lease:
                with slots.lifecycle_lock(f"codespaces-{lane['id']}", timeout=180.0):
                    cs_name, err = self._find_or_create(lane)
                if not cs_name:
                    health.record(f"codespaces:{lane['id']}", False, err)
                    return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "codespaces", inst, round(time.monotonic() - t0, 2), infra_error=True, reason=err)

                if not req.no_sync:
                    tar_bytes, _ = sync.build_sync_tar_bytes(req.workdir, extra_includes=req.extra_includes)
                    sync_cmd = sync.build_sync_extract_cmd(remote_dir)
                    sp = subprocess.run([gh, "cs", "ssh", "-c", cs_name, "--", "bash", "-c", sync_cmd], input=tar_bytes, env=env, capture_output=True, timeout=140, check=False)
                    if sp.returncode != 0:
                        msg = (sp.stderr or sp.stdout or b"").decode("utf-8", errors="replace").strip()[:200]
                        health.record(f"codespaces:{lane['id']}", False, msg)
                        return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "codespaces", cs_name, round(time.monotonic() - t0, 2), infra_error=True, reason=msg)

                script = sync.build_remote_exec_script(remote_dir, req.cmd, install_mode=req.install_mode, is_browser=req.is_browser, extra_env=req.extra_env)
                try:
                    ep = subprocess.run(
                        [gh, "cs", "ssh", "-c", cs_name, "--", "bash", "-s"],
                        input=script.encode("utf-8"),
                        env=env,
                        stdout=subprocess.PIPE if req.capture_output else None,
                        stderr=subprocess.PIPE if req.capture_output else None,
                        timeout=min(int(req.timeout_sec), int(lane.get("max_timeout_sec", 1800))) + 45,
                        check=False,
                    )
                except subprocess.TimeoutExpired as to_exc:
                    dur = round(time.monotonic() - t0, 2)
                    ledger.record_usage(
                        "codespaces",
                        {
                            "codespace": cs_name,
                            "duration_sec": dur,
                            "core_hrs": round((dur / 3600.0) * cores, 5),
                            "rc": 124,
                        },
                    )
                    out_raw = to_exc.stdout if req.capture_output else b""
                    err_raw = to_exc.stderr if req.capture_output else b""
                    out_str = out_raw.decode("utf-8", errors="replace") if isinstance(out_raw, (bytes, bytearray)) else (out_raw or "")
                    err_str = err_raw.decode("utf-8", errors="replace") if isinstance(err_raw, (bytes, bytearray)) else (err_raw or "")
                    return RunResult(
                        rc=124,
                        lane_id=lane["id"],
                        provider="codespaces",
                        instance=cs_name,
                        duration_sec=dur,
                        stdout=out_str,
                        stderr=err_str,
                        reason="command timed out",
                    )

                pull_warn = ""
                specs = sync.parse_pull_specs(req.pull_specs)
                if specs:
                    pack_cmd = sync.build_pull_pack_cmd(remote_dir, specs, base64_output=False)
                    try:
                        pp = subprocess.run(
                            [gh, "cs", "ssh", "-c", cs_name, "--", "bash", "-c", pack_cmd],
                            env=env,
                            capture_output=True,
                            timeout=140,
                            check=False,
                        )
                        if pp.returncode == 0 and pp.stdout:
                            sync.unpack_pull_tar(pp.stdout, req.workdir, specs)
                    except Exception as pull_exc:
                        pull_warn = f"boxlane: artifact pull failed: {pull_exc}"
                        if not req.capture_output:
                            sys.stderr.write(pull_warn + "\n")
                            sys.stderr.flush()
                dur = round(time.monotonic() - t0, 2)
                ledger.record_usage("codespaces", {"codespace": cs_name, "duration_sec": dur, "core_hrs": round((dur / 3600.0) * cores, 5), "rc": ep.returncode})
                health.record(f"codespaces:{lane['id']}", True)
                stderr_out = (ep.stderr or b"").decode("utf-8", errors="replace") if req.capture_output else ""
                if pull_warn and req.capture_output:
                    stderr_out = f"{stderr_out}\n{pull_warn}" if stderr_out else pull_warn
                return RunResult(
                    rc=int(ep.returncode),
                    lane_id=lane["id"],
                    provider="codespaces",
                    instance=cs_name,
                    duration_sec=dur,
                    stdout=(ep.stdout or b"").decode("utf-8", errors="replace") if req.capture_output else "",
                    stderr=stderr_out,
                    reason=pull_warn,
                )
        except Exception as exc:
            health.record(f"codespaces:{lane['id']}", False, str(exc))
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "codespaces", cs_name or inst, round(time.monotonic() - t0, 2), infra_error=True, stderr=str(exc), reason=str(exc))

    def pause(self, lane: dict[str, Any], *, instance: str | None = None, only_idle: bool = False) -> tuple[bool, str]:
        gh = _gh_bin()
        if not gh:
            return False, "gh CLI missing"
        repo = str(lane.get("repo") or "").strip()
        if only_idle:
            with slots.lifecycle_lock(f"codespaces-{lane['id']}", timeout=10.0) as locked:
                if not locked:
                    return False, f"Skipped busy Codespace `{repo or lane['id']}` (lifecycle lock held)"
                targets = list(dict.fromkeys(([instance] if instance else []) + self.instances(lane)))
                busy_insts: list[str] = []
                for inst in targets:
                    info = slots.inspect_instance_slots(
                        lane["id"],
                        inst,
                        job_slots=int(lane.get("job_slots", 2)),
                        browser_slots=int(lane.get("browser_slots", 1)),
                    )
                    if info["any_busy"]:
                        busy_insts.append(inst)
                if busy_insts:
                    return False, f"Skipped busy Codespace(s): {', '.join(busy_insts)}"
                p = subprocess.run([gh, "cs", "delete", "--repo", repo, "--force"], env=self._env(lane), capture_output=True, text=True, timeout=60, check=False)
                if p.returncode == 0:
                    return True, f"Deleted idle Codespace(s) for {repo} ($0 compute & $0 storage)"
                return False, (p.stderr or f"exit {p.returncode}").strip()[:200]
        p = subprocess.run([gh, "cs", "delete", "--repo", repo, "--force"], env=self._env(lane), capture_output=True, text=True, timeout=60, check=False)
        if p.returncode == 0:
            return True, f"Deleted idle Codespace(s) for {repo} ($0 compute & $0 storage)"
        return False, (p.stderr or f"exit {p.returncode}").strip()[:200]

    def prune(self, lane: dict[str, Any], *, prune_all: bool = False, instance: str | None = None) -> tuple[bool, str]:
        gh = _gh_bin()
        if not gh:
            return False, "gh CLI missing"
        repo = str(lane.get("repo") or "").strip()
        if not repo:
            return False, "devcontainer repo not configured"
        env = self._env(lane)
        p = subprocess.run([gh, "cs", "list", "--repo", repo, "--json", "name,state"], env=env, capture_output=True, text=True, timeout=20, check=False)
        if p.returncode != 0:
            return False, (p.stderr or f"exit {p.returncode}").strip()[:200]
        try:
            items = json.loads(p.stdout or "[]")
        except Exception:
            items = []
        avail = next((it["name"] for it in items if it.get("state") == "Available"), None)
        if not avail:
            return True, f"No running Codespace for {repo} to prune (already idle)"
        cmd = "rm -rf /srv/offload/* && mkdir -p /srv/offload" if prune_all else "find /srv/offload -mindepth 1 -maxdepth 1 -mtime +2 -exec rm -rf {} +"
        ep = subprocess.run([gh, "cs", "ssh", "-c", avail, "--", "bash", "-c", cmd], env=env, capture_output=True, text=True, timeout=60, check=False)
        if ep.returncode == 0:
            return True, f"Pruned /srv/offload on Codespace `{avail}`"
        return False, (ep.stderr or f"exit {ep.returncode}").strip()[:200]

    def test_connection(self, lane: dict[str, Any]) -> tuple[bool, str]:
        ok, reason = self.is_configured(lane)
        if not ok:
            return False, reason
        gh = _gh_bin()
        p = subprocess.run([gh, "auth", "status"], env=self._env(lane), capture_output=True, text=True, timeout=15, check=False)
        if p.returncode == 0:
            return True, f"GitHub CLI authenticated for `{lane.get('repo')}`"
        return False, (p.stderr or p.stdout or "not logged in").strip()[:200]
