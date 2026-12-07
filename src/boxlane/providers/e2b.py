"""E2B Firecracker micro-VM provider (pause/resume pool, lifetime spend cap, built-in template builder)."""
from __future__ import annotations

import base64
import os
import shlex
import time
from typing import Any

from boxlane import health, ledger, slots, sync
from boxlane.health import EXIT_INFRA_UNAVAILABLE, EXIT_SLOT_BUSY
from boxlane.providers.base import AuthField, ConfigField, ProviderDriver, ProviderMeta, RunRequest, RunResult
from boxlane.security import load_credentials

EST_USD_PER_SEC = (4 * 0.0504 + 8 * 0.0162) / 3600.0


class E2BProvider(ProviderDriver):
    meta = ProviderMeta(
        kind="e2b",
        name="E2B",
        tagline="Persistent pause/resume Firecracker micro-VMs with pre-baked Node/Python/Playwright template",
        category="sandbox",
        specs="4 vCPU / 8 GiB RAM Firecracker micro-VMs",
        pricing="$100 starter credit (~$0.33/hr active, $0 paused)",
        docs_url="https://e2b.dev/docs",
        supports_docker=False,
        supports_browser=True,
        default_max_timeout_sec=1800,
        default_job_slots=2,
        default_browser_slots=1,
        supports_provision=True,
        supports_pause=True,
        supports_prune=True,
        auth_fields=[
            AuthField("api_key", "E2B API Key", "secret", True, "e2b_...", "From e2b.dev dashboard", "E2B_API_KEY"),
        ],
        config_fields=[
            ConfigField("sandboxes", "Sandbox Names (comma-separated)", "list", ["boxlane-e2b-1", "boxlane-e2b-2"]),
            ConfigField("template", "Template Alias", "text", "boxlane-base"),
            ConfigField("local_budget_usd", "Lifetime spend cap (USD)", "number", 85.0),
            ConfigField("max_timeout_sec", "Max timeout (seconds)", "number", 1800),
        ],
        default_lane={
            "id": "e2b",
            "provider": "e2b",
            "label": "E2B Pool",
            "enabled": True,
            "sandboxes": ["boxlane-e2b-1", "boxlane-e2b-2"],
            "template": "boxlane-base",
            "max_timeout_sec": 1800,
            "supports_docker": False,
            "supports_browser": True,
            "browser_slots": 1,
            "job_slots": 2,
            "local_budget_usd": 85.0,
        },
    )

    def _api_key(self, lane: dict[str, Any]) -> str:
        creds = load_credentials(f"e2b-{lane['id']}") or load_credentials("e2b")
        return str(creds.get("api_key") or os.environ.get("E2B_API_KEY") or "").strip()

    def instances(self, lane: dict[str, Any]) -> list[str]:
        sbs = lane.get("sandboxes")
        if isinstance(sbs, list) and sbs:
            return [str(s).strip() for s in sbs if str(s).strip()]
        if isinstance(sbs, str) and sbs.strip():
            return [s.strip() for s in sbs.split(",") if s.strip()]
        return ["boxlane-e2b-1"]

    def is_configured(self, lane: dict[str, Any]) -> tuple[bool, str]:
        if not self._api_key(lane):
            return False, "E2B_API_KEY not configured"
        return True, "configured"

    def budget_status(self, lane: dict[str, Any]) -> dict[str, Any]:
        cap = float(lane.get("local_budget_usd", 85.0))
        used, _ = ledger.sum_usage("e2b", "est_usd", monthly=False)
        ok = used < cap
        return {
            "ok": ok,
            "label": f"${used:.2f} / ${cap:.0f}",
            "used": round(used, 2),
            "cap": cap,
            "unit": "USD",
            "pct": round(100.0 * used / cap, 1) if cap > 0 else None,
            "reason": "" if ok else "E2B local spend cap reached",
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
        bud = self.budget_status(lane)
        if not bud["ok"]:
            return False, bud["reason"], None
        for sb in self.instances(lane):
            h_ok, _ = health.check(f"e2b:{lane['id']}:{sb}")
            if not h_ok:
                continue
            info = slots.inspect_instance_slots(lane["id"], sb, job_slots=int(lane.get("job_slots", 2)), browser_slots=int(lane.get("browser_slots", 1)))
            if is_browser and not info["any_busy"]:
                return True, "ready", sb
            if not is_browser and info["browser_busy"] == 0 and info["job_busy"] < info["job_total"]:
                return True, "ready", sb
        return False, "all E2B sandboxes busy or unhealthy", None

    def run(self, lane: dict[str, Any], req: RunRequest, *, instance: str | None = None) -> RunResult:
        t0 = time.monotonic()
        sb_name = instance or self.instances(lane)[0]
        api_key = self._api_key(lane)
        if not api_key:
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "e2b", sb_name, 0.0, infra_error=True, reason="E2B_API_KEY missing")

        try:
            from e2b import Sandbox  # type: ignore
        except ImportError:
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "e2b", sb_name, 0.0, infra_error=True, reason="e2b SDK not installed (`pip install boxlane[e2b]`)")

        lease = slots.try_acquire_slot(
            lane_id=lane["id"],
            provider="e2b",
            instance=sb_name,
            is_browser=req.is_browser,
            job_slots=int(lane.get("job_slots", 2)),
            browser_slots=int(lane.get("browser_slots", 1)),
            exclusive_browser=True,
            cwd=str(req.workdir),
            cmd=req.cmd,
        )
        if lease is None:
            return RunResult(EXIT_SLOT_BUSY, lane["id"], "e2b", sb_name, round(time.monotonic() - t0, 2), slot_busy=True, reason="sandbox busy")

        tpl = str(lane.get("template") or "boxlane-base")
        slug = sync.slugify_project(req.workdir)
        remote_dir = f"/srv/offload/{slug}"
        timeout = min(int(req.timeout_sec), int(lane.get("max_timeout_sec", 1800)))
        sbx = None
        try:
            with lease:
                sbx = Sandbox.create(template=tpl, api_key=api_key, timeout=timeout + 120, metadata={"boxlane_name": sb_name})
                if not req.no_sync:
                    tar_bytes, _ = sync.build_sync_tar_bytes(req.workdir, extra_includes=req.extra_includes)
                    b64 = base64.b64encode(tar_bytes).decode("ascii")
                    sync_cmd = (
                        f"mkdir -p {shlex.quote(remote_dir)} && _t=$(mktemp -d) && "
                        f"printf '%s' {shlex.quote(b64)} | base64 -d | tar -xzf - -C \"$_t\" && "
                        f"rsync -a --delete --exclude node_modules --exclude .venv \"$_t/\" {shlex.quote(remote_dir + '/')} && rm -rf \"$_t\""
                    )
                    sbx.commands.run(sync_cmd, timeout=120)

                script = sync.build_remote_exec_script(remote_dir, req.cmd, install_mode=req.install_mode, is_browser=req.is_browser, extra_env=req.extra_env)
                res = sbx.commands.run(script, timeout=timeout)
                rc = int(getattr(res, "exit_code", 0))

                specs = sync.parse_pull_specs(req.pull_specs)
                if specs:
                    pack_cmd = sync.build_pull_pack_cmd(remote_dir, specs, base64_output=True)
                    pres = sbx.commands.run(pack_cmd, timeout=120)
                    if int(getattr(pres, "exit_code", 1)) == 0:
                        sync.unpack_pull_base64(str(getattr(pres, "stdout", "") or ""), req.workdir, specs)
                dur = round(time.monotonic() - t0, 2)
                ledger.record_usage("e2b", {"sandbox": sb_name, "duration_sec": dur, "est_usd": round(dur * EST_USD_PER_SEC, 5), "rc": rc})
                health.record(f"e2b:{lane['id']}:{sb_name}", True)
                return RunResult(
                    rc=rc,
                    lane_id=lane["id"],
                    provider="e2b",
                    instance=sb_name,
                    duration_sec=dur,
                    stdout=str(getattr(res, "stdout", "") or "") if req.capture_output else "",
                    stderr=str(getattr(res, "stderr", "") or "") if req.capture_output else "",
                )
        except Exception as exc:
            health.record(f"e2b:{lane['id']}:{sb_name}", False, str(exc))
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "e2b", sb_name, round(time.monotonic() - t0, 2), infra_error=True, stderr=str(exc), reason=str(exc))
        finally:
            if sbx is not None:
                try:
                    sbx.beta_pause()
                except Exception:
                    try:
                        sbx.kill()
                    except Exception:
                        pass

    def provision(self, lane: dict[str, Any]) -> tuple[bool, str]:
        api_key = self._api_key(lane)
        if not api_key:
            return False, "E2B_API_KEY not configured"
        try:
            from e2b import Template  # type: ignore
        except ImportError:
            return False, "e2b SDK not installed (`pip install boxlane[e2b]`)"
        alias = str(lane.get("template") or "boxlane-base")
        try:
            tpl = (
                Template()
                .from_ubuntu_image("24.04")
                .set_user("root")
                .apt_install(["ca-certificates", "curl", "git", "rsync", "build-essential", "python3", "python3-venv", "unzip", "xz-utils"])
                .run_cmd("curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && apt-get install -y nodejs && npm i -g pnpm yarn")
                .run_cmd("curl -fsSL https://bun.sh/install | BUN_INSTALL=/usr/local bash && curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh")
                .run_cmd("mkdir -p /opt/ms-playwright /srv/offload /srv/caches && PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright npx -y playwright install --with-deps chromium && chmod -R 1777 /srv/offload /srv/caches")
                .set_workdir("/srv/offload")
                .set_user("user")
            )
            info = Template.build(tpl, name=alias, cpu_count=4, memory_mb=8192, api_key=api_key)
            return True, f"Built E2B template `{alias}` (id={getattr(info, 'template_id', 'ok')})"
        except Exception as exc:
            return False, f"E2B template build failed: {exc}"

    def pause(self, lane: dict[str, Any], *, instance: str | None = None) -> tuple[bool, str]:
        api_key = self._api_key(lane)
        if not api_key:
            return False, "E2B_API_KEY not configured"
        try:
            from e2b import Sandbox  # type: ignore
        except ImportError:
            return False, "e2b SDK not installed (`pip install boxlane[e2b]`)"
        targets = {instance} if instance else set(self.instances(lane))
        paused: list[str] = []
        try:
            listed = Sandbox.list(api_key=api_key)
            items = listed.next_items() if hasattr(listed, "next_items") else list(listed)
            for item in items:
                meta = getattr(item, "metadata", None) or {}
                bname = meta.get("boxlane_name")
                sid = getattr(item, "sandbox_id", None)
                if not sid:
                    continue
                if targets and bname and bname not in targets:
                    continue
                try:
                    sbx = Sandbox.connect(sid, api_key=api_key)
                    if hasattr(sbx, "beta_pause"):
                        sbx.beta_pause()
                    else:
                        sbx.kill()
                    paused.append(bname or sid)
                except Exception:
                    continue
            if paused:
                return True, f"Paused E2B sandbox(es): {', '.join(paused)}"
            return True, "No running E2B sandboxes needed pausing (already idle)"
        except Exception as exc:
            return False, str(exc)[:200]

    def prune(self, lane: dict[str, Any], *, prune_all: bool = False, instance: str | None = None) -> tuple[bool, str]:
        api_key = self._api_key(lane)
        if not api_key:
            return False, "E2B_API_KEY not configured"
        try:
            from e2b import Sandbox  # type: ignore
        except ImportError:
            return False, "e2b SDK not installed (`pip install boxlane[e2b]`)"
        targets = {instance} if instance else set(self.instances(lane))
        cmd = "rm -rf /srv/offload/* && mkdir -p /srv/offload" if prune_all else "find /srv/offload -mindepth 1 -maxdepth 1 -mtime +2 -exec rm -rf {} +"
        pruned: list[str] = []
        try:
            listed = Sandbox.list(api_key=api_key)
            items = listed.next_items() if hasattr(listed, "next_items") else list(listed)
            for item in items:
                meta = getattr(item, "metadata", None) or {}
                bname = meta.get("boxlane_name")
                sid = getattr(item, "sandbox_id", None)
                if not sid or (targets and bname and bname not in targets):
                    continue
                try:
                    sbx = Sandbox.connect(sid, api_key=api_key)
                    sbx.commands.run(cmd, timeout=60)
                    pruned.append(bname or sid)
                except Exception:
                    continue
            if pruned:
                return True, f"Pruned /srv/offload on E2B sandbox(es): {', '.join(pruned)}"
            return True, "No active E2B sandboxes to prune (ephemeral micro-VMs start clean)"
        except Exception as exc:
            return False, str(exc)[:200]

    def test_connection(self, lane: dict[str, Any]) -> tuple[bool, str]:
        api_key = self._api_key(lane)
        if not api_key:
            return False, "E2B_API_KEY not configured"
        try:
            from e2b import Sandbox  # type: ignore
            Sandbox.list(api_key=api_key)
            return True, "E2B API key verified"
        except ImportError:
            return True, "E2B API key saved (install `pip install boxlane[e2b]` to run)"
        except Exception as exc:
            return False, str(exc)[:200]
