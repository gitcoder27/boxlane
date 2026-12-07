"""Standalone Boxlane Control Plane HTTP server & REST/SSE API (zero external deps)."""
from __future__ import annotations

import concurrent.futures
import hmac
import importlib.util
import json
import mimetypes
import os
import pathlib
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from boxlane import __version__, config, gate, health, ledger, paths, platform as bl_platform, router, slots
from boxlane.demo import DemoSandbox
from boxlane.providers import get_driver, list_catalog
from boxlane.providers.base import RunRequest
from boxlane.security import delete_credentials, redact, safe_key, save_credentials

WEB_DIR = pathlib.Path(__file__).resolve().parent / "web"
MAX_BODY_BYTES = 1 << 20
AUTH_COOKIE_NAME = "boxlane_session"

# Track live streaming playground subprocesses for instant cancellation
_LIVE_RUNS: dict[str, dict[str, Any]] = {}
_LIVE_RUNS_LOCK = threading.Lock()


def is_loopback_host(host: str) -> bool:
    h = (host or "").strip().lower()
    return h in ("127.0.0.1", "localhost", "::1", "[::1]")


def _discover_ssh_config() -> dict[str, Any]:
    """Parse ~/.ssh/config Host aliases and list standard SSH key files (paths only, never reads keys)."""
    ssh_dir = paths.home_dir() / ".ssh"
    hosts: list[dict[str, Any]] = []
    keys: list[str] = []
    if ssh_dir.is_dir():
        for name in ("id_ed25519", "id_rsa", "id_ecdsa"):
            if (ssh_dir / name).is_file():
                keys.append(f"~/.ssh/{name}")
        cfg_file = ssh_dir / "config"
        if cfg_file.is_file():
            try:
                cur: dict[str, Any] | None = None
                for raw_line in cfg_file.read_text(encoding="utf-8", errors="replace").splitlines():
                    line = raw_line.split("#", 1)[0].strip()
                    if not line:
                        continue
                    parts = line.split(None, 1)
                    if len(parts) < 2:
                        continue
                    k, v = parts[0].lower(), parts[1].strip()
                    if k == "host":
                        alias = v.split()[0]
                        if "*" in alias or "?" in alias:
                            cur = None
                            continue
                        cur = {"alias": alias, "host": alias, "user": "", "port": 22, "identity_file": ""}
                        hosts.append(cur)
                    elif cur is not None:
                        if k == "hostname":
                            cur["host"] = v
                        elif k == "user":
                            cur["user"] = v
                        elif k == "port" and v.isdigit():
                            cur["port"] = int(v)
                        elif k == "identityfile":
                            cur["identity_file"] = v
            except OSError:
                pass
    return {"hosts": hosts[:20], "keys": keys}


def collect_preflight() -> dict[str, Any]:
    """Inspect local CLI tools, Python SDK extras, env credentials, and SSH configs."""
    tools = {
        "ssh": bool(bl_platform.find_executable("ssh")),
        "rsync": bool(bl_platform.find_executable("rsync")),
        "git": bool(bl_platform.find_executable("git")),
        "gh": bool(bl_platform.find_executable("gh")),
        "freestyle": bool(bl_platform.find_executable("freestyle")),
        "instabox": bool(bl_platform.find_executable("instabox")),
        "modal_cli": bool(bl_platform.find_executable("modal")),
    }
    sdks = {
        "modal": importlib.util.find_spec("modal") is not None,
        "e2b": importlib.util.find_spec("e2b") is not None,
        "daytona": importlib.util.find_spec("daytona") is not None,
    }
    modal_toml = (paths.home_dir() / ".modal.toml").is_file()
    ssh_info = _discover_ssh_config()

    providers: dict[str, dict[str, Any]] = {
        "ssh": {
            "ready": tools["ssh"],
            "status": "CLI ready" if tools["ssh"] else "ssh binary missing",
            "install_cmd": "",
            "detected_hint": f"{len(ssh_info['hosts'])} SSH config host(s) found" if ssh_info["hosts"] else "",
        },
        "modal": {
            "ready": sdks["modal"],
            "status": "SDK ready" if sdks["modal"] else "Needs modal SDK",
            "install_cmd": 'pip install "boxlane[modal]"',
            "detected_hint": "~/.modal.toml detected" if modal_toml else ("MODAL_TOKEN_ID in env" if os.environ.get("MODAL_TOKEN_ID") else ""),
        },
        "e2b": {
            "ready": sdks["e2b"],
            "status": "SDK ready" if sdks["e2b"] else "Needs e2b SDK",
            "install_cmd": 'pip install "boxlane[e2b]"',
            "detected_hint": "E2B_API_KEY in env" if os.environ.get("E2B_API_KEY") else "",
        },
        "daytona": {
            "ready": sdks["daytona"],
            "status": "SDK ready" if sdks["daytona"] else "Needs daytona SDK",
            "install_cmd": 'pip install "boxlane[daytona]"',
            "detected_hint": "DAYTONA_API_KEY in env" if os.environ.get("DAYTONA_API_KEY") else "",
        },
        "freestyle": {
            "ready": tools["freestyle"],
            "status": "CLI ready" if tools["freestyle"] else "Needs freestyle CLI",
            "install_cmd": "npm i -g freestyle-sandboxes",
            "detected_hint": "FREESTYLE_API_KEY in env" if os.environ.get("FREESTYLE_API_KEY") else "",
        },
        "instabox": {
            "ready": tools["instabox"],
            "status": "CLI ready" if tools["instabox"] else "Needs instabox CLI",
            "install_cmd": "npm i -g instabox",
            "detected_hint": "CLI installed" if tools["instabox"] else "",
        },
        "codespaces": {
            "ready": tools["gh"],
            "status": "gh CLI ready" if tools["gh"] else "Needs GitHub CLI",
            "install_cmd": "brew install gh  # or apt install gh",
            "detected_hint": "GH_TOKEN in env" if os.environ.get("GH_TOKEN") else "",
        },
        "simular": {
            "ready": True,
            "status": "Built-in MCP client",
            "install_cmd": "",
            "detected_hint": "SIMULAR_BOX_API_KEY in env" if os.environ.get("SIMULAR_BOX_API_KEY") else "",
        },
        "altare": {
            "ready": tools["ssh"],
            "status": "SSH ready" if tools["ssh"] else "ssh binary missing",
            "install_cmd": "",
            "detected_hint": "",
        },
        "local": {
            "ready": True,
            "status": "Built-in",
            "install_cmd": "",
            "detected_hint": "Always available",
        },
    }

    return {
        "version": __version__,
        "python": sys.version.split()[0],
        "config_path": str(paths.routing_config_path()),
        "config_exists": paths.routing_config_path().is_file(),
        "events_path": str(paths.events_log_path()),
        "lock_dir": str(paths.lock_dir()),
        "cwd": str(pathlib.Path.cwd()),
        "tools": tools,
        "sdks": sdks,
        "ssh": ssh_info,
        "providers": providers,
    }


class BoxlaneAPIHandler(BaseHTTPRequestHandler):
    server_version = f"Boxlane/{__version__}"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        if getattr(self.server, "quiet", False):
            return
        sys.stderr.write(f"[boxlane-ui] {self.address_string()} - {fmt % args}\n")

    @property
    def _demo(self) -> DemoSandbox | None:
        return getattr(self.server, "demo_sandbox", None)

    @property
    def _auth_token(self) -> str | None:
        return getattr(self.server, "auth_token", None)

    @property
    def _read_only(self) -> bool:
        return bool(getattr(self.server, "read_only", False))

    def _is_authenticated(self) -> bool:
        tok = self._auth_token
        if not tok:
            return True
        auth_hdr = self.headers.get("Authorization") or ""
        if auth_hdr.startswith("Bearer "):
            candidate = auth_hdr[7:].strip()
            if hmac.compare_digest(candidate, tok):
                return True
        raw_cookie = self.headers.get("Cookie") or ""
        if raw_cookie:
            jar = SimpleCookie()
            try:
                jar.load(raw_cookie)
                morsel = jar.get(AUTH_COOKIE_NAME)
                if morsel and hmac.compare_digest(morsel.value, tok):
                    return True
            except Exception:
                pass
        return False

    def _require_auth(self) -> bool:
        if self._is_authenticated():
            return True
        self._send_error_json(401, "authentication required")
        return False

    def _require_writable(self) -> bool:
        if self._read_only:
            self._send_error_json(403, "read-only mode is enabled")
            return False
        return True

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data:; connect-src 'self';",
        )

    def _send_json(self, payload: Any, status: int = 200, extra_headers: dict[str, str] | None = None) -> None:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self._send_security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json({"ok": False, "error": redact(message, max_len=300)}, status=status)

    def _read_json_body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_error_json(400, "invalid Content-Length")
            return None
        if length > MAX_BODY_BYTES:
            self._send_error_json(413, "request body too large")
            return None
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_error_json(400, "invalid JSON payload")
            return None
        if not isinstance(parsed, dict):
            self._send_error_json(400, "JSON body must be an object")
            return None
        return parsed

    def _require_csrf(self) -> bool:
        if self.headers.get("X-Boxlane-CSRF") != "1":
            self._send_error_json(403, "missing X-Boxlane-CSRF: 1 header")
            return False
        return True

    def _serve_static(self, rel_path: str) -> None:
        clean = rel_path.lstrip("/") or "index.html"
        web_root = WEB_DIR.resolve()
        target = (web_root / clean).resolve()
        if not target.is_relative_to(web_root) or not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        ctype, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".woff2":
            ctype = "font/woff2"
        elif target.suffix == ".svg":
            ctype = "image/svg+xml"
        elif target.suffix in (".js", ".mjs"):
            ctype = "application/javascript"
        is_text = bool(ctype and (ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml")))
        data = target.read_bytes()
        self.send_response(200)
        self._send_security_headers()
        content_type = f"{ctype}; charset=utf-8" if is_text else (ctype or "application/octet-stream")
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "public, max-age=86400" if target.suffix == ".woff2" else "no-cache")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle_sse_stream(self) -> None:
        self.send_response(200)
        self._send_security_headers()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        last_sig = ""
        ticks = 0
        try:
            while ticks < 240:
                snap = self._demo.fleet_snapshot() if self._demo else router.fleet_snapshot()
                sig_obj = dict(snap)
                sig_obj.pop("ts", None)
                sig = json.dumps(sig_obj, separators=(",", ":"), sort_keys=True)
                if sig != last_sig or ticks == 0:
                    payload = f"event: fleet\ndata: {json.dumps(snap, separators=(',', ':'))}\n\n"
                    self.wfile.write(payload.encode("utf-8"))
                    self.wfile.flush()
                    last_sig = sig
                elif ticks % 10 == 0:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                ticks += 1
                time.sleep(1.5)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _handle_stream_run(self, body: dict[str, Any]) -> None:
        cmd = str(body.get("cmd") or "").strip()
        if not cmd:
            self._send_error_json(400, "cmd is required")
            return
        run_id = str(body.get("run_id") or uuid.uuid4().hex[:12])
        is_browser = bool(body.get("browser", False))
        uses_docker = bool(body.get("docker", False))
        timeout_sec = max(5, min(1800, int(body.get("timeout_sec", 120))))
        pin_lane = (str(body.get("lane") or "").strip()) or None
        no_sync = bool(body.get("no_sync", False))
        install_mode = str(body.get("install_mode") or ("never" if no_sync else "auto"))
        if install_mode not in ("auto", "always", "never"):
            install_mode = "auto"
        extra_env = [str(x) for x in (body.get("env") or []) if isinstance(x, str) and "=" in x]
        pull_specs = [str(x) for x in (body.get("pull") or []) if isinstance(x, str) and x.strip()]

        self.send_response(200)
        self._send_security_headers()
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        def emit(obj: dict[str, Any]) -> None:
            try:
                line = json.dumps(obj, separators=(",", ":")) + "\n"
                self.wfile.write(line.encode("utf-8"))
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        if self._demo:
            emit({"type": "start", "run_id": run_id})
            emit({"type": "phase", "phase": "routing", "label": "Selecting priority lane..."})
            time.sleep(0.18)
            res = self._demo.run_simulated(cmd, pin_lane=pin_lane, is_browser=is_browser, uses_docker=uses_docker, timeout_sec=timeout_sec)
            emit({"type": "meta", "lane_id": res["lane_id"], "provider": res["provider"], "instance": res["instance"], "skipped": res["skipped"]})
            emit({"type": "phase", "phase": "syncing", "label": "Syncing workspace delta (skipped)" if no_sync else "Syncing workspace delta..."})
            time.sleep(0.15)
            emit({"type": "phase", "phase": "executing", "label": f"Executing on {res['lane_id']}..."})
            for ln in res["stdout"].splitlines(keepends=True):
                emit({"type": "chunk", "stream": "stdout", "text": ln})
                time.sleep(0.06)
            emit({"type": "phase", "phase": "done", "label": "Completed"})
            emit({
                "type": "done", "ok": res["ok"], "rc": res["rc"], "lane_id": res["lane_id"],
                "provider": res["provider"], "instance": res["instance"], "duration_sec": res["duration_sec"],
                "skipped": res["skipped"], "reason": res["reason"],
            })
            return

        workdir_str = str(body.get("cwd") or "").strip()
        workdir = pathlib.Path(workdir_str).expanduser().resolve() if workdir_str else pathlib.Path.cwd().resolve()
        if not workdir.is_dir():
            emit({"type": "error", "message": f"directory not found: {workdir}"})
            return

        emit({"type": "start", "run_id": run_id})
        emit({"type": "phase", "phase": "routing", "label": "Evaluating lane cascade..."})
        cfg = config.load_config()
        det_b, det_d = router.detect_flags(cmd, is_browser, uses_docker)
        sim = router.simulate_route(
            cfg["lanes"],
            is_browser=det_b,
            uses_docker=det_d,
            timeout_sec=timeout_sec,
            cwd=str(workdir),
            pin_lane=pin_lane,
            non_blocking=False,
        )
        emit({
            "type": "meta",
            "lane_id": sim["selected_lane"],
            "provider": sim["provider"],
            "instance": sim["instance"],
            "skipped": sim["skipped"],
        })

        # Stream local lane execution line-by-line with live cancel support
        if sim["selected_lane"] and sim["provider"] == "local":
            lane = config.get_lane(sim["selected_lane"])
            if lane:
                t0 = time.monotonic()
                started = time.time()
                emit({"type": "phase", "phase": "executing", "label": f"Running on {lane['id']}..."})
                env = os.environ.copy()
                for kv in extra_env:
                    k, v = kv.split("=", 1)
                    env[k] = v
                argv = bl_platform.low_priority_prefix(nice_level=10 if det_b else 15, idle_io=True) + ["bash", "-lc", cmd]
                proc = subprocess.Popen(
                    argv,
                    cwd=str(workdir),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    bufsize=1,
                    start_new_session=True,
                )
                with _LIVE_RUNS_LOCK:
                    _LIVE_RUNS[run_id] = {"proc": proc, "cancelled": False}
                lock_out = threading.Lock()

                def pump(pipe: Any, stream_name: str) -> None:
                    if not pipe:
                        return
                    try:
                        for chunk in iter(pipe.readline, ""):
                            with lock_out:
                                emit({"type": "chunk", "stream": stream_name, "text": redact(chunk, max_len=4000)})
                    finally:
                        try:
                            pipe.close()
                        except Exception:
                            pass

                t_out = threading.Thread(target=pump, args=(proc.stdout, "stdout"), daemon=True)
                t_err = threading.Thread(target=pump, args=(proc.stderr, "stderr"), daemon=True)
                t_out.start()
                t_err.start()
                try:
                    rc = int(proc.wait(timeout=timeout_sec))
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except OSError:
                        pass
                    rc = 124
                    emit({"type": "chunk", "stream": "stderr", "text": f"\n[boxlane] command timed out after {timeout_sec}s\n"})
                finally:
                    t_out.join(timeout=2.0)
                    t_err.join(timeout=2.0)
                    with _LIVE_RUNS_LOCK:
                        entry = _LIVE_RUNS.pop(run_id, {})
                dur = round(time.monotonic() - t0, 2)
                cancelled = bool(entry.get("cancelled"))
                ledger.record_event(
                    lane_id=lane["id"],
                    provider="local",
                    instance="host",
                    cmd=cmd,
                    cwd=str(workdir),
                    rc=rc,
                    started_epoch=started,
                    ended_epoch=time.time(),
                    is_browser=det_b,
                    stage_idx=sim["selected_stage"],
                    wait_sec=0.0,
                    skipped=sim["skipped"],
                    source="ui-playground",
                    pinned=bool(pin_lane),
                )
                emit({"type": "phase", "phase": "done", "label": "Cancelled" if cancelled else "Completed"})
                emit({
                    "type": "done",
                    "ok": rc == 0 and not cancelled,
                    "rc": rc,
                    "lane_id": lane["id"],
                    "provider": "local",
                    "instance": "host",
                    "duration_sec": dur,
                    "skipped": sim["skipped"],
                    "reason": "cancelled by user" if cancelled else "",
                })
                return

        # Remote lanes: dispatch through router with phase announcements
        if not no_sync:
            emit({"type": "phase", "phase": "syncing", "label": "Syncing workspace files..."})
        emit({"type": "phase", "phase": "executing", "label": f"Executing on {sim['selected_lane'] or 'fleet'}..."})
        req = RunRequest(
            cmd=cmd,
            workdir=workdir,
            is_browser=is_browser,
            uses_docker=uses_docker,
            timeout_sec=timeout_sec,
            install_mode=install_mode,
            extra_env=extra_env,
            pull_specs=pull_specs,
            no_sync=no_sync,
            capture_output=True,
        )
        res = router.dispatch(
            req,
            pin_lane=pin_lane,
            allow_local_fallback=bool(body.get("allow_local_fallback", True)),
            source="ui-playground",
            verbose=False,
        )
        if res.stdout:
            emit({"type": "chunk", "stream": "stdout", "text": redact(res.stdout, max_len=24000)})
        if res.stderr:
            emit({"type": "chunk", "stream": "stderr", "text": redact(res.stderr, max_len=12000)})
        emit({"type": "phase", "phase": "done", "label": "Completed"})
        emit({
            "type": "done",
            "ok": res.rc == 0,
            "rc": res.rc,
            "lane_id": res.lane_id,
            "provider": res.provider,
            "instance": res.instance,
            "duration_sec": res.duration_sec,
            "skipped": sim["skipped"],
            "reason": redact(res.reason, max_len=300),
        })

    # ---------- GET ----------
    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            self._send_json({
                "ok": True,
                "version": __version__,
                "demo": self._demo is not None,
                "read_only": self._read_only,
                "auth_required": bool(self._auth_token),
                "authenticated": self._is_authenticated(),
            })
            return

        if path in ("/", "/index.html"):
            self._serve_static("index.html")
            return
        if path == "/favicon.ico":
            self.send_response(204)
            self._send_security_headers()
            self.send_header("Connection", "close")
            self.end_headers()
            return
        if path.startswith("/static/"):
            self._serve_static(path[len("/static/") :])
            return

        if path.startswith("/api/"):
            if not self._require_auth():
                return

        if path == "/api/stream":
            self._handle_sse_stream()
            return

        if path == "/api/fleet":
            snap = self._demo.fleet_snapshot() if self._demo else router.fleet_snapshot()
            snap["read_only"] = self._read_only
            snap["demo"] = self._demo is not None
            self._send_json(snap)
            return

        if path == "/api/catalog":
            self._send_json({"providers": list_catalog()})
            return

        if path == "/api/preflight":
            if self._demo:
                self._send_json({
                    "version": __version__,
                    "python": sys.version.split()[0],
                    "config_path": "~/.config/boxlane/routing.json",
                    "config_exists": True,
                    "events_path": "~/.local/state/boxlane/events.jsonl",
                    "lock_dir": "~/.local/state/boxlane/locks",
                    "cwd": "/workspace/demo-repo",
                    "tools": {"ssh": True, "rsync": True, "git": True, "gh": True, "freestyle": True, "instabox": True, "modal_cli": True},
                    "sdks": {"modal": True, "e2b": True, "daytona": True},
                    "ssh": {"hosts": [{"alias": "hetzner-ax42", "host": "build.acme.dev", "user": "runner", "port": 22, "identity_file": "~/.ssh/id_ed25519"}], "keys": ["~/.ssh/id_ed25519"]},
                    "providers": {c["kind"]: {"ready": True, "status": "Demo ready", "install_cmd": "", "detected_hint": ""} for c in list_catalog()},
                })
                return
            self._send_json(collect_preflight())
            return

        if path == "/api/route/simulate":
            is_b = qs.get("browser", ["0"])[0] in ("1", "true", "yes")
            is_d = qs.get("docker", ["0"])[0] in ("1", "true", "yes")
            cmd = (qs.get("cmd", [""])[0] or "").strip()
            if cmd:
                det_b, det_d = router.detect_flags(cmd, is_b, is_d)
                is_b, is_d = det_b, det_d
            try:
                timeout_sec = max(5, min(7200, int(qs.get("timeout", ["300"])[0])))
            except ValueError:
                timeout_sec = 300
            pin_lane = (qs.get("lane", [""])[0] or "").strip() or None
            if self._demo:
                res = self._demo.simulate(is_browser=is_b, uses_docker=is_d, timeout_sec=timeout_sec, pin_lane=pin_lane)
            else:
                lanes = config.load_config()["lanes"]
                res = router.simulate_route(lanes, is_browser=is_b, uses_docker=is_d, timeout_sec=timeout_sec, pin_lane=pin_lane, non_blocking=True)
            res["is_browser"] = is_b
            res["uses_docker"] = is_d
            res["timeout_sec"] = timeout_sec
            self._send_json(res)
            return

        if path == "/api/config/export":
            if self._demo:
                self._send_json({"version": 1, "settings": self._demo.settings, "lanes": [{k: v for k, v in l.items() if not k.startswith("_")} for l in self._demo.lanes]})
                return
            self._send_json(config.sanitized_export())
            return

        if path == "/api/history":
            try:
                range_sec = float(qs.get("range", ["21600"])[0])
                limit = int(qs.get("limit", ["120"])[0])
            except ValueError:
                self._send_error_json(400, "invalid range or limit")
                return
            provider = (qs.get("provider", [""])[0] or "").strip() or None
            lane_id = (qs.get("lane", [""])[0] or "").strip() or None
            status = (qs.get("status", [""])[0] or "").strip() or None
            workload = (qs.get("workload", [""])[0] or "").strip() or None
            source = (qs.get("source", [""])[0] or "").strip() or None
            q = (qs.get("q", [""])[0] or "").strip() or None
            if self._demo:
                data = self._demo.history_summary(
                    range_sec=range_sec, provider=provider, lane_id=lane_id,
                    status=status, workload=workload, source=source, q=q, limit=limit,
                )
            else:
                data = ledger.summarize_history(
                    range_sec=range_sec, provider=provider, lane_id=lane_id,
                    status=status, workload=workload, source=source, q=q, limit=limit,
                )
            self._send_json(data)
            return

        if path == "/api/hooks":
            if self._demo:
                self._send_json({
                    "harnesses": self._demo.hooks,
                    "guides": gate.ecosystem_guides(),
                    "settings": self._demo.settings,
                })
                return
            cfg = config.load_config()
            self._send_json({
                "harnesses": gate.detect_harnesses(),
                "guides": gate.ecosystem_guides(),
                "settings": cfg["settings"],
            })
            return

        if path == "/api/hooks/diff":
            hid = (qs.get("harness", [""])[0] or "").strip().lower()
            diff = gate.preview_hook_diff(hid)
            if not diff:
                self._send_error_json(404, f"unknown harness `{hid}`")
                return
            self._send_json(diff)
            return

        if path == "/api/hooks/preview":
            cmd = (qs.get("cmd", [""])[0] or "").strip()
            explained = gate.explain_rewrite(cmd)
            if explained["mode"] == "offload":
                if self._demo:
                    pred = self._demo.simulate(is_browser=explained["is_browser"], uses_docker=explained["uses_docker"], timeout_sec=300)
                else:
                    pred = router.simulate_route(
                        config.load_config()["lanes"],
                        is_browser=explained["is_browser"],
                        uses_docker=explained["uses_docker"],
                        timeout_sec=300,
                        non_blocking=True,
                    )
                explained["predicted_route"] = pred
            else:
                explained["predicted_route"] = None
            self._send_json(explained)
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    # ---------- POST ----------
    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if not self._require_csrf():
            return

        body = self._read_json_body()
        if body is None:
            return

        # Auth login/logout endpoints (available before auth check)
        if path == "/api/auth/login":
            tok = self._auth_token
            if not tok:
                self._send_json({"ok": True, "authenticated": True})
                return
            candidate = str(body.get("token") or "").strip()
            if hmac.compare_digest(candidate, tok):
                cookie = f"{AUTH_COOKIE_NAME}={tok}; HttpOnly; SameSite=Strict; Path=/"
                self._send_json({"ok": True, "authenticated": True}, extra_headers={"Set-Cookie": cookie})
                return
            self._send_error_json(401, "invalid access token")
            return

        if path == "/api/auth/logout":
            cookie = f"{AUTH_COOKIE_NAME}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
            self._send_json({"ok": True, "authenticated": False}, extra_headers={"Set-Cookie": cookie})
            return

        if not self._require_auth():
            return
        if not self._require_writable():
            return

        if path == "/api/lanes/test-draft":
            provider = str(body.get("provider") or "").strip().lower()
            drv = get_driver(provider)
            if not drv:
                self._send_error_json(400, f"unknown provider `{provider}`")
                return
            if self._demo:
                time.sleep(0.25)
                self._send_json({"ok": True, "latency_ms": 64, "message": f"Demo connection verified for {drv.meta.name}"})
                return
            lane = dict(drv.meta.default_lane)
            lane_cfg = body.get("config") if isinstance(body.get("config"), dict) else {}
            for k, v in lane_cfg.items():
                if v is not None:
                    lane[k] = v
            lane["provider"] = provider
            lane["id"] = f"__draft_{uuid.uuid4().hex[:8]}"
            creds = body.get("credentials") if isinstance(body.get("credentials"), dict) else {}
            clean_creds = {k: v for k, v in creds.items() if v not in (None, "")}
            for non_sec in ("host", "user", "port", "identity_file", "config_dir"):
                if non_sec in clean_creds:
                    val = clean_creds[non_sec]
                    lane[non_sec] = int(val) if non_sec == "port" and str(val).isdigit() else val
            cred_key = f"{provider}-{lane['id']}"
            t0 = time.monotonic()
            try:
                if clean_creds:
                    save_credentials(cred_key, clean_creds)
                ok, msg = drv.test_connection(lane)
            finally:
                if clean_creds:
                    delete_credentials(cred_key)
            lat_ms = int(round((time.monotonic() - t0) * 1000))
            self._send_json({"ok": ok, "latency_ms": lat_ms, "message": redact(msg, max_len=300)}, status=200 if ok else 400)
            return

        if path == "/api/lanes":
            provider = str(body.get("provider") or "").strip().lower()
            drv = get_driver(provider)
            if not drv:
                self._send_error_json(400, f"unknown provider `{provider}`")
                return
            lane = dict(drv.meta.default_lane)
            lane_cfg = body.get("config") if isinstance(body.get("config"), dict) else body
            for k, v in lane_cfg.items():
                if k in ("credentials", "auth", "position", "config", "create_only"):
                    continue
                if v is not None:
                    lane[k] = v
            lane["provider"] = provider
            for list_field in ("vms", "sandboxes"):
                if isinstance(lane.get(list_field), str):
                    lane[list_field] = [x.strip() for x in lane[list_field].split(",") if x.strip()]

            if self._demo:
                lid = safe_key(str(lane.get("id") or provider))
                lane["id"] = lid
                existing_idx = next((i for i, x in enumerate(self._demo.lanes) if x["id"] == lid), None)
                if existing_idx is not None:
                    if body.get("create_only"):
                        self._send_error_json(409, f"lane `{lid}` already exists; choose a unique ID or edit the existing lane")
                        return
                    self._demo.lanes[existing_idx] = {**self._demo.lanes[existing_idx], **lane}
                else:
                    pos = body.get("position")
                    if pos is not None:
                        self._demo.lanes.insert(max(0, min(len(self._demo.lanes), int(pos))), lane)
                    else:
                        loc_i = next((i for i, x in enumerate(self._demo.lanes) if x["provider"] == "local"), len(self._demo.lanes))
                        self._demo.lanes.insert(loc_i, lane)
                self._send_json({"ok": True, "lane": lane}, status=201)
                return

            lid = safe_key(str(lane.get("id") or provider))
            lane["id"] = lid
            if body.get("create_only") and config.get_lane(lid) is not None:
                self._send_error_json(409, f"lane `{lid}` already exists; choose a unique ID or edit the existing lane")
                return

            creds = body.get("credentials") if isinstance(body.get("credentials"), dict) else {}
            clean_creds = {k: v for k, v in creds.items() if v not in (None, "")}
            for non_sec in ("host", "user", "port", "identity_file", "config_dir"):
                if non_sec in clean_creds:
                    val = clean_creds[non_sec]
                    lane[non_sec] = int(val) if non_sec == "port" and str(val).isdigit() else val

            saved = config.upsert_lane(lane, position=body.get("position"))
            if clean_creds:
                save_credentials(f"{provider}-{saved['id']}", clean_creds)

            self._send_json({"ok": True, "lane": saved}, status=201)
            return

        if path == "/api/lanes/reorder":
            ids = body.get("ids")
            if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
                self._send_error_json(400, "`ids` must be a list of lane IDs")
                return
            if self._demo:
                by_id = {l["id"]: l for l in self._demo.lanes}
                new_ord = [by_id[i] for i in ids if i in by_id] + [l for l in self._demo.lanes if l["id"] not in set(ids)]
                self._demo.lanes = new_ord
                self._send_json({"ok": True, "lanes": [l["id"] for l in new_ord]})
                return
            lanes = config.reorder_lanes(ids)
            self._send_json({"ok": True, "lanes": [l["id"] for l in lanes]})
            return

        if path == "/api/hooks/toggle":
            hid = str(body.get("harness") or "").strip().lower()
            enable = bool(body.get("enable", True))
            if self._demo:
                found = next((h for h in self._demo.hooks if h["id"] == hid), None)
                if not found:
                    self._send_error_json(400, f"Unknown harness `{hid}`")
                    return
                found["installed"] = enable
                self._send_json({"ok": True, "message": f"{'Installed' if enable else 'Removed'} demo hook for {found['name']}", "harnesses": self._demo.hooks})
                return
            ok, msg = gate.install_hook(hid) if enable else gate.uninstall_hook(hid)
            self._send_json({"ok": ok, "message": msg, "harnesses": gate.detect_harnesses()}, status=200 if ok else 400)
            return

        if path == "/api/run/stream":
            self._handle_stream_run(body)
            return

        if path == "/api/run/cancel":
            run_id = str(body.get("run_id") or "").strip()
            with _LIVE_RUNS_LOCK:
                entry = _LIVE_RUNS.get(run_id)
                if entry:
                    entry["cancelled"] = True
                    proc = entry.get("proc")
                    if proc and proc.poll() is None:
                        try:
                            os.killpg(proc.pid, signal.SIGTERM)
                        except OSError:
                            try:
                                proc.terminate()
                            except OSError:
                                pass
                    self._send_json({"ok": True, "message": f"Cancelled run {run_id}"})
                    return
            self._send_json({"ok": False, "message": "No active cancellable run with that ID"}, status=404)
            return

        if path == "/api/run":
            cmd = str(body.get("cmd") or "").strip()
            if not cmd:
                self._send_error_json(400, "cmd is required")
                return
            if self._demo:
                res = self._demo.run_simulated(
                    cmd,
                    pin_lane=(str(body.get("lane") or "").strip()) or None,
                    is_browser=bool(body.get("browser", False)),
                    uses_docker=bool(body.get("docker", False)),
                    timeout_sec=max(5, min(1800, int(body.get("timeout_sec", 60)))),
                )
                self._send_json(res)
                return
            workdir_str = str(body.get("cwd") or "").strip()
            workdir = pathlib.Path(workdir_str).expanduser().resolve() if workdir_str else pathlib.Path.cwd().resolve()
            if not workdir.is_dir():
                self._send_error_json(400, f"directory not found: {workdir}")
                return
            extra_env = [str(x) for x in (body.get("env") or []) if isinstance(x, str) and "=" in x]
            pull_specs = [str(x) for x in (body.get("pull") or []) if isinstance(x, str) and x.strip()]
            req = RunRequest(
                cmd=cmd,
                workdir=workdir,
                is_browser=bool(body.get("browser", False)),
                uses_docker=bool(body.get("docker", False)),
                timeout_sec=max(5, min(1800, int(body.get("timeout_sec", 120)))),
                install_mode=str(body.get("install_mode") or ("never" if body.get("no_sync") else "auto")),
                extra_env=extra_env,
                pull_specs=pull_specs,
                no_sync=bool(body.get("no_sync", False)),
                capture_output=True,
            )
            pin_lane = (str(body.get("lane") or "").strip()) or None
            res = router.dispatch(
                req,
                pin_lane=pin_lane,
                allow_local_fallback=bool(body.get("allow_local_fallback", True)),
                source="ui-playground",
                verbose=False,
            )
            self._send_json({
                "ok": res.rc == 0,
                "rc": res.rc,
                "lane_id": res.lane_id,
                "provider": res.provider,
                "instance": res.instance,
                "duration_sec": res.duration_sec,
                "stdout": redact(res.stdout, max_len=16000),
                "stderr": redact(res.stderr, max_len=8000),
                "reason": redact(res.reason, max_len=300),
            })
            return

        if path == "/api/action":
            action = str(body.get("action") or "").strip().lower()
            lane_id = str(body.get("lane_id") or "").strip()

            if action == "test_all":
                if self._demo:
                    results = [
                        {"lane_id": l["id"], "provider": l["provider"], "ok": bool(l.get("enabled", True)), "latency_ms": l.get("_latency_ms", 55), "message": "Demo link healthy" if l.get("enabled", True) else "Disabled"}
                        for l in self._demo.lanes
                    ]
                    self._send_json({"ok": True, "results": results, "message": f"Tested {len(results)} lanes"})
                    return
                lanes = [l for l in config.load_config()["lanes"] if l.get("enabled", True)]

                def _probe(l: dict[str, Any]) -> dict[str, Any]:
                    drv = get_driver(l["provider"])
                    t0 = time.monotonic()
                    if not drv:
                        return {"lane_id": l["id"], "provider": l["provider"], "ok": False, "latency_ms": 0, "message": "unknown driver"}
                    ok_t, msg_t = drv.test_connection(l)
                    return {
                        "lane_id": l["id"],
                        "provider": l["provider"],
                        "ok": ok_t,
                        "latency_ms": int(round((time.monotonic() - t0) * 1000)),
                        "message": redact(msg_t, max_len=200),
                    }

                results = []
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, max(1, len(lanes)))) as pool:
                    results = list(pool.map(_probe, lanes))
                passed = sum(1 for r in results if r["ok"])
                self._send_json({"ok": True, "results": results, "message": f"Tested {len(results)} enabled lanes ({passed} healthy)"})
                return

            if action == "pause_all":
                if self._demo:
                    self._send_json({"ok": True, "message": "Paused all idle demo cloud VMs ($0 idle)"})
                    return
                paused = []
                for l in config.load_config()["lanes"]:
                    drv = get_driver(l["provider"])
                    if drv and drv.meta.supports_pause and l.get("enabled", True):
                        ok_cfg, _ = drv.is_configured(l)
                        if not ok_cfg:
                            continue
                        ok_p, _ = drv.pause(l)
                        if ok_p:
                            paused.append(l["id"])
                self._send_json({"ok": True, "paused": paused, "message": f"Paused {len(paused)} cloud lane(s)" if paused else "No active cloud lanes needed pausing"})
                return

            if action == "reset_health":
                if self._demo:
                    self._send_json({"ok": True, "message": "Cleared demo circuit breakers"})
                    return
                if lane_id:
                    lane = config.get_lane(lane_id)
                    if lane:
                        health.reset(f"{lane['provider']}:{lane_id}")
                        drv = get_driver(lane["provider"])
                        if drv:
                            for inst in drv.instances(lane):
                                health.reset(f"{lane['provider']}:{lane_id}:{inst}")
                    msg = f"Cleared circuit breaker for `{lane_id}`"
                else:
                    health.reset(None)
                    msg = "Cleared all circuit breakers"
                self._send_json({"ok": True, "message": msg})
                return

            if action == "kill_slot":
                slot_id = str(body.get("slot_id") or "").strip()
                if self._demo:
                    if slot_id:
                        self._demo.killed_demo_slots.add(slot_id)
                    self._send_json({"ok": True, "message": "Stopped simulated demo job"})
                    return
                ok, msg = slots.kill_slot_job(slot_id)
                self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
                return

            if self._demo:
                self._send_json({"ok": True, "latency_ms": 58, "message": f"Demo `{action}` succeeded on `{lane_id}`"})
                return

            lane = config.get_lane(lane_id)
            if not lane:
                self._send_error_json(404, f"lane `{lane_id}` not found")
                return
            drv = get_driver(lane["provider"])
            if not drv:
                self._send_error_json(400, f"unknown provider `{lane['provider']}`")
                return

            t0 = time.monotonic()
            if action == "test":
                ok, msg = drv.test_connection(lane)
            elif action == "provision":
                ok, msg = drv.provision(lane)
            elif action == "pause":
                ok, msg = drv.pause(lane, instance=body.get("instance"))
            elif action == "prune":
                ok, msg = drv.prune(lane, prune_all=bool(body.get("all", False)), instance=body.get("instance"))
            else:
                self._send_error_json(400, f"unknown action `{action}`")
                return
            lat_ms = int(round((time.monotonic() - t0) * 1000))
            self._send_json({"ok": ok, "latency_ms": lat_ms, "message": redact(msg, max_len=400)}, status=200 if ok else 400)
            return

        self._send_error_json(404, f"unknown endpoint {path}")

    # ---------- PATCH ----------
    def do_PATCH(self) -> None:
        if not self._require_csrf():
            return
        if not self._require_auth():
            return
        if not self._require_writable():
            return

        parsed = urllib.parse.urlparse(self.path)
        body = self._read_json_body()
        if body is None:
            return

        if parsed.path == "/api/settings":
            if self._demo:
                self._demo.settings.update(body)
                self._send_json({"ok": True, "settings": self._demo.settings})
                return
            updated_settings = config.update_settings(body)
            self._send_json({"ok": True, "settings": updated_settings})
            return

        if not parsed.path.startswith("/api/lanes/"):
            self._send_error_json(404, "not found")
            return
        lane_id = urllib.parse.unquote(parsed.path[len("/api/lanes/") :]).strip("/")

        if self._demo:
            lane = next((l for l in self._demo.lanes if l["id"] == lane_id), None)
            if not lane:
                self._send_error_json(404, f"lane `{lane_id}` not found")
                return
            for k, v in body.items():
                if k not in ("credentials", "id"):
                    lane[k] = v
            self._send_json({"ok": True, "lane": lane})
            return

        existing = config.get_lane(lane_id)
        if not existing:
            self._send_error_json(404, f"lane `{lane_id}` not found")
            return

        patch = {k: v for k, v in body.items() if k not in ("credentials", "id")}
        for list_field in ("vms", "sandboxes"):
            if isinstance(patch.get(list_field), str):
                patch[list_field] = [x.strip() for x in patch[list_field].split(",") if x.strip()]

        creds = body.get("credentials") if isinstance(body.get("credentials"), dict) else {}
        clean_creds = {k: v for k, v in creds.items() if v not in (None, "")}
        for non_sec in ("host", "user", "port", "identity_file", "config_dir"):
            if non_sec in clean_creds:
                val = clean_creds[non_sec]
                patch[non_sec] = int(val) if non_sec == "port" and str(val).isdigit() else val

        # Keep Modal's max_slots_per_profile synced with job_slots
        if existing.get("provider") == "modal" and "job_slots" in patch:
            patch["max_slots_per_profile"] = int(patch["job_slots"])
            patch["browser_slots"] = int(patch["job_slots"])

        updated = config.update_lane(lane_id, patch)
        if clean_creds:
            save_credentials(f"{existing['provider']}-{lane_id}", clean_creds)
        self._send_json({"ok": True, "lane": updated})

    # ---------- DELETE ----------
    def do_DELETE(self) -> None:
        if not self._require_csrf():
            return
        if not self._require_auth():
            return
        if not self._require_writable():
            return
        parsed = urllib.parse.urlparse(self.path)
        if not parsed.path.startswith("/api/lanes/"):
            self._send_error_json(404, "not found")
            return
        lane_id = urllib.parse.unquote(parsed.path[len("/api/lanes/") :]).strip("/")

        if self._demo:
            before = len(self._demo.lanes)
            self._demo.lanes = [l for l in self._demo.lanes if l["id"] != lane_id]
            if len(self._demo.lanes) == before:
                self._send_error_json(404, f"lane `{lane_id}` not found")
                return
            self._send_json({"ok": True, "deleted": lane_id})
            return

        existing = config.get_lane(lane_id)
        if not existing:
            self._send_error_json(404, f"lane `{lane_id}` not found")
            return
        delete_credentials(f"{existing['provider']}-{lane_id}")
        config.delete_lane(lane_id)
        self._send_json({"ok": True, "deleted": lane_id})


def create_server(
    host: str = "127.0.0.1",
    port: int = 8795,
    quiet: bool = False,
    *,
    auth_token: str | None = None,
    demo: bool = False,
    read_only: bool = False,
) -> ThreadingHTTPServer:
    eff_token = (auth_token if auth_token is not None else os.environ.get("BOXLANE_AUTH_TOKEN") or "").strip() or None
    if not is_loopback_host(host) and not eff_token and not demo:
        raise ValueError(
            f"Refusing to bind Boxlane UI to non-loopback host `{host}` without --auth-token (or BOXLANE_AUTH_TOKEN) or --demo."
        )
    srv = ThreadingHTTPServer((host, port), BoxlaneAPIHandler)
    srv.daemon_threads = True
    srv.quiet = quiet  # type: ignore[attr-defined]
    srv.auth_token = eff_token  # type: ignore[attr-defined]
    srv.read_only = bool(read_only)  # type: ignore[attr-defined]
    srv.demo_sandbox = DemoSandbox() if demo else None  # type: ignore[attr-defined]
    return srv


def serve(
    host: str = "127.0.0.1",
    port: int = 8795,
    *,
    auth_token: str | None = None,
    demo: bool = False,
    read_only: bool = False,
) -> None:
    srv = create_server(host=host, port=port, auth_token=auth_token, demo=demo, read_only=read_only)
    mode_tag = " [DEMO SANDBOX]" if demo else (" [READ-ONLY]" if read_only else "")
    auth_tag = " [AUTH ENABLED]" if getattr(srv, "auth_token", None) else ""
    sys.stderr.write(f"Boxlane Control Plane v{__version__}{mode_tag}{auth_tag} listening on http://{host}:{port}\n")
    sys.stderr.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
