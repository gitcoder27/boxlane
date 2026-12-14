"""Daytona persistent warm sandbox provider (fast start/stop, $85 cap, built-in snapshot builder)."""
from __future__ import annotations

import os
import sys
import time
import uuid
from typing import Any

from boxlane import health, ledger, slots, sync
from boxlane.health import EXIT_INFRA_UNAVAILABLE, EXIT_SLOT_BUSY
from boxlane.providers.base import AuthField, ConfigField, ProviderDriver, ProviderMeta, RunRequest, RunResult
from boxlane.security import load_credentials

EST_USD_PER_SEC = (4 * 0.0504 + 8 * 0.0162) / 3600.0


def _state_name(sb: Any) -> str:
    st = getattr(sb, "state", "")
    val = getattr(st, "value", st)
    return str(val or "").strip().lower()


def _is_daytona_timeout_exc(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    for mod_name in ("daytona", "daytona.common.errors", "daytona_sdk"):
        try:
            mod = __import__(mod_name, fromlist=["DaytonaTimeoutError"])
            cls = getattr(mod, "DaytonaTimeoutError", None)
            if isinstance(cls, type) and isinstance(exc, cls):
                return True
        except Exception:
            pass
    return "timeout" in type(exc).__name__.lower()


class DaytonaProvider(ProviderDriver):
    meta = ProviderMeta(
        kind="daytona",
        name="Daytona",
        tagline="Persistent warm sandboxes (~1.1s start, warm caches, instant stop to $0 compute)",
        category="sandbox",
        specs="4 vCPU / 8 GiB RAM / 10–15 GiB disk",
        pricing="$100–$200 starter credit (~$0.33/hr active, $0 stopped)",
        docs_url="https://www.daytona.io/docs",
        supports_docker=False,
        supports_browser=True,
        default_max_timeout_sec=1200,
        default_job_slots=2,
        default_browser_slots=1,
        supports_provision=True,
        supports_pause=True,
        supports_prune=True,
        auth_fields=[
            AuthField("api_key", "Daytona API Key", "secret", True, "dtn_...", "From app.daytona.io", "DAYTONA_API_KEY"),
        ],
        config_fields=[
            ConfigField("sandbox", "Sandbox Name", "text", "boxlane-dt-1"),
            ConfigField("snapshot", "Snapshot Name", "text", "boxlane-base"),
            ConfigField("local_budget_usd", "Lifetime spend cap (USD)", "number", 85.0),
            ConfigField("max_timeout_sec", "Max timeout (seconds)", "number", 1200),
        ],
        default_lane={
            "id": "daytona",
            "provider": "daytona",
            "label": "Daytona",
            "enabled": True,
            "sandbox": "boxlane-dt-1",
            "snapshot": "boxlane-base",
            "max_timeout_sec": 1200,
            "supports_docker": False,
            "supports_browser": True,
            "browser_slots": 1,
            "job_slots": 2,
            "local_budget_usd": 85.0,
        },
    )

    def _api_key(self, lane: dict[str, Any]) -> str:
        creds = load_credentials(f"daytona-{lane['id']}") or load_credentials("daytona")
        return str(creds.get("api_key") or os.environ.get("DAYTONA_API_KEY") or "").strip()

    def instances(self, lane: dict[str, Any]) -> list[str]:
        return [str(lane.get("sandbox") or "boxlane-dt-1")]

    def is_configured(self, lane: dict[str, Any]) -> tuple[bool, str]:
        if not self._api_key(lane):
            return False, "DAYTONA_API_KEY not configured"
        return True, "configured"

    def budget_status(self, lane: dict[str, Any]) -> dict[str, Any]:
        cap = float(lane.get("local_budget_usd", 85.0))
        used, _ = ledger.sum_usage("daytona", "est_usd", monthly=False)
        ok = used < cap
        return {
            "ok": ok,
            "label": f"${used:.2f} / ${cap:.0f}",
            "used": round(used, 2),
            "cap": cap,
            "unit": "USD",
            "pct": round(100.0 * used / cap, 1) if cap > 0 else None,
            "reason": "" if ok else "Daytona local spend cap reached",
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
        sb = self.instances(lane)[0]
        h_ok, h_reason = health.check(f"daytona:{lane['id']}:{sb}")
        if not h_ok:
            return False, h_reason, None
        info = slots.inspect_instance_slots(lane["id"], sb, job_slots=int(lane.get("job_slots", 2)), browser_slots=int(lane.get("browser_slots", 1)))
        if is_browser:
            if info["any_busy"]:
                return False, "busy", None
        else:
            if info["browser_busy"] > 0 or info["job_busy"] >= info["job_total"]:
                return False, "busy", None
            jpaths = [slots.slot_lock_path(lane["id"], sb, "job", i) for i in range(1, info["job_total"] + 1)]
            if cwd and slots.instance_has_active_cwd(jpaths, cwd):
                return False, "same-repo busy", None
        return True, "ready", sb

    def run(self, lane: dict[str, Any], req: RunRequest, *, instance: str | None = None) -> RunResult:
        t0 = time.monotonic()
        sb_name = instance or self.instances(lane)[0]
        api_key = self._api_key(lane)
        if not api_key:
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "daytona", sb_name, 0.0, infra_error=True, reason="DAYTONA_API_KEY missing")

        try:
            from daytona import Daytona, DaytonaConfig  # type: ignore
        except ImportError:
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "daytona", sb_name, 0.0, infra_error=True, reason="daytona SDK not installed (`pip install boxlane[daytona]`)")

        lease = slots.try_acquire_slot(
            lane_id=lane["id"],
            provider="daytona",
            instance=sb_name,
            is_browser=req.is_browser,
            job_slots=int(lane.get("job_slots", 2)),
            browser_slots=int(lane.get("browser_slots", 1)),
            exclusive_browser=True,
            cwd=str(req.workdir),
            cmd=req.cmd,
        )
        if lease is None:
            return RunResult(EXIT_SLOT_BUSY, lane["id"], "daytona", sb_name, round(time.monotonic() - t0, 2), slot_busy=True, reason="sandbox busy")

        slug = sync.slugify_project(req.workdir)
        remote_dir = f"/srv/offload/{slug}"
        api = None
        sb = None
        try:
            with lease:
                client = Daytona(DaytonaConfig(api_key=api_key))
                api = getattr(client, "v0", client)
                with slots.lifecycle_lock(f"daytona-{lane['id']}-{sb_name}", timeout=90.0):
                    sbs = list(api.list())
                    sb = next((s for s in sbs if getattr(s, "name", None) == sb_name), None)
                    if sb is None:
                        raise RuntimeError(f"Daytona sandbox `{sb_name}` not found — run `boxlane provider provision {lane['id']}` first")
                    if _state_name(sb) != "started":
                        api.start(sb, timeout=60)

                if not req.no_sync:
                    tar_bytes, _ = sync.build_sync_tar_bytes(req.workdir, extra_includes=req.extra_includes)
                    remote_tar = f"/tmp/boxlane-sync-{os.getpid()}-{uuid.uuid4().hex[:8]}.tar.gz"
                    sb.fs.upload_file(tar_bytes, remote_tar)
                    sync_cmd = sync.build_sync_extract_cmd(remote_dir, tar_path=remote_tar)
                    sres = sb.process.exec(sync_cmd, timeout=120)
                    sync_rc = int(getattr(sres, "exit_code", 0))
                    if sync_rc != 0:
                        msg = str(getattr(sres, "result", "") or f"sync exit {sync_rc}").strip()[:200]
                        health.record(f"daytona:{lane['id']}:{sb_name}", False, msg)
                        return RunResult(
                            EXIT_INFRA_UNAVAILABLE,
                            lane["id"],
                            "daytona",
                            sb_name,
                            round(time.monotonic() - t0, 2),
                            infra_error=True,
                            stderr=msg,
                            reason=msg,
                        )

                script = sync.build_remote_exec_script(remote_dir, req.cmd, install_mode=req.install_mode, is_browser=req.is_browser, extra_env=req.extra_env)
                eof_tok = f"__BOXLANE_SCRIPT_{uuid.uuid4().hex[:12]}__"
                while eof_tok in script:
                    eof_tok = f"__BOXLANE_SCRIPT_{uuid.uuid4().hex[:12]}__"
                wrapped_script = (
                    f"bash -s <<'{eof_tok}'\n"
                    f"{script.rstrip(chr(10))}\n"
                    f"{eof_tok}\n"
                )
                exec_timeout = min(int(req.timeout_sec), int(lane.get("max_timeout_sec", 1200)))
                try:
                    res = sb.process.exec(wrapped_script, timeout=exec_timeout)
                except Exception as cmd_exc:
                    if _is_daytona_timeout_exc(cmd_exc):
                        partial_out = str(getattr(cmd_exc, "result", "") or getattr(cmd_exc, "stdout", "") or "")
                        if not req.capture_output and partial_out:
                            sys.stdout.write(partial_out)
                            sys.stdout.flush()
                        dur = round(time.monotonic() - t0, 2)
                        ledger.record_usage("daytona", {"sandbox": sb_name, "duration_sec": dur, "est_usd": round(dur * EST_USD_PER_SEC, 5), "rc": 124})
                        return RunResult(
                            rc=124,
                            lane_id=lane["id"],
                            provider="daytona",
                            instance=sb_name,
                            duration_sec=dur,
                            stdout=partial_out if req.capture_output else "",
                            reason="command timed out",
                        )
                    raise
                rc = int(getattr(res, "exit_code", 0))
                out_text = str(getattr(res, "result", "") or "")
                if not req.capture_output and out_text:
                    sys.stdout.write(out_text)
                    sys.stdout.flush()

                specs = sync.parse_pull_specs(req.pull_specs)
                if specs:
                    pack_cmd = sync.build_pull_pack_cmd(remote_dir, specs, base64_output=True)
                    try:
                        pres = sb.process.exec(pack_cmd, timeout=120)
                        if int(getattr(pres, "exit_code", 1)) == 0:
                            sync.unpack_pull_base64(str(getattr(pres, "result", "") or ""), req.workdir, specs)
                    except Exception:
                        pass
                dur = round(time.monotonic() - t0, 2)
                ledger.record_usage("daytona", {"sandbox": sb_name, "duration_sec": dur, "est_usd": round(dur * EST_USD_PER_SEC, 5), "rc": rc})
                health.record(f"daytona:{lane['id']}:{sb_name}", True)
                return RunResult(
                    rc=rc,
                    lane_id=lane["id"],
                    provider="daytona",
                    instance=sb_name,
                    duration_sec=dur,
                    stdout=out_text if req.capture_output else "",
                )
        except Exception as exc:
            health.record(f"daytona:{lane['id']}:{sb_name}", False, str(exc))
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "daytona", sb_name, round(time.monotonic() - t0, 2), infra_error=True, stderr=str(exc), reason=str(exc))
        finally:
            lease.release()
            if api is not None and sb is not None:
                with slots.lifecycle_lock(f"daytona-{lane['id']}-{sb_name}", timeout=30.0) as locked:
                    if locked:
                        info = slots.inspect_instance_slots(lane["id"], sb_name, job_slots=int(lane.get("job_slots", 2)), browser_slots=int(lane.get("browser_slots", 1)))
                        if not info["any_busy"]:
                            try:
                                api.stop(sb, timeout=45)
                            except Exception:
                                pass

    def _stop_sandbox(self, api_key: str, sb_name: str) -> tuple[bool, str]:
        try:
            from daytona import Daytona, DaytonaConfig  # type: ignore
            client = Daytona(DaytonaConfig(api_key=api_key))
            api = getattr(client, "v0", client)
            sb = next((s for s in api.list() if getattr(s, "name", None) == sb_name), None)
            if sb is None:
                return False, f"Sandbox `{sb_name}` not found"
            api.stop(sb, timeout=60)
            return True, f"Stopped Daytona sandbox `{sb_name}`"
        except Exception as exc:
            return False, str(exc)[:200]

    def pause(self, lane: dict[str, Any], *, instance: str | None = None, only_idle: bool = False) -> tuple[bool, str]:
        api_key = self._api_key(lane)
        if not api_key:
            return False, "DAYTONA_API_KEY missing"
        sb_name = instance or self.instances(lane)[0]
        if only_idle:
            with slots.lifecycle_lock(f"daytona-{lane['id']}-{sb_name}", timeout=10.0) as locked:
                if not locked:
                    return False, f"Skipped busy Daytona sandbox `{sb_name}` (lifecycle lock held)"
                info = slots.inspect_instance_slots(
                    lane["id"],
                    sb_name,
                    job_slots=int(lane.get("job_slots", 2)),
                    browser_slots=int(lane.get("browser_slots", 1)),
                )
                if info["any_busy"]:
                    return False, f"Skipped busy Daytona sandbox `{sb_name}`"
                return self._stop_sandbox(api_key, sb_name)
        return self._stop_sandbox(api_key, sb_name)

    def provision(self, lane: dict[str, Any]) -> tuple[bool, str]:
        api_key = self._api_key(lane)
        if not api_key:
            return False, "DAYTONA_API_KEY not configured"
        try:
            from daytona import Daytona, DaytonaConfig  # type: ignore
            import daytona.v0 as dv0  # type: ignore
        except ImportError:
            return False, "daytona SDK not installed (`pip install boxlane[daytona]`)"

        snap_name = str(lane.get("snapshot") or "boxlane-base")
        sb_name = self.instances(lane)[0]
        try:
            v0 = Daytona(DaytonaConfig(api_key=api_key)).v0
            existing = {s.name: s for s in v0.snapshot.list().items}
            if snap_name not in existing:
                image = (
                    dv0.Image.debian_slim("3.12")
                    .run_commands("apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y git curl ca-certificates unzip rsync build-essential xz-utils && rm -rf /var/lib/apt/lists/*")
                    .pip_install("uv")
                    .run_commands(
                        "curl -fsSL https://nodejs.org/dist/v22.14.0/node-v22.14.0-linux-x64.tar.xz -o /tmp/node.tar.xz && tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1 && rm -f /tmp/node.tar.xz && npm i -g pnpm yarn",
                        "mkdir -p /opt/ms-playwright /srv/offload /srv/caches && PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright npx -y playwright install --with-deps chromium",
                    )
                )
                v0.snapshot.create(dv0.CreateSnapshotParams(name=snap_name, image=image, resources=dv0.Resources(cpu=4, memory=8, disk=10)), timeout=900)
            sbs = list(v0.list())
            if not any(getattr(s, "name", None) == sb_name for s in sbs):
                sb = v0.create(dv0.CreateSandboxFromSnapshotParams(name=sb_name, snapshot=snap_name, auto_stop_interval=3), timeout=120)
                v0.stop(sb, timeout=60)
            return True, f"Provisioned Daytona snapshot `{snap_name}` & persistent sandbox `{sb_name}`"
        except Exception as exc:
            return False, f"Daytona provisioning failed: {exc}"

    def prune(self, lane: dict[str, Any], *, prune_all: bool = False, instance: str | None = None) -> tuple[bool, str]:
        api_key = self._api_key(lane)
        if not api_key:
            return False, "DAYTONA_API_KEY missing"
        try:
            from daytona import Daytona, DaytonaConfig  # type: ignore
        except ImportError:
            return False, "daytona SDK not installed (`pip install boxlane[daytona]`)"
        try:
            client = Daytona(DaytonaConfig(api_key=api_key))
            api = getattr(client, "v0", client)
            sb_name = instance or self.instances(lane)[0]
            sb = next((s for s in api.list() if getattr(s, "name", None) == sb_name), None)
            if sb is None:
                return False, f"Sandbox `{sb_name}` not found"
            was_stopped = _state_name(sb) != "started"
            if was_stopped:
                with slots.lifecycle_lock(f"daytona-{lane['id']}-{sb_name}", timeout=30.0):
                    api.start(sb, timeout=60)
            try:
                cmd = "rm -rf /srv/offload/* && mkdir -p /srv/offload" if prune_all else "find /srv/offload -mindepth 1 -maxdepth 1 -mtime +2 -exec rm -rf {} +"
                res = sb.process.exec(cmd, timeout=60)
            finally:
                if was_stopped:
                    with slots.lifecycle_lock(f"daytona-{lane['id']}-{sb_name}", timeout=30.0) as locked:
                        if locked:
                            info = slots.inspect_instance_slots(
                                lane["id"],
                                sb_name,
                                job_slots=int(lane.get("job_slots", 2)),
                                browser_slots=int(lane.get("browser_slots", 1)),
                            )
                            if not info["any_busy"]:
                                try:
                                    api.stop(sb, timeout=45)
                                except Exception:
                                    pass
            if int(getattr(res, "exit_code", 0)) == 0:
                return True, f"Pruned /srv/offload on Daytona sandbox `{sb_name}`"
            return False, str(getattr(res, "result", "") or "prune failed")[:200]
        except Exception as exc:
            return False, str(exc)[:200]

    def test_connection(self, lane: dict[str, Any]) -> tuple[bool, str]:
        api_key = self._api_key(lane)
        if not api_key:
            return False, "DAYTONA_API_KEY not configured"
        try:
            from daytona import Daytona, DaytonaConfig  # type: ignore
            client = Daytona(DaytonaConfig(api_key=api_key))
            api = getattr(client, "v0", client)
            sbs = list(api.list())
            return True, f"Daytona authenticated ({len(sbs)} sandbox(es) visible)"
        except ImportError:
            return True, "Daytona API key saved (install `pip install boxlane[daytona]` to run)"
        except Exception as exc:
            return False, str(exc)[:200]
