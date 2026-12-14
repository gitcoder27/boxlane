"""E2B Firecracker micro-VM provider (pause/resume pool, lifetime spend cap, built-in template builder)."""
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


def _list_sandboxes(sandbox_cls: Any, api_key: str) -> list[Any]:
    query = None
    try:
        from e2b import SandboxQuery, SandboxState  # type: ignore

        query = SandboxQuery(state=[SandboxState.RUNNING, SandboxState.PAUSED])
    except Exception:
        query = None
    if query is not None:
        try:
            listed = sandbox_cls.list(query=query, api_key=api_key)
        except TypeError:
            listed = sandbox_cls.list(api_key=api_key)
    else:
        listed = sandbox_cls.list(api_key=api_key)
    if hasattr(listed, "next_items"):
        items: list[Any] = []
        while True:
            batch = listed.next_items()
            if not batch:
                break
            items.extend(batch)
            if not getattr(listed, "has_next", False):
                break
        return items
    return list(listed)


def _e2b_command_exit_types() -> tuple[type[BaseException], ...]:
    types: list[type[BaseException]] = []
    for mod_name in ("e2b", "e2b.sandbox.commands.command_handle"):
        try:
            mod = __import__(mod_name, fromlist=["CommandExitException"])
            cls = getattr(mod, "CommandExitException", None)
            if isinstance(cls, type) and issubclass(cls, BaseException) and cls not in types:
                types.append(cls)
        except Exception:
            pass
    return tuple(types)


def _is_e2b_timeout_exc(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    for mod_name in ("e2b", "e2b.exceptions"):
        try:
            mod = __import__(mod_name, fromlist=["TimeoutException"])
            cls = getattr(mod, "TimeoutException", None)
            if isinstance(cls, type) and isinstance(exc, cls):
                return True
        except Exception:
            pass
    return type(exc).__name__ in ("TimeoutException", "TimeoutError", "CommandTimeoutException")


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
            if is_browser:
                if not info["any_busy"]:
                    return True, "ready", sb
            else:
                if info["browser_busy"] == 0 and info["job_busy"] < info["job_total"]:
                    jpaths = [slots.slot_lock_path(lane["id"], sb, "job", i) for i in range(1, info["job_total"] + 1)]
                    if not (cwd and slots.instance_has_active_cwd(jpaths, cwd)):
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
                with slots.lifecycle_lock(f"e2b-{lane['id']}-{sb_name}", timeout=90.0):
                    running_id: str | None = None
                    paused_id: str | None = None
                    try:
                        for item in _list_sandboxes(Sandbox, api_key):
                            meta = getattr(item, "metadata", None) or {}
                            if meta.get("boxlane_name") != sb_name:
                                continue
                            sid = getattr(item, "sandbox_id", None)
                            if not sid:
                                continue
                            state = str(getattr(item, "state", "") or "").lower()
                            if "pause" in state:
                                paused_id = paused_id or str(sid)
                            else:
                                running_id = running_id or str(sid)
                    except Exception:
                        pass

                    existing_id = running_id or paused_id
                    if existing_id:
                        try:
                            try:
                                sbx = Sandbox.connect(existing_id, api_key=api_key, timeout=timeout + 120)
                            except TypeError:
                                sbx = Sandbox.connect(existing_id, api_key=api_key)
                        except Exception:
                            sbx = None
                    if sbx is None:
                        sbx = Sandbox.create(
                            template=tpl,
                            api_key=api_key,
                            timeout=timeout + 120,
                            metadata={"boxlane_name": sb_name},
                        )
                    elif hasattr(sbx, "set_timeout"):
                        try:
                            sbx.set_timeout(timeout + 120)
                        except Exception:
                            pass

                if not req.no_sync:
                    tar_bytes, _ = sync.build_sync_tar_bytes(req.workdir, extra_includes=req.extra_includes)
                    remote_tar = f"/tmp/boxlane-sync-{os.getpid()}-{uuid.uuid4().hex[:8]}.tar.gz"
                    sbx.files.write(remote_tar, tar_bytes)
                    sync_cmd = sync.build_sync_extract_cmd(remote_dir, tar_path=remote_tar)
                    sres = sbx.commands.run(sync_cmd, timeout=120)
                    sync_rc = int(getattr(sres, "exit_code", 0))
                    if sync_rc != 0:
                        msg = str(getattr(sres, "stderr", "") or getattr(sres, "stdout", "") or f"sync exit {sync_rc}").strip()[:200]
                        health.record(f"e2b:{lane['id']}:{sb_name}", False, msg)
                        return RunResult(
                            EXIT_INFRA_UNAVAILABLE,
                            lane["id"],
                            "e2b",
                            sb_name,
                            round(time.monotonic() - t0, 2),
                            infra_error=True,
                            stderr=msg,
                            reason=msg,
                        )

                script = sync.build_remote_exec_script(remote_dir, req.cmd, install_mode=req.install_mode, is_browser=req.is_browser, extra_env=req.extra_env)
                cmd_exit_types = _e2b_command_exit_types()
                stdout_text = ""
                stderr_text = ""
                streamed_out = False
                streamed_err = False
                try:
                    if not req.capture_output:
                        def _on_stdout(data: Any) -> None:
                            nonlocal streamed_out
                            streamed_out = True
                            text = data.decode("utf-8", errors="replace") if isinstance(data, (bytes, bytearray)) else str(data)
                            sys.stdout.write(text)
                            sys.stdout.flush()

                        def _on_stderr(data: Any) -> None:
                            nonlocal streamed_err
                            streamed_err = True
                            text = data.decode("utf-8", errors="replace") if isinstance(data, (bytes, bytearray)) else str(data)
                            sys.stderr.write(text)
                            sys.stderr.flush()

                        try:
                            res = sbx.commands.run(script, timeout=timeout, on_stdout=_on_stdout, on_stderr=_on_stderr)
                        except TypeError:
                            if streamed_out or streamed_err:
                                raise
                            res = sbx.commands.run(script, timeout=timeout)
                    else:
                        res = sbx.commands.run(script, timeout=timeout)
                    rc = int(getattr(res, "exit_code", 0))
                    stdout_text = str(getattr(res, "stdout", "") or "")
                    stderr_text = str(getattr(res, "stderr", "") or "")
                except Exception as cmd_exc:
                    if _is_e2b_timeout_exc(cmd_exc):
                        partial_out = str(getattr(cmd_exc, "stdout", "") or "")
                        partial_err = str(getattr(cmd_exc, "stderr", "") or "")
                        if not req.capture_output:
                            if partial_out and not streamed_out:
                                sys.stdout.write(partial_out)
                                sys.stdout.flush()
                            if partial_err and not streamed_err:
                                sys.stderr.write(partial_err)
                                sys.stderr.flush()
                        dur = round(time.monotonic() - t0, 2)
                        ledger.record_usage("e2b", {"sandbox": sb_name, "duration_sec": dur, "est_usd": round(dur * EST_USD_PER_SEC, 5), "rc": 124})
                        return RunResult(
                            rc=124,
                            lane_id=lane["id"],
                            provider="e2b",
                            instance=sb_name,
                            duration_sec=dur,
                            stdout=partial_out if req.capture_output else "",
                            stderr=partial_err if req.capture_output else "",
                            reason="command timed out",
                        )
                    is_cmd_exit = (
                        (bool(cmd_exit_types) and isinstance(cmd_exc, cmd_exit_types))
                        or type(cmd_exc).__name__ == "CommandExitException"
                    )
                    if not is_cmd_exit or not hasattr(cmd_exc, "exit_code"):
                        raise
                    rc = int(getattr(cmd_exc, "exit_code", 1))
                    stdout_text = str(getattr(cmd_exc, "stdout", "") or "")
                    stderr_text = str(getattr(cmd_exc, "stderr", "") or "")

                if not req.capture_output:
                    if stdout_text and not streamed_out:
                        sys.stdout.write(stdout_text)
                        sys.stdout.flush()
                    if stderr_text and not streamed_err:
                        sys.stderr.write(stderr_text)
                        sys.stderr.flush()

                specs = sync.parse_pull_specs(req.pull_specs)
                if specs:
                    pack_cmd = sync.build_pull_pack_cmd(remote_dir, specs, base64_output=True)
                    try:
                        pres = sbx.commands.run(pack_cmd, timeout=120)
                        if int(getattr(pres, "exit_code", 1)) == 0:
                            sync.unpack_pull_base64(str(getattr(pres, "stdout", "") or ""), req.workdir, specs)
                    except Exception:
                        pass
                dur = round(time.monotonic() - t0, 2)
                ledger.record_usage("e2b", {"sandbox": sb_name, "duration_sec": dur, "est_usd": round(dur * EST_USD_PER_SEC, 5), "rc": rc})
                health.record(f"e2b:{lane['id']}:{sb_name}", True)
                return RunResult(
                    rc=rc,
                    lane_id=lane["id"],
                    provider="e2b",
                    instance=sb_name,
                    duration_sec=dur,
                    stdout=stdout_text if req.capture_output else "",
                    stderr=stderr_text if req.capture_output else "",
                )
        except Exception as exc:
            health.record(f"e2b:{lane['id']}:{sb_name}", False, str(exc))
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "e2b", sb_name, round(time.monotonic() - t0, 2), infra_error=True, stderr=str(exc), reason=str(exc))
        finally:
            lease.release()
            if sbx is not None:
                with slots.lifecycle_lock(f"e2b-{lane['id']}-{sb_name}", timeout=30.0) as locked:
                    if locked:
                        info = slots.inspect_instance_slots(
                            lane["id"],
                            sb_name,
                            job_slots=int(lane.get("job_slots", 2)),
                            browser_slots=int(lane.get("browser_slots", 1)),
                        )
                        if not info["any_busy"]:
                            try:
                                if hasattr(sbx, "beta_pause"):
                                    sbx.beta_pause()
                                else:
                                    sbx.kill()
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

    def pause(self, lane: dict[str, Any], *, instance: str | None = None, only_idle: bool = False) -> tuple[bool, str]:
        api_key = self._api_key(lane)
        if not api_key:
            return False, "E2B_API_KEY not configured"
        try:
            from e2b import Sandbox  # type: ignore
        except ImportError:
            return False, "e2b SDK not installed (`pip install boxlane[e2b]`)"
        targets = {instance} if instance else set(self.instances(lane))
        paused: list[str] = []
        skipped_busy: list[str] = []
        try:
            for item in _list_sandboxes(Sandbox, api_key):
                meta = getattr(item, "metadata", None) or {}
                bname = str(meta.get("boxlane_name") or "").strip()
                sid = getattr(item, "sandbox_id", None)
                if not sid or not bname or (targets and bname not in targets):
                    continue
                if "pause" in str(getattr(item, "state", "") or "").lower():
                    continue
                if only_idle:
                    with slots.lifecycle_lock(f"e2b-{lane['id']}-{bname}", timeout=10.0) as locked:
                        if not locked:
                            if bname not in skipped_busy:
                                skipped_busy.append(bname)
                            continue
                        info = slots.inspect_instance_slots(
                            lane["id"],
                            bname,
                            job_slots=int(lane.get("job_slots", 2)),
                            browser_slots=int(lane.get("browser_slots", 1)),
                        )
                        if info["any_busy"]:
                            if bname not in skipped_busy:
                                skipped_busy.append(bname)
                            continue
                        try:
                            sbx = Sandbox.connect(sid, api_key=api_key)
                            if hasattr(sbx, "beta_pause"):
                                sbx.beta_pause()
                            else:
                                sbx.kill()
                            paused.append(bname)
                        except Exception:
                            continue
                else:
                    try:
                        sbx = Sandbox.connect(sid, api_key=api_key)
                        if hasattr(sbx, "beta_pause"):
                            sbx.beta_pause()
                        else:
                            sbx.kill()
                        paused.append(bname)
                    except Exception:
                        continue
            if paused and skipped_busy:
                return True, f"Paused E2B sandbox(es): {', '.join(paused)} (skipped busy: {', '.join(skipped_busy)})"
            if paused:
                return True, f"Paused E2B sandbox(es): {', '.join(paused)}"
            if skipped_busy:
                return False, f"Skipped busy E2B sandbox(es): {', '.join(skipped_busy)}"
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
            for item in _list_sandboxes(Sandbox, api_key):
                meta = getattr(item, "metadata", None) or {}
                bname = str(meta.get("boxlane_name") or "").strip()
                sid = getattr(item, "sandbox_id", None)
                if not sid or not bname or (targets and bname not in targets):
                    continue
                was_paused = "pause" in str(getattr(item, "state", "") or "").lower()
                sbx = None
                try:
                    sbx = Sandbox.connect(sid, api_key=api_key)
                    sbx.commands.run(cmd, timeout=60)
                    pruned.append(bname)
                except Exception:
                    continue
                finally:
                    if was_paused and sbx is not None:
                        with slots.lifecycle_lock(f"e2b-{lane['id']}-{bname}", timeout=30.0) as locked:
                            if locked:
                                info = slots.inspect_instance_slots(
                                    lane["id"],
                                    bname,
                                    job_slots=int(lane.get("job_slots", 2)),
                                    browser_slots=int(lane.get("browser_slots", 1)),
                                )
                                if not info["any_busy"]:
                                    try:
                                        if hasattr(sbx, "beta_pause"):
                                            sbx.beta_pause()
                                        else:
                                            sbx.kill()
                                    except Exception:
                                        try:
                                            sbx.kill()
                                        except Exception:
                                            pass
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
            _list_sandboxes(Sandbox, api_key)
            return True, "E2B API key verified"
        except ImportError:
            return True, "E2B API key saved (install `pip install boxlane[e2b]` to run)"
        except Exception as exc:
            return False, str(exc)[:200]
