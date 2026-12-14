"""Modal serverless 1x-rate Function burst provider (multi-profile, up to 8 slots/profile, built-in deploy)."""
from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from typing import Any

from boxlane import health, ledger, platform as bl_platform, slots, sync
from boxlane.health import EXIT_INFRA_UNAVAILABLE, EXIT_SLOT_BUSY
from boxlane.paths import home_dir, provider_state_file
from boxlane.providers.base import AuthField, ConfigField, ProviderDriver, ProviderMeta, RunRequest, RunResult
from boxlane.security import load_credentials

EST_USD_PER_SEC = 0.16 / 3600.0  # 1x Function rate: 2 phys cores (4 vCPU) + 8 GiB RAM
_MODAL_ENV_LOCK = threading.Lock()


def _is_modal_timeout_exc(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return True
    try:
        import modal.exception  # type: ignore

        ft_cls = getattr(modal.exception, "FunctionTimeoutError", None)
        if isinstance(ft_cls, type) and isinstance(exc, ft_cls):
            return True
    except Exception:
        pass
    return type(exc).__name__ in ("FunctionTimeoutError", "TimeoutExpired", "TimeoutError")

MODAL_APP_TEMPLATE = '''"""Auto-generated Boxlane 1x-rate Modal Function runner."""
from __future__ import annotations
import io, os, pathlib, shlex, shutil, signal, subprocess, tarfile, tempfile, threading, time
import modal

APP_NAME = "{app_name}"
VOLUME_NAME = "{volume_name}"

app = modal.App(APP_NAME)
cache_vol = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)
CACHE_ROOT = "/vol"

offload_image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("git", "curl", "ca-certificates", "unzip", "rsync", "build-essential", "pkg-config", "procps", "xz-utils")
    .pip_install("uv")
    .run_commands(
        "curl -fsSL https://nodejs.org/dist/v22.14.0/node-v22.14.0-linux-x64.tar.xz -o /tmp/node.tar.xz && "
        "tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1 && rm -f /tmp/node.tar.xz && npm install -g pnpm yarn",
        "curl -fsSL https://bun.sh/install | bash && ln -sf /root/.bun/bin/bun /usr/local/bin/bun && ln -sf /root/.bun/bin/bunx /usr/local/bin/bunx",
        "mkdir -p /opt/ms-playwright && PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright npx -y playwright install --with-deps chromium && "
        "CHROME=$(find /opt/ms-playwright -type f -name chrome | head -n 1) && if [ -n \\"$CHROME\\" ]; then ln -sf \\"$CHROME\\" /usr/local/bin/chromium; fi",
    )
    .env({{
        "PLAYWRIGHT_BROWSERS_PATH": "/opt/ms-playwright",
        "CHROME_PATH": "/usr/local/bin/chromium",
        "CHROMIUM_PATH": "/usr/local/bin/chromium",
        "PUPPETEER_EXECUTABLE_PATH": "/usr/local/bin/chromium",
        "NEXT_TELEMETRY_DISABLED": "1",
        "CI": "1",
    }})
)

@app.function(image=offload_image, cpu=2.0, memory=8192, timeout=900, scaledown_window=15, volumes={{CACHE_ROOT: cache_vol}})
def run_job(tar_bytes: bytes, slug: str, script: str, pull_specs: list[str] | None = None, timeout_sec: int = 600):
    for sub in ("pnpm", "npm", "uv", "bun"):
        os.makedirs(f"{{CACHE_ROOT}}/{{sub}}", exist_ok=True)
    workdir = pathlib.Path(tempfile.mkdtemp(prefix=f"bl-{{slug[:20]}}-", dir="/tmp"))
    try:
        if tar_bytes:
            with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
                tf.extractall(path=str(workdir), filter="data")
        env = os.environ.copy()
        env["PNPM_STORE_DIR"] = f"{{CACHE_ROOT}}/pnpm"
        env["npm_config_cache"] = f"{{CACHE_ROOT}}/npm"
        env["UV_CACHE_DIR"] = f"{{CACHE_ROOT}}/uv"
        env["BUN_INSTALL_CACHE_DIR"] = f"{{CACHE_ROOT}}/bun"
        proc = subprocess.Popen(
            ["bash", "-s"],
            cwd=str(workdir),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        assert proc.stdin and proc.stdout
        wait_sec = max(10, int(timeout_sec))
        timed_out = threading.Event()
        def _kill_proc():
            timed_out.set()
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        timer = threading.Timer(wait_sec, _kill_proc)
        timer.daemon = True
        timer.start()
        try:
            try:
                proc.stdin.write(script.encode("utf-8"))
                proc.stdin.close()
            except BrokenPipeError:
                pass
            for chunk in iter(lambda: proc.stdout.read(4096), b""):
                yield ("out", chunk)
            rc = proc.wait(timeout=wait_sec)
        except subprocess.TimeoutExpired:
            _kill_proc()
            rc = proc.wait()
        finally:
            timer.cancel()
        if timed_out.is_set():
            rc = 124
        artifacts = None
        if pull_specs:
            buf = io.BytesIO()
            added = 0
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                for idx, spec in enumerate(pull_specs):
                    rrel = spec.split(":", 1)[0] if ":" in spec else spec
                    src = pathlib.Path(rrel) if rrel.startswith("/") else (workdir / rrel)
                    if src.exists():
                        tf.add(str(src), arcname=f"pull_{{idx}}")
                        added += 1
            if added:
                artifacts = buf.getvalue()
        if rc != 124:
            try:
                cache_vol.commit()
            except Exception:
                pass
        yield ("done", {{"rc": int(rc), "artifacts": artifacts}})
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
'''


def _modal_toml_profiles() -> list[str]:
    toml_path = pathlib.Path(os.environ.get("MODAL_CONFIG_PATH", str(home_dir() / ".modal.toml")))
    if not toml_path.is_file():
        return []
    try:
        data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    active: list[str] = []
    others: list[str] = []
    for name, sec in data.items():
        if not isinstance(sec, dict):
            continue
        if not (sec.get("token_id") and sec.get("token_secret")):
            continue
        if sec.get("active"):
            active.append(name)
        else:
            others.append(name)
    return active + others


class ModalProvider(ProviderDriver):
    meta = ProviderMeta(
        kind="modal",
        name="Modal",
        tagline="Serverless x86_64 burst pool (up to 8 parallel slots/profile, 1x Function rate, $0 idle)",
        category="serverless",
        specs="4 vCPU (2 phys) / 8 GiB RAM / persistent Volume",
        pricing="$30/mo Starter credit (~185 hrs/mo @ ~$0.16/hr)",
        docs_url="https://modal.com/docs",
        supports_docker=False,
        supports_browser=True,
        default_max_timeout_sec=840,
        default_job_slots=8,
        default_browser_slots=8,
        supports_provision=True,
        supports_pause=False,
        supports_prune=False,
        auth_fields=[
            AuthField("token_id", "Modal Token ID (or use ~/.modal.toml)", "secret", False, "ak-...", "Optional if `~/.modal.toml` is already configured"),
            AuthField("token_secret", "Modal Token Secret", "secret", False, "as-...", "Matches your Modal token ID"),
        ],
        config_fields=[
            ConfigField("app_name", "Modal App Name", "text", "boxlane-offload"),
            ConfigField("local_budget_usd_per_profile", "Monthly cap per profile (USD)", "number", 25.0),
            ConfigField("job_slots", "Max concurrent slots per profile", "number", 8),
            ConfigField("max_timeout_sec", "Max timeout (seconds)", "number", 840),
        ],
        default_lane={
            "id": "modal",
            "provider": "modal",
            "label": "Modal Pool",
            "enabled": True,
            "app_name": "boxlane-offload",
            "max_timeout_sec": 840,
            "supports_docker": False,
            "supports_browser": True,
            "browser_slots": 8,
            "job_slots": 8,
            "local_budget_usd_per_profile": 25.0,
            "max_slots_per_profile": 8,
        },
    )

    def _creds(self, lane: dict[str, Any]) -> dict[str, Any]:
        return load_credentials(f"modal-{lane['id']}") or load_credentials("modal")

    def instances(self, lane: dict[str, Any]) -> list[str]:
        creds = self._creds(lane)
        if str(creds.get("token_id") or "").strip() and str(creds.get("token_secret") or "").strip():
            return ["default"]
        if os.environ.get("MODAL_TOKEN_ID", "").strip() and os.environ.get("MODAL_TOKEN_SECRET", "").strip():
            return ["default"]
        profs = _modal_toml_profiles()
        if profs:
            return profs
        return ["default"]

    def is_configured(self, lane: dict[str, Any]) -> tuple[bool, str]:
        creds = self._creds(lane)
        has_token = bool(str(creds.get("token_id") or "").strip() and str(creds.get("token_secret") or "").strip())
        has_env = bool(os.environ.get("MODAL_TOKEN_ID", "").strip() and os.environ.get("MODAL_TOKEN_SECRET", "").strip())
        has_toml = bool(_modal_toml_profiles())
        if not (has_token or has_env or has_toml):
            return False, "Modal credentials not configured (`modal token set` or add token in UI)"
        return True, "configured"

    def budget_status(self, lane: dict[str, Any]) -> dict[str, Any]:
        cap_per = float(lane.get("local_budget_usd_per_profile", 25.0))
        profs = self.instances(lane)
        total_cap = round(cap_per * max(1, len(profs)), 2)
        total_used = 0.0
        any_under = False
        for p in profs:
            p_used, _ = ledger.sum_usage("modal", "est_usd", monthly=True, filter_key="profile", filter_val=p)
            total_used += p_used
            if p_used < cap_per:
                any_under = True
        total_used = round(total_used, 4)
        pct = round(100.0 * total_used / total_cap, 1) if total_cap > 0 else None
        return {
            "ok": any_under,
            "label": f"${total_used:.2f} / ${total_cap:.0f} mo",
            "used": round(total_used, 2),
            "cap": total_cap,
            "unit": "USD",
            "pct": pct,
            "reason": "" if any_under else f"all Modal profiles hit ${cap_per:.0f}/mo local cap",
        }

    def _max_slots(self, lane: dict[str, Any]) -> int:
        val = lane.get("job_slots")
        if val is None:
            val = lane.get("max_slots_per_profile", 8)
        return max(1, int(val))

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
        h_ok, h_reason = health.check(f"modal:{lane['id']}")
        if not h_ok:
            return False, h_reason, None

        cap_per = float(lane.get("local_budget_usd_per_profile", 25.0))
        max_slots = self._max_slots(lane)
        last_health_reason = ""
        for prof in self.instances(lane):
            p_ok, p_reason = health.check(f"modal:{lane['id']}:{prof}")
            if not p_ok:
                last_health_reason = p_reason
                continue
            used, _ = ledger.sum_usage("modal", "est_usd", monthly=True, filter_key="profile", filter_val=prof)
            if used >= cap_per:
                continue
            info = slots.inspect_instance_slots(lane["id"], prof, job_slots=max_slots, browser_slots=0)
            if info["job_busy"] < max_slots:
                return True, "ready", prof
        bud = self.budget_status(lane)
        return False, bud.get("reason") or last_health_reason or "all Modal slots busy", None

    def _modal_env(self, lane: dict[str, Any], profile: str) -> dict[str, str]:
        env = os.environ.copy()
        creds = self._creds(lane)
        if creds.get("token_id") and creds.get("token_secret"):
            env.pop("MODAL_PROFILE", None)
            env["MODAL_TOKEN_ID"] = str(creds["token_id"])
            env["MODAL_TOKEN_SECRET"] = str(creds["token_secret"])
        elif profile and profile != "default":
            env.pop("MODAL_TOKEN_ID", None)
            env.pop("MODAL_TOKEN_SECRET", None)
            env["MODAL_PROFILE"] = profile
        else:
            env.pop("MODAL_PROFILE", None)
        return env

    def _apply_modal_env(self, lane: dict[str, Any], profile: str) -> dict[str, str | None]:
        old_env = {k: os.environ.get(k) for k in ("MODAL_PROFILE", "MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")}
        new_env = self._modal_env(lane, profile)
        for k in old_env:
            if k in new_env:
                os.environ[k] = new_env[k]
            else:
                os.environ.pop(k, None)
        return old_env

    @staticmethod
    def _restore_modal_env(old_env: dict[str, str | None]) -> None:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _build_modal_client(self, client_cls: Any, lane: dict[str, Any], profile: str) -> Any:
        creds = self._creds(lane)
        tok_id = str(creds.get("token_id") or "").strip()
        tok_sec = str(creds.get("token_secret") or "").strip()
        if not (tok_id and tok_sec) and (not profile or profile == "default"):
            env_id = os.environ.get("MODAL_TOKEN_ID", "").strip()
            env_sec = os.environ.get("MODAL_TOKEN_SECRET", "").strip()
            if env_id and env_sec:
                tok_id, tok_sec = env_id, env_sec
        if tok_id and tok_sec and hasattr(client_cls, "from_credentials"):
            return client_cls.from_credentials(tok_id, tok_sec)
        if hasattr(client_cls, "from_env"):
            with _MODAL_ENV_LOCK:
                old_env = self._apply_modal_env(lane, profile)
                try:
                    return client_cls.from_env()
                finally:
                    self._restore_modal_env(old_env)
        return None

    def run(self, lane: dict[str, Any], req: RunRequest, *, instance: str | None = None) -> RunResult:
        t0 = time.monotonic()
        prof = instance or self.instances(lane)[0]
        max_slots = self._max_slots(lane)
        lease = slots.try_acquire_slot(
            lane_id=lane["id"],
            provider="modal",
            instance=prof,
            is_browser=False,  # Modal isolates every invocation in its own container!
            job_slots=max_slots,
            browser_slots=0,
            exclusive_browser=False,
            cwd=str(req.workdir),
            cmd=req.cmd,
            prevent_same_cwd=False,
        )
        if lease is None:
            return RunResult(EXIT_SLOT_BUSY, lane["id"], "modal", prof, round(time.monotonic() - t0, 2), slot_busy=True, reason="modal profile slots full")

        try:
            import modal  # type: ignore
        except ImportError:
            lease.release()
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "modal", prof, round(time.monotonic() - t0, 2), infra_error=True, reason="modal package not installed (`pip install boxlane[modal]`)")

        app_name = str(lane.get("app_name") or "boxlane-offload")
        slug = sync.slugify_project(req.workdir)
        tar_bytes = b"" if req.no_sync else sync.build_sync_tar_bytes(req.workdir, extra_includes=req.extra_includes)[0]
        script = sync.build_remote_exec_script(
            ".",
            req.cmd,
            install_mode=req.install_mode,
            is_browser=req.is_browser,
            extra_env=req.extra_env,
            cache_root="/vol",
            playwright_path="/opt/ms-playwright",
        )
        timeout = min(int(req.timeout_sec), int(lane.get("max_timeout_sec", 840)))

        stdout_chunks: list[str] = []
        pull_warnings: list[str] = []

        def _stream_fn(fn_obj: Any) -> int:
            rc_val = 1
            artifacts = None
            for kind, payload in fn_obj.remote_gen(tar_bytes, slug, script, req.pull_specs or None, timeout):
                if kind == "out":
                    text = payload.decode("utf-8", errors="replace") if isinstance(payload, (bytes, bytearray)) else str(payload)
                    if req.capture_output:
                        stdout_chunks.append(text)
                    else:
                        sys.stdout.write(text)
                        sys.stdout.flush()
                elif kind == "done" and isinstance(payload, dict):
                    rc_val = int(payload.get("rc", 1))
                    artifacts = payload.get("artifacts")
            if artifacts and req.pull_specs:
                try:
                    sync.unpack_pull_tar(artifacts, req.workdir, sync.parse_pull_specs(req.pull_specs))
                except Exception as pull_exc:
                    warn_msg = f"boxlane: artifact pull failed: {pull_exc}"
                    pull_warnings.append(warn_msg)
                    if not req.capture_output:
                        sys.stderr.write(warn_msg + "\n")
                        sys.stderr.flush()
            return rc_val

        try:
            with lease:
                client_cls = getattr(modal, "Client", None)
                client = self._build_modal_client(client_cls, lane, prof) if client_cls is not None else None
                fn = None
                hydrated = False
                if client is not None:
                    fn = modal.Function.from_name(app_name, "run_job")
                    if hasattr(fn, "hydrate"):
                        try:
                            fn.hydrate(client=client)
                            hydrated = True
                        except TypeError:
                            hydrated = False
                if hydrated and fn is not None:
                    rc = _stream_fn(fn)
                else:
                    with _MODAL_ENV_LOCK:
                        old_env = self._apply_modal_env(lane, prof)
                        try:
                            fn = modal.Function.from_name(app_name, "run_job")
                            rc = _stream_fn(fn)
                        finally:
                            self._restore_modal_env(old_env)

                dur = round(time.monotonic() - t0, 2)
                ledger.record_usage("modal", {"profile": prof, "duration_sec": dur, "est_usd": round(dur * EST_USD_PER_SEC, 5), "rc": rc})
                if rc != 124:
                    health.record(f"modal:{lane['id']}:{prof}", True)
                pull_warn = "\n".join(pull_warnings)
                return RunResult(
                    rc=rc,
                    lane_id=lane["id"],
                    provider="modal",
                    instance=prof,
                    duration_sec=dur,
                    stdout="".join(stdout_chunks) if req.capture_output else "",
                    stderr=pull_warn if req.capture_output else "",
                    reason="command timed out" if rc == 124 else pull_warn,
                )
        except Exception as exc:
            dur = round(time.monotonic() - t0, 2)
            if _is_modal_timeout_exc(exc):
                ledger.record_usage("modal", {"profile": prof, "duration_sec": dur, "est_usd": round(dur * EST_USD_PER_SEC, 5), "rc": 124})
                return RunResult(
                    rc=124,
                    lane_id=lane["id"],
                    provider="modal",
                    instance=prof,
                    duration_sec=dur,
                    stdout="".join(stdout_chunks) if req.capture_output else "",
                    reason="command timed out",
                )
            health.record(f"modal:{lane['id']}:{prof}", False, str(exc))
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "modal", prof, dur, infra_error=True, stderr=str(exc), reason=str(exc))

    def provision(self, lane: dict[str, Any]) -> tuple[bool, str]:
        modal_bin = bl_platform.find_executable("modal")
        if not modal_bin:
            return False, "`modal` CLI not found (`pip install boxlane[modal]`)"
        app_name = str(lane.get("app_name") or "boxlane-offload")
        app_file = provider_state_file("modal", f"{app_name}.py")
        app_file.parent.mkdir(parents=True, exist_ok=True)
        app_file.write_text(
            MODAL_APP_TEMPLATE.format(app_name=app_name, volume_name=f"{app_name}-cache"),
            encoding="utf-8",
        )
        deployed: list[str] = []
        for prof in self.instances(lane):
            p = subprocess.run(
                [modal_bin, "deploy", str(app_file)],
                env=self._modal_env(lane, prof),
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
            )
            if p.returncode != 0:
                return False, f"Modal deploy failed on {prof}: {(p.stderr or p.stdout).strip()[:240]}"
            deployed.append(prof)
        return True, f"Deployed Modal app `{app_name}` to profiles: {', '.join(deployed)}"

    def test_connection(self, lane: dict[str, Any]) -> tuple[bool, str]:
        ok, reason = self.is_configured(lane)
        if not ok:
            return False, reason
        modal_bin = bl_platform.find_executable("modal")
        if not modal_bin:
            return True, f"Credentials found for {len(self.instances(lane))} profile(s) (install `modal` SDK to deploy/run)"
        prof = self.instances(lane)[0]
        p = subprocess.run([modal_bin, "app", "list"], env=self._modal_env(lane, prof), capture_output=True, text=True, timeout=20, check=False)
        if p.returncode == 0:
            return True, f"Modal authenticated ({len(self.instances(lane))} profile(s))"
        return False, (p.stderr or p.stdout or f"exit {p.returncode}").strip()[:200]
