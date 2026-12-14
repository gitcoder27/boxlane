"""Simular Box provider (Streamable HTTP MCP client, instant auto-hibernate, credit guardrails)."""
from __future__ import annotations

import base64
import json
import os
import re
import shlex
import sys
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

from boxlane import health, ledger, slots, sync
from boxlane.health import EXIT_INFRA_UNAVAILABLE, EXIT_SLOT_BUSY
from boxlane.providers.base import AuthField, ConfigField, ProviderDriver, ProviderMeta, RunRequest, RunResult
from boxlane.security import load_credentials

MCP_URL = "https://mcp.box.simular.ai/mcp"
_SYNC_B64_CHUNK_SIZE = 48 * 1024
_RC_SENTINEL_RE = re.compile(r"(?:\r?\n)?__BOXLANE_RC__=(\d+)(?:\r?\n)?")
_SYNC_RC_SENTINEL_RE = re.compile(r"(?:\r?\n)?__BOXLANE_SYNC_RC__=(\d+)(?:\r?\n)?")


def _extract_sentinel_rc(text: str, pattern: re.Pattern[str] = _RC_SENTINEL_RE) -> tuple[int | None, str]:
    matches = list(pattern.finditer(text))
    if not matches:
        return None, text
    m = matches[-1]
    rc = int(m.group(1))
    before = text[: m.start()]
    after = text[m.end() :]
    if before and after and not before.endswith("\n") and not after.startswith("\n"):
        cleaned = before + "\n" + after
    else:
        cleaned = before + after
    return rc, cleaned


def _is_simular_timeout_msg(msg: str) -> bool:
    low = (msg or "").lower()
    if "504" in low or "gateway timeout" in low:
        return False
    return "timed out" in low or "timeout exceeded" in low


def _mcp_call(api_key: str, tool_name: str, arguments: dict[str, Any], timeout: int = 120) -> tuple[bool, dict[str, Any] | str]:
    body = json.dumps({
        "jsonrpc": "2.0",
        "id": int(time.time() * 1000) % 10_000_000,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments},
    }).encode("utf-8")
    req = urllib.request.Request(
        MCP_URL,
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}: {e.read().decode('utf-8', errors='replace')[:180]}"
    except Exception as exc:
        return False, str(exc)

    # Parse JSON or SSE data: line
    text = raw.strip()
    if text.startswith("data:") or "\ndata:" in text:
        for line in reversed(text.splitlines()):
            if line.startswith("data:"):
                text = line[5:].strip()
                break
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return False, f"non-JSON response: {text[:160]}"
    if "error" in parsed:
        return False, str(parsed["error"])[:200]
    res = parsed.get("result") or {}
    if res.get("isError"):
        return False, str(res.get("content") or "MCP tool error")[:200]
    return True, res


class SimularBoxProvider(ProviderDriver):
    meta = ProviderMeta(
        kind="simular",
        name="Simular Box",
        tagline="Cloud x86_64 Zen 4 desktop VM with Node 24, Chrome/Playwright & instant auto-hibernate",
        category="cloud-vm",
        specs="4 vCPU AMD EPYC Zen 4 / 8 GiB RAM / 40 GiB disk",
        pricing="200 credits/hr awake, 0 credits/hr hibernated",
        docs_url="https://simular.ai",
        supports_docker=False,
        supports_browser=True,
        default_max_timeout_sec=1200,
        default_job_slots=2,
        default_browser_slots=1,
        supports_provision=False,
        supports_pause=True,
        supports_prune=True,
        auth_fields=[
            AuthField("api_key", "Simular Box API Key", "secret", True, "sbx_...", "Personal bearer token for mcp.box.simular.ai", "SIMULAR_BOX_API_KEY"),
        ],
        config_fields=[
            ConfigField("box", "Box Name", "text", "main"),
            ConfigField("local_budget_credits", "Local credit cap", "number", 4500.0),
            ConfigField("credits_per_hour", "Credits per active hour", "number", 200.0),
            ConfigField("max_timeout_sec", "Max timeout (seconds)", "number", 1200),
        ],
        default_lane={
            "id": "simular",
            "provider": "simular",
            "label": "Simular Box",
            "enabled": True,
            "box": "main",
            "max_timeout_sec": 1200,
            "supports_docker": False,
            "supports_browser": True,
            "browser_slots": 1,
            "job_slots": 2,
            "local_budget_credits": 4500.0,
            "credit_limit": 5000.0,
            "credit_reserve": 500.0,
            "credits_per_hour": 200.0,
        },
    )

    def _api_key(self, lane: dict[str, Any]) -> str:
        creds = load_credentials(f"simular-{lane['id']}") or load_credentials("simular")
        return str(creds.get("api_key") or os.environ.get("SIMULAR_BOX_API_KEY") or "").strip()

    def instances(self, lane: dict[str, Any]) -> list[str]:
        return [str(lane.get("box") or "main")]

    def is_configured(self, lane: dict[str, Any]) -> tuple[bool, str]:
        if not self._api_key(lane):
            return False, "SIMULAR_BOX_API_KEY not configured"
        return True, "configured"

    def budget_status(self, lane: dict[str, Any]) -> dict[str, Any]:
        cap = float(lane.get("local_budget_credits", 4500.0))
        used, _ = ledger.sum_usage("simular", "est_credits", monthly=False)
        ok = used < cap
        return {
            "ok": ok,
            "label": f"{used:.0f} / {cap:.0f} cr",
            "used": round(used, 1),
            "cap": cap,
            "unit": "credits",
            "pct": round(100.0 * used / cap, 1) if cap > 0 else None,
            "reason": "" if ok else "Simular Box credit cap reached",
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
        box = self.instances(lane)[0]
        h_ok, h_reason = health.check(f"simular:{lane['id']}:{box}")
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
        return True, "ready", box

    def _hibernate_if_idle(self, lane: dict[str, Any], box: str) -> None:
        key = self._api_key(lane)
        if not key:
            return
        with slots.lifecycle_lock(f"simular-{lane['id']}-{box}", timeout=30.0) as locked:
            if not locked:
                return
            info = slots.inspect_instance_slots(lane["id"], box, job_slots=int(lane.get("job_slots", 2)), browser_slots=int(lane.get("browser_slots", 1)))
            if not info["any_busy"]:
                try:
                    _mcp_call(key, "box_hibernate", {"box": box}, timeout=30)
                except Exception:
                    pass

    def run(self, lane: dict[str, Any], req: RunRequest, *, instance: str | None = None) -> RunResult:
        t0 = time.monotonic()
        box = instance or self.instances(lane)[0]
        key = self._api_key(lane)
        if not key:
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "simular", box, 0.0, infra_error=True, reason="API key missing")

        lease = slots.try_acquire_slot(
            lane_id=lane["id"],
            provider="simular",
            instance=box,
            is_browser=req.is_browser,
            job_slots=int(lane.get("job_slots", 2)),
            browser_slots=int(lane.get("browser_slots", 1)),
            exclusive_browser=True,
            cwd=str(req.workdir),
            cmd=req.cmd,
        )
        if lease is None:
            return RunResult(EXIT_SLOT_BUSY, lane["id"], "simular", box, round(time.monotonic() - t0, 2), slot_busy=True, reason="box busy")

        slug = sync.slugify_project(req.workdir)
        remote_dir = f"/workspace/offload/{slug}"
        cph = float(lane.get("credits_per_hour", 200.0))

        woke = False
        try:
            with lease:
                with slots.lifecycle_lock(f"simular-{lane['id']}-{box}", timeout=60.0):
                    ok_wake, wake_res = _mcp_call(key, "box_ensure", {"box": box, "wait": True}, timeout=90)
                    if not ok_wake:
                        health.record(f"simular:{lane['id']}:{box}", False, str(wake_res))
                        return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "simular", box, round(time.monotonic() - t0, 2), infra_error=True, reason=str(wake_res))
                    woke = True

                if not req.no_sync:
                    tar_bytes, _ = sync.build_sync_tar_bytes(req.workdir, extra_includes=req.extra_includes)
                    b64 = base64.b64encode(tar_bytes).decode("ascii")
                    sync_tok = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
                    remote_b64 = f"/tmp/boxlane-sync-{sync_tok}.b64"
                    remote_tar = f"/tmp/boxlane-sync-{sync_tok}.tar.gz"
                    chunks = [b64[i : i + _SYNC_B64_CHUNK_SIZE] for i in range(0, len(b64), _SYNC_B64_CHUNK_SIZE)] or [""]
                    for idx, chunk in enumerate(chunks):
                        redir = ">" if idx == 0 else ">>"
                        write_cmd = f"printf '%s' {shlex.quote(chunk)} {redir} {shlex.quote(remote_b64)}"
                        ok_c, c_res = _mcp_call(key, "shell", {"box": box, "command": write_cmd, "timeout_s": 60}, timeout=90)
                        if not ok_c:
                            if idx > 0:
                                try:
                                    _mcp_call(key, "shell", {"box": box, "command": f"rm -f {shlex.quote(remote_b64)} {shlex.quote(remote_tar)}", "timeout_s": 15}, timeout=20)
                                except Exception:
                                    pass
                            msg = str(c_res)[:200]
                            health.record(f"simular:{lane['id']}:{box}", False, msg)
                            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "simular", box, round(time.monotonic() - t0, 2), infra_error=True, stderr=msg, reason=msg)
                    extract_cmd = sync.build_sync_extract_cmd(remote_dir, tar_path=remote_tar)
                    sync_cmd = (
                        f"( _b64={shlex.quote(remote_b64)}; _tar={shlex.quote(remote_tar)}; "
                        f"trap 'rm -f \"$_b64\" \"$_tar\"' EXIT; "
                        f"base64 -d \"$_b64\" > \"$_tar\" && rm -f \"$_b64\" && {extract_cmd} ); "
                        f"_bl_sync_rc=$?; "
                        f"printf '\\n__BOXLANE_SYNC_RC__=%d\\n' \"$_bl_sync_rc\""
                    )
                    ok_s, s_res = _mcp_call(key, "shell", {"box": box, "command": sync_cmd, "timeout_s": 120}, timeout=140)
                    if not ok_s:
                        msg = str(s_res)[:200]
                        health.record(f"simular:{lane['id']}:{box}", False, msg)
                        return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "simular", box, round(time.monotonic() - t0, 2), infra_error=True, stderr=msg, reason=msg)
                    if isinstance(s_res, dict):
                        sync_raw = "\n".join(c.get("text", "") for c in s_res.get("content", []) if isinstance(c, dict))
                    else:
                        sync_raw = str(s_res)
                    sync_rc, sync_out = _extract_sentinel_rc(sync_raw, _SYNC_RC_SENTINEL_RE)
                    if sync_rc != 0:
                        msg = (sync_out.strip() or (f"sync exit {sync_rc}" if sync_rc is not None else "sync missing exit sentinel"))[:200]
                        health.record(f"simular:{lane['id']}:{box}", False, msg)
                        return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "simular", box, round(time.monotonic() - t0, 2), infra_error=True, stderr=msg, reason=msg)

                script = sync.build_remote_exec_script(
                    remote_dir,
                    req.cmd,
                    install_mode=req.install_mode,
                    is_browser=req.is_browser,
                    extra_env=req.extra_env,
                    cache_root="/workspace/caches",
                )
                eof_tok = f"__BOXLANE_SCRIPT_{uuid.uuid4().hex[:12]}__"
                while eof_tok in script:
                    eof_tok = f"__BOXLANE_SCRIPT_{uuid.uuid4().hex[:12]}__"
                wrapped_script = (
                    f"bash -s <<'{eof_tok}'\n"
                    f"{script.rstrip(chr(10))}\n"
                    f"{eof_tok}\n"
                    f"_bl_rc=$?\n"
                    f"printf '\\n__BOXLANE_RC__=%d\\n' \"$_bl_rc\"\n"
                )
                timeout_s = min(int(req.timeout_sec), int(lane.get("max_timeout_sec", 1200)))
                try:
                    ok_e, e_res = _mcp_call(key, "shell", {"box": box, "command": wrapped_script, "timeout_s": timeout_s}, timeout=timeout_s + 30)
                except TimeoutError:
                    dur = round(time.monotonic() - t0, 2)
                    ledger.record_usage("simular", {"box": box, "duration_sec": dur, "est_credits": round((dur / 3600.0) * cph, 3), "rc": 124})
                    return RunResult(
                        rc=124,
                        lane_id=lane["id"],
                        provider="simular",
                        instance=box,
                        duration_sec=dur,
                        reason="command timed out",
                    )
                if not ok_e:
                    msg = str(e_res)[:200]
                    if _is_simular_timeout_msg(msg):
                        dur = round(time.monotonic() - t0, 2)
                        ledger.record_usage("simular", {"box": box, "duration_sec": dur, "est_credits": round((dur / 3600.0) * cph, 3), "rc": 124})
                        return RunResult(
                            rc=124,
                            lane_id=lane["id"],
                            provider="simular",
                            instance=box,
                            duration_sec=dur,
                            reason="command timed out",
                        )
                    health.record(f"simular:{lane['id']}:{box}", False, msg)
                    return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "simular", box, round(time.monotonic() - t0, 2), infra_error=True, stderr=msg, reason=msg)
                if isinstance(e_res, dict):
                    parts = [c.get("text", "") for c in e_res.get("content", []) if isinstance(c, dict)]
                    raw_out = "\n".join(parts)
                else:
                    raw_out = str(e_res)
                sentinel_rc, text_out = _extract_sentinel_rc(raw_out)
                if sentinel_rc is None and _is_simular_timeout_msg(raw_out):
                    if not req.capture_output and text_out:
                        sys.stdout.write(text_out)
                        sys.stdout.flush()
                    dur = round(time.monotonic() - t0, 2)
                    ledger.record_usage("simular", {"box": box, "duration_sec": dur, "est_credits": round((dur / 3600.0) * cph, 3), "rc": 124})
                    return RunResult(
                        rc=124,
                        lane_id=lane["id"],
                        provider="simular",
                        instance=box,
                        duration_sec=dur,
                        stdout=text_out if req.capture_output else "",
                        reason="command timed out",
                    )
                rc = 0 if sentinel_rc is None else sentinel_rc
                if not req.capture_output and text_out:
                    sys.stdout.write(text_out)
                    sys.stdout.flush()

                pull_warn = ""
                specs = sync.parse_pull_specs(req.pull_specs)
                if specs:
                    pack_cmd = sync.build_pull_pack_cmd(remote_dir, specs, base64_output=True)
                    try:
                        ok_p, p_res = _mcp_call(key, "shell", {"box": box, "command": pack_cmd, "timeout_s": 120}, timeout=140)
                        if ok_p and isinstance(p_res, dict):
                            b64_text = "\n".join(c.get("text", "") for c in p_res.get("content", []) if isinstance(c, dict))
                            sync.unpack_pull_base64(b64_text, req.workdir, specs)
                        elif not ok_p:
                            pull_warn = f"boxlane: artifact pull failed: {p_res}"
                            if not req.capture_output:
                                sys.stderr.write(pull_warn + "\n")
                                sys.stderr.flush()
                    except Exception as pull_exc:
                        pull_warn = f"boxlane: artifact pull failed: {pull_exc}"
                        if not req.capture_output:
                            sys.stderr.write(pull_warn + "\n")
                            sys.stderr.flush()
                dur = round(time.monotonic() - t0, 2)
                ledger.record_usage("simular", {"box": box, "duration_sec": dur, "est_credits": round((dur / 3600.0) * cph, 3), "rc": rc})
                health.record(f"simular:{lane['id']}:{box}", True)
                return RunResult(
                    rc=rc,
                    lane_id=lane["id"],
                    provider="simular",
                    instance=box,
                    duration_sec=dur,
                    stdout=text_out if req.capture_output else "",
                    stderr=pull_warn if req.capture_output else "",
                    reason=pull_warn,
                )
        except Exception as exc:
            health.record(f"simular:{lane['id']}:{box}", False, str(exc))
            return RunResult(EXIT_INFRA_UNAVAILABLE, lane["id"], "simular", box, round(time.monotonic() - t0, 2), infra_error=True, reason=str(exc))
        finally:
            lease.release()
            if woke:
                self._hibernate_if_idle(lane, box)

    def pause(self, lane: dict[str, Any], *, instance: str | None = None, only_idle: bool = False) -> tuple[bool, str]:
        key = self._api_key(lane)
        if not key:
            return False, "API key missing"
        box = instance or self.instances(lane)[0]
        if only_idle:
            with slots.lifecycle_lock(f"simular-{lane['id']}-{box}", timeout=10.0) as locked:
                if not locked:
                    return False, f"Skipped busy Simular Box `{box}` (lifecycle lock held)"
                info = slots.inspect_instance_slots(
                    lane["id"],
                    box,
                    job_slots=int(lane.get("job_slots", 2)),
                    browser_slots=int(lane.get("browser_slots", 1)),
                )
                if info["any_busy"]:
                    return False, f"Skipped busy Simular Box `{box}`"
                ok, res = _mcp_call(key, "box_hibernate", {"box": box}, timeout=30)
                return ok, f"Hibernated Simular Box `{box}`" if ok else str(res)
        ok, res = _mcp_call(key, "box_hibernate", {"box": box}, timeout=30)
        return ok, f"Hibernated Simular Box `{box}`" if ok else str(res)

    def prune(self, lane: dict[str, Any], *, prune_all: bool = False, instance: str | None = None) -> tuple[bool, str]:
        key = self._api_key(lane)
        if not key:
            return False, "API key missing"
        box = instance or self.instances(lane)[0]
        cmd = "rm -rf /workspace/offload/* && mkdir -p /workspace/offload" if prune_all else "find /workspace/offload -mindepth 1 -maxdepth 1 -mtime +2 -exec rm -rf {} +"
        try:
            ok, res = _mcp_call(key, "shell", {"box": box, "command": cmd, "timeout_s": 60}, timeout=75)
            return ok, f"Pruned /workspace/offload on `{box}`" if ok else str(res)
        finally:
            self._hibernate_if_idle(lane, box)

    def test_connection(self, lane: dict[str, Any]) -> tuple[bool, str]:
        key = self._api_key(lane)
        if not key:
            return False, "SIMULAR_BOX_API_KEY not configured"
        box = self.instances(lane)[0]
        ok, res = _mcp_call(key, "box_status", {"box": box}, timeout=20)
        return ok, f"Simular Box `{box}` reachable" if ok else str(res)
