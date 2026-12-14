"""Standalone Boxlane Control Plane HTTP server & REST/SSE API (zero external deps)."""
from __future__ import annotations

import concurrent.futures
import hmac
import importlib.util
import inspect
import json
import math
import mimetypes
import os
import pathlib
import re
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from boxlane import __version__, config, diagnostics, gate, health, ledger, paths, platform as bl_platform, router, slots
from boxlane.demo import DemoSandbox
from boxlane.providers import get_driver, list_catalog
from boxlane.providers.base import RunRequest
from boxlane.providers.local import WORKER_CAP_ENV
from boxlane.security import delete_credentials, load_credentials, redact, safe_key, save_credentials

WEB_DIR = pathlib.Path(__file__).resolve().parent / "web"
MAX_BODY_BYTES = 1 << 20
AUTH_COOKIE_NAME = "boxlane_session"
_MIN_STREAM_TIMEOUT_SEC = 5
_KILL_GRACE_SEC = 1.0

# Track live streaming playground runs for instant cancellation
_LIVE_RUNS: dict[str, dict[str, Any]] = {}
_LIVE_RUNS_LOCK = threading.Lock()


class FleetCache:
    """Short-TTL thread-safe fleet snapshot cache with single-flight coalescing."""

    def __init__(self, ttl_sec: float = 1.0) -> None:
        self.ttl_sec = max(0.0, float(ttl_sec))
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._snap: dict[str, Any] | None = None
        self._expires_at: float = 0.0
        self._gen: int = 0
        self._computing: bool = False

    def get(self, producer: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        while True:
            with self._cond:
                now = time.monotonic()
                if self._snap is not None and now < self._expires_at:
                    return dict(self._snap)
                if self._computing:
                    self._cond.wait(timeout=5.0)
                    continue
                self._computing = True
                start_gen = self._gen

            try:
                snap = producer()
            except BaseException:
                with self._cond:
                    self._computing = False
                    self._cond.notify_all()
                raise

            with self._cond:
                self._computing = False
                if self._gen == start_gen:
                    self._snap = snap
                    self._expires_at = time.monotonic() + self.ttl_sec
                self._cond.notify_all()
                return dict(snap)

    def invalidate(self) -> None:
        with self._cond:
            self._gen += 1
            self._snap = None
            self._expires_at = 0.0
            self._cond.notify_all()


class BoxlaneHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with shared FleetCache and cooperative SSE shutdown event."""

    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: type[BaseHTTPRequestHandler],
        *,
        fleet_cache_ttl: float = 1.0,
    ) -> None:
        super().__init__(server_address, RequestHandlerClass)
        self.shutdown_event = threading.Event()
        self.fleet_cache = FleetCache(ttl_sec=fleet_cache_ttl)

    def shutdown(self) -> None:
        self.shutdown_event.set()
        super().shutdown()

    def server_close(self) -> None:
        self.shutdown_event.set()
        super().server_close()


def _escalate_kill(proc: subprocess.Popen[Any], grace_sec: float = _KILL_GRACE_SEC) -> None:
    """Wait briefly after SIGTERM and escalate to SIGKILL if the process group is still alive."""
    try:
        proc.wait(timeout=grace_sec)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


def _terminate_process_group(proc: subprocess.Popen[Any], grace_sec: float = _KILL_GRACE_SEC) -> None:
    """Send SIGTERM to a subprocess group, escalating to SIGKILL after `grace_sec`."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        try:
            proc.terminate()
        except OSError:
            pass
    _escalate_kill(proc, grace_sec=grace_sec)


def is_loopback_host(host: str) -> bool:
    h = (host or "").strip().lower()
    return h in ("127.0.0.1", "localhost", "::1", "[::1]")


def _parse_int(
    val: Any,
    default: int | None = None,
    *,
    min_val: int | None = None,
    max_val: int | None = None,
    field_name: str = "value",
) -> int:
    """Strictly parse an integer field, rejecting booleans, non-finite/fractional floats, and invalid strings."""
    if val is None:
        if default is not None:
            return default
        raise ValueError(f"invalid {field_name}")
    if isinstance(val, bool):
        raise ValueError(f"invalid {field_name}")
    if isinstance(val, int):
        num = val
    elif isinstance(val, float):
        if not math.isfinite(val) or not val.is_integer():
            raise ValueError(f"invalid {field_name}")
        num = int(val)
    elif isinstance(val, str):
        s = val.strip()
        if not s:
            raise ValueError(f"invalid {field_name}")
        try:
            num = int(s)
        except ValueError:
            raise ValueError(f"invalid {field_name}") from None
    else:
        raise ValueError(f"invalid {field_name}")
    if min_val is not None and num < min_val:
        raise ValueError(f"invalid {field_name}: must be >= {min_val}")
    if max_val is not None and num > max_val:
        raise ValueError(f"invalid {field_name}: must be <= {max_val}")
    return num


def _parse_positive_float(
    val: Any,
    default: float | None = None,
    *,
    field_name: str = "value",
) -> float:
    """Strictly parse a positive finite float, rejecting booleans, NaN/Inf, <= 0, and invalid strings."""
    if val is None:
        if default is not None:
            return default
        raise ValueError(f"invalid {field_name}")
    if isinstance(val, bool):
        raise ValueError(f"invalid {field_name}")
    if isinstance(val, (int, float)):
        num = float(val)
    elif isinstance(val, str):
        s = val.strip()
        if not s:
            raise ValueError(f"invalid {field_name}")
        try:
            num = float(s)
        except ValueError:
            raise ValueError(f"invalid {field_name}") from None
    else:
        raise ValueError(f"invalid {field_name}")
    if not math.isfinite(num) or num <= 0:
        raise ValueError(f"invalid {field_name}")
    return num


def _parse_nonneg_float(
    val: Any,
    default: float | None = None,
    *,
    field_name: str = "value",
) -> float:
    """Strictly parse a non-negative finite float, rejecting booleans, NaN/Inf, negatives, and invalid strings."""
    if val is None:
        if default is not None:
            return default
        raise ValueError(f"invalid {field_name}")
    if isinstance(val, bool):
        raise ValueError(f"invalid {field_name}")
    if isinstance(val, (int, float)):
        num = float(val)
    elif isinstance(val, str):
        s = val.strip()
        if not s:
            raise ValueError(f"invalid {field_name}")
        try:
            num = float(s)
        except ValueError:
            raise ValueError(f"invalid {field_name}") from None
    else:
        raise ValueError(f"invalid {field_name}")
    if not math.isfinite(num) or num < 0:
        raise ValueError(f"invalid {field_name}")
    return num


_LANE_INT_FIELDS: tuple[tuple[str, int, int], ...] = (
    ("max_timeout_sec", 5, 86400),
    ("job_slots", 1, 64),
    ("browser_slots", 0, 64),
    ("max_slots_per_profile", 1, 64),
    ("port", 1, 65535),
)

_LANE_FLOAT_FIELDS: tuple[str, ...] = (
    "local_budget_usd",
    "local_budget_usd_per_profile",
    "monthly_vcpu_hrs_cap",
    "monthly_gib_hrs_cap",
    "docker_reserve_vcpu_hrs",
    "monthly_core_hrs_cap",
    "local_budget_credits",
    "credit_limit",
    "credit_reserve",
    "credits_per_hour",
    "min_runway_min",
    "spillover_max_load",
    "min_free_ram_gib",
)


def _validate_lane_numeric_fields(body: dict[str, Any], *, partial: bool = False) -> dict[str, Any]:
    """Validate all core integer and provider float fields in a lane POST/PATCH payload."""
    src = body.get("config") if (not partial and isinstance(body.get("config"), dict)) else body
    validated: dict[str, Any] = {}
    for field, lo, hi in _LANE_INT_FIELDS:
        if field in src:
            validated[field] = _parse_int(src[field], None, min_val=lo, max_val=hi, field_name=field)
    for field in _LANE_FLOAT_FIELDS:
        if field in src:
            validated[field] = _parse_nonneg_float(src[field], None, field_name=field)
    creds = body.get("credentials") if isinstance(body.get("credentials"), dict) else None
    if creds is not None and "port" in creds and creds["port"] not in (None, ""):
        validated["port"] = _parse_int(creds["port"], None, min_val=1, max_val=65535, field_name="port")
    return validated


def _redact_diagnostics(report: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of `diagnostics.collect_diagnostics()` with secret-bearing strings redacted."""
    out = dict(report)
    out["warnings"] = [redact(str(w), max_len=300) for w in (report.get("warnings") or [])]
    creds = report.get("credentials")
    if isinstance(creds, dict):
        creds_copy = dict(creds)
        creds_copy["warnings"] = [redact(str(w), max_len=300) for w in (creds.get("warnings") or [])]
        out["credentials"] = creds_copy
    breakers: list[dict[str, Any]] = []
    for tb in report.get("tripped_breakers") or []:
        if isinstance(tb, dict):
            tb_copy = dict(tb)
            tb_copy["reason"] = redact(str(tb_copy.get("reason") or ""), max_len=300)
            tb_copy["reset_hint"] = redact(str(tb_copy.get("reset_hint") or ""), max_len=300)
            breakers.append(tb_copy)
    out["tripped_breakers"] = breakers
    lanes_out: list[dict[str, Any]] = []
    for lane_item in report.get("lanes") or []:
        if isinstance(lane_item, dict):
            l_copy = dict(lane_item)
            l_copy["ready_reason"] = redact(str(l_copy.get("ready_reason") or ""), max_len=300)
            l_copy["config_reason"] = redact(str(l_copy.get("config_reason") or ""), max_len=300)
            lanes_out.append(l_copy)
    out["lanes"] = lanes_out
    hooks_out: list[dict[str, Any]] = []
    for h_item in report.get("hooks") or []:
        if isinstance(h_item, dict):
            h_copy = dict(h_item)
            h_copy["json_error"] = redact(str(h_copy.get("json_error") or ""), max_len=300)
            hooks_out.append(h_copy)
    out["hooks"] = hooks_out
    return out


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

    def _get_fleet_snapshot(self) -> dict[str, Any]:
        producer = self._demo.fleet_snapshot if self._demo else router.fleet_snapshot
        cache: FleetCache | None = getattr(self.server, "fleet_cache", None)
        snap = cache.get(producer) if cache is not None else dict(producer())
        snap["read_only"] = self._read_only
        snap["demo"] = self._demo is not None
        return snap

    def _invalidate_fleet_cache(self) -> None:
        cache: FleetCache | None = getattr(self.server, "fleet_cache", None)
        if cache is not None:
            cache.invalidate()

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

    def _is_https_request(self) -> bool:
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        return proto == "https"

    def _is_client_disconnected(self) -> bool:
        sock = getattr(self, "connection", None)
        if sock is None:
            return False
        try:
            fd = sock.fileno()
            if fd < 0:
                return True
            readable, _, _ = select.select([sock], [], [], 0.0)
            if not readable:
                return False
            data = sock.recv(1, socket.MSG_PEEK)
            return data == b""
        except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
            return True
        except TypeError:
            return False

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

    def _drain_small_body(self) -> None:
        if getattr(self, "_body_consumed", False):
            return
        self._body_consumed = True
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return
        if 0 < length <= 65536:
            try:
                self.rfile.read(length)
            except OSError:
                pass

    def _send_error_json(self, status: int, message: str) -> None:
        self._drain_small_body()
        self._send_json({"ok": False, "error": redact(message, max_len=300)}, status=status)

    def _read_json_body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_error_json(400, "invalid Content-Length")
            return None
        if length > MAX_BODY_BYTES:
            self._body_consumed = True
            self._send_error_json(413, "request body too large")
            return None
        raw = self.rfile.read(length) if length > 0 else b"{}"
        self._body_consumed = True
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

        shutdown_event: threading.Event | None = getattr(self.server, "shutdown_event", None)
        last_sig = ""
        ticks = 0
        try:
            while ticks < 240 and not (shutdown_event is not None and shutdown_event.is_set()):
                snap = self._get_fleet_snapshot()
                sig_obj = dict(snap)
                sig_obj.pop("ts", None)
                sig_obj.pop("catalog", None)
                sig = json.dumps(sig_obj, separators=(",", ":"), sort_keys=True)
                if sig != last_sig or ticks == 0:
                    frame = dict(snap)
                    if ticks > 0:
                        frame.pop("catalog", None)
                    payload = f"event: fleet\ndata: {json.dumps(frame, separators=(',', ':'))}\n\n"
                    self.wfile.write(payload.encode("utf-8"))
                    self.wfile.flush()
                    last_sig = sig
                elif ticks % 10 == 0:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                ticks += 1
                if shutdown_event is not None:
                    if shutdown_event.wait(1.5):
                        break
                else:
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
        try:
            if "timeout_sec" in body:
                timeout_sec = _parse_int(
                    body["timeout_sec"],
                    None,
                    min_val=_MIN_STREAM_TIMEOUT_SEC,
                    max_val=1800,
                    field_name="timeout_sec",
                )
            else:
                timeout_sec = max(_MIN_STREAM_TIMEOUT_SEC, 120)
        except ValueError as exc:
            self._send_error_json(400, str(exc))
            return
        pin_lane = (str(body.get("lane") or "").strip()) or None
        allow_local_fallback = bool(body.get("allow_local_fallback", True))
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

        emit_lock = threading.Lock()
        cancel_event = threading.Event()
        disconnect_triggered = threading.Event()

        def _trigger_disconnect_cancel() -> None:
            cancel_event.set()
            if disconnect_triggered.is_set():
                return
            disconnect_triggered.set()
            cancel_cb = None
            with _LIVE_RUNS_LOCK:
                entry = _LIVE_RUNS.get(run_id)
                if entry is not None:
                    entry["cancelled"] = True
                    cancel_cb = entry.get("cancel")
            if callable(cancel_cb):
                try:
                    cancel_cb()
                except Exception:
                    pass

        def emit(obj: dict[str, Any]) -> None:
            try:
                line = json.dumps(obj, separators=(",", ":")) + "\n"
                with emit_lock:
                    self.wfile.write(line.encode("utf-8"))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                _trigger_disconnect_cancel()

        with _LIVE_RUNS_LOCK:
            _LIVE_RUNS[run_id] = {
                "kind": "demo" if self._demo else "pending",
                "cancel_event": cancel_event,
                "cancelled": False,
            }

        try:
            if self._demo:
                emit({"type": "start", "run_id": run_id})
                emit({"type": "phase", "phase": "routing", "label": "Selecting priority lane..."})
                if cancel_event.wait(0.18):
                    emit({"type": "phase", "phase": "done", "label": "Cancelled"})
                    emit({
                        "type": "done", "ok": False, "rc": 130, "lane_id": "none",
                        "provider": "none", "instance": "none", "duration_sec": 0.0,
                        "skipped": [], "reason": "cancelled by user",
                    })
                    return
                res = self._demo.run_simulated(
                    cmd,
                    pin_lane=pin_lane,
                    is_browser=is_browser,
                    uses_docker=uses_docker,
                    timeout_sec=timeout_sec,
                    allow_local=allow_local_fallback,
                )
                emit({
                    "type": "meta",
                    "lane_id": None if res["provider"] == "none" else res["lane_id"],
                    "provider": None if res["provider"] == "none" else res["provider"],
                    "instance": None if res["provider"] == "none" else res["instance"],
                    "skipped": res["skipped"],
                })
                if res["provider"] not in ("none", "local"):
                    emit({"type": "phase", "phase": "syncing", "label": "Syncing workspace delta (skipped)" if no_sync else "Syncing workspace delta..."})
                    if cancel_event.wait(0.15):
                        emit({"type": "phase", "phase": "done", "label": "Cancelled"})
                        emit({
                            "type": "done", "ok": False, "rc": 130, "lane_id": res["lane_id"],
                            "provider": res["provider"], "instance": res["instance"], "duration_sec": res["duration_sec"],
                            "skipped": res["skipped"], "reason": "cancelled by user",
                        })
                        return
                emit({"type": "phase", "phase": "executing", "label": f"Executing on {res['lane_id']}..."})
                for ln in res["stdout"].splitlines(keepends=True):
                    if cancel_event.is_set():
                        emit({"type": "phase", "phase": "done", "label": "Cancelled"})
                        emit({
                            "type": "done", "ok": False, "rc": 130, "lane_id": res["lane_id"],
                            "provider": res["provider"], "instance": res["instance"], "duration_sec": res["duration_sec"],
                            "skipped": res["skipped"], "reason": "cancelled by user",
                        })
                        return
                    emit({"type": "chunk", "stream": "stdout", "text": ln})
                    cancel_event.wait(0.06)
                for ln in (res.get("stderr") or "").splitlines(keepends=True):
                    if cancel_event.is_set():
                        emit({"type": "phase", "phase": "done", "label": "Cancelled"})
                        emit({
                            "type": "done", "ok": False, "rc": 130, "lane_id": res["lane_id"],
                            "provider": res["provider"], "instance": res["instance"], "duration_sec": res["duration_sec"],
                            "skipped": res["skipped"], "reason": "cancelled by user",
                        })
                        return
                    emit({"type": "chunk", "stream": "stderr", "text": ln})
                emit({"type": "phase", "phase": "done", "label": "Completed" if res["ok"] else "Failed"})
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
                allow_local=allow_local_fallback,
                non_blocking=False,
            )
            emit({
                "type": "meta",
                "lane_id": sim["selected_lane"],
                "provider": sim["provider"],
                "instance": sim["instance"],
                "skipped": sim["skipped"],
            })

            if cancel_event.is_set():
                emit({"type": "phase", "phase": "done", "label": "Cancelled"})
                emit({
                    "type": "done",
                    "ok": False,
                    "rc": 130,
                    "lane_id": sim["selected_lane"] or "none",
                    "provider": sim["provider"] or "none",
                    "instance": sim["instance"] or "none",
                    "duration_sec": 0.0,
                    "skipped": sim["skipped"],
                    "reason": "cancelled by user",
                })
                return

            # Stream local lane execution line-by-line with real slot lease, worker caps, and live cancel support
            if (
                sim["selected_lane"]
                and sim["provider"] == "local"
                and (allow_local_fallback or pin_lane == sim["selected_lane"])
            ):
                lane = config.get_lane(sim["selected_lane"])
                if lane:
                    slots.set_dispatch_context(source="ui-playground", skipped=sim["skipped"])
                    try:
                        lease = slots.try_acquire_slot(
                            lane_id=lane["id"],
                            provider="local",
                            instance="host",
                            is_browser=det_b,
                            job_slots=int(lane.get("job_slots", 2)),
                            browser_slots=int(lane.get("browser_slots", 1)),
                            exclusive_browser=False,
                            cwd=str(workdir),
                            cmd=cmd,
                            prevent_same_cwd=False,
                        )
                    finally:
                        slots.clear_dispatch_context()

                    if lease is not None:
                        self._invalidate_fleet_cache()
                        t0 = time.monotonic()
                        started = time.time()
                        with lease:
                            if cancel_event.is_set():
                                emit({"type": "phase", "phase": "done", "label": "Cancelled"})
                                emit({
                                    "type": "done",
                                    "ok": False,
                                    "rc": 130,
                                    "lane_id": lane["id"],
                                    "provider": "local",
                                    "instance": "host",
                                    "duration_sec": round(time.monotonic() - t0, 2),
                                    "skipped": sim["skipped"],
                                    "reason": "cancelled by user",
                                })
                                return
                            emit({"type": "phase", "phase": "executing", "label": f"Running on {lane['id']}..."})
                            env = os.environ.copy()
                            for k, v in WORKER_CAP_ENV.items():
                                env.setdefault(k, v)
                            for kv in extra_env:
                                k, v = kv.split("=", 1)
                                env[k] = v
                            env["BOXLANE_LOCAL_SLOT"] = f"{'browser' if det_b else 'job'}:{lease.slot_num}"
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

                            local_cancel_once = threading.Event()

                            def _cancel_local() -> None:
                                cancel_event.set()
                                if local_cancel_once.is_set():
                                    return
                                local_cancel_once.set()
                                if proc.poll() is None:
                                    try:
                                        os.killpg(proc.pid, signal.SIGTERM)
                                    except OSError:
                                        try:
                                            proc.terminate()
                                        except OSError:
                                            pass
                                    threading.Thread(target=_escalate_kill, args=(proc, _KILL_GRACE_SEC), daemon=True).start()

                            with _LIVE_RUNS_LOCK:
                                entry = _LIVE_RUNS.get(run_id)
                                already_cancelled = bool(entry and entry.get("cancelled")) or cancel_event.is_set()
                                if entry is not None:
                                    entry.update({
                                        "kind": "local",
                                        "proc": proc,
                                        "lane_id": lane["id"],
                                        "provider": "local",
                                        "instance": "host",
                                        "slot_id": f"{lane['id']}:host:{'browser' if det_b else 'job'}:{lease.slot_num}",
                                        "cancel": _cancel_local,
                                    })
                            if already_cancelled:
                                _cancel_local()

                            def pump(pipe: Any, stream_name: str) -> None:
                                if not pipe:
                                    return
                                try:
                                    for chunk in iter(pipe.readline, ""):
                                        emit({"type": "chunk", "stream": stream_name, "text": redact(chunk, max_len=4000, strip=False)})
                                finally:
                                    try:
                                        pipe.close()
                                    except Exception:
                                        pass

                            t_out = threading.Thread(target=pump, args=(proc.stdout, "stdout"), daemon=True)
                            t_err = threading.Thread(target=pump, args=(proc.stderr, "stderr"), daemon=True)
                            t_out.start()
                            t_err.start()
                            deadline = time.monotonic() + timeout_sec
                            timed_out = False
                            rc = 130
                            try:
                                while True:
                                    rem = deadline - time.monotonic()
                                    if rem <= 0:
                                        timed_out = True
                                        break
                                    if self._is_client_disconnected():
                                        _trigger_disconnect_cancel()
                                    try:
                                        rc = int(proc.wait(timeout=min(0.2, rem)))
                                        break
                                    except subprocess.TimeoutExpired:
                                        continue
                                if timed_out:
                                    _terminate_process_group(proc, grace_sec=_KILL_GRACE_SEC)
                                    rc = 124
                                    emit({"type": "chunk", "stream": "stderr", "text": f"\n[boxlane] command timed out after {timeout_sec}s\n"})
                            finally:
                                if proc.poll() is None:
                                    _terminate_process_group(proc, grace_sec=_KILL_GRACE_SEC)
                                t_out.join(timeout=2.0)
                                t_err.join(timeout=2.0)

                        dur = round(time.monotonic() - t0, 2)
                        with _LIVE_RUNS_LOCK:
                            cancelled = bool((_LIVE_RUNS.get(run_id) or {}).get("cancelled")) or cancel_event.is_set()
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

            # Remote lanes (or failover when local slot is busy): dispatch through router with cancel support
            if not no_sync and sim["selected_lane"] and sim["provider"] != "local":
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
            t0 = time.monotonic()
            done_event = threading.Event()
            wake_event = threading.Event()
            dispatch_state: dict[str, Any] = {"res": None, "err": None}

            def _run_remote() -> None:
                try:
                    dispatch_kwargs: dict[str, Any] = {
                        "pin_lane": pin_lane,
                        "allow_local_fallback": allow_local_fallback,
                        "source": "ui-playground",
                        "verbose": False,
                    }
                    try:
                        sig = inspect.signature(router.dispatch)
                        if "cancel_event" in sig.parameters or any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                        ):
                            dispatch_kwargs["cancel_event"] = cancel_event
                    except (TypeError, ValueError):
                        pass
                    dispatch_state["res"] = router.dispatch(req, **dispatch_kwargs)
                except Exception as exc:
                    dispatch_state["err"] = exc
                finally:
                    done_event.set()
                    wake_event.set()

            worker = threading.Thread(target=_run_remote, daemon=True)

            def _cancel_remote() -> None:
                cancel_event.set()
                wake_event.set()

            with _LIVE_RUNS_LOCK:
                entry = _LIVE_RUNS.get(run_id)
                already_cancelled = bool(entry and entry.get("cancelled")) or cancel_event.is_set()
                if entry is not None:
                    entry.update({
                        "kind": "remote",
                        "thread": worker,
                        "lane_id": sim["selected_lane"],
                        "provider": sim["provider"],
                        "instance": sim["instance"],
                        "cancel": _cancel_remote,
                    })

            if already_cancelled:
                emit({"type": "phase", "phase": "done", "label": "Cancelled"})
                emit({
                    "type": "done",
                    "ok": False,
                    "rc": 130,
                    "lane_id": sim["selected_lane"] or "none",
                    "provider": sim["provider"] or "none",
                    "instance": sim["instance"] or "none",
                    "duration_sec": 0.0,
                    "skipped": sim["skipped"],
                    "reason": "cancelled by user",
                })
                return

            worker.start()
            while not wake_event.wait(timeout=0.2):
                if self._is_client_disconnected():
                    _trigger_disconnect_cancel()
                    break
            if cancel_event.is_set() and not done_event.is_set():
                done_event.wait(timeout=0.25)

            with _LIVE_RUNS_LOCK:
                cancelled = bool((_LIVE_RUNS.get(run_id) or {}).get("cancelled")) or cancel_event.is_set()
            res = dispatch_state["res"]
            err = dispatch_state["err"]

            if cancelled and res is None:
                dur = round(time.monotonic() - t0, 2)
                emit({"type": "phase", "phase": "done", "label": "Cancelled"})
                emit({
                    "type": "done",
                    "ok": False,
                    "rc": 130,
                    "lane_id": sim["selected_lane"] or "none",
                    "provider": sim["provider"] or "none",
                    "instance": sim["instance"] or "none",
                    "duration_sec": dur,
                    "skipped": sim["skipped"],
                    "reason": "cancelled by user",
                })
                return

            if err is not None or res is None:
                emit({"type": "error", "message": redact(str(err or "dispatch failed"), max_len=300)})
                return

            if res.stdout:
                emit({"type": "chunk", "stream": "stdout", "text": redact(res.stdout, max_len=24000, strip=False)})
            if res.stderr:
                emit({"type": "chunk", "stream": "stderr", "text": redact(res.stderr, max_len=12000, strip=False)})
            emit({"type": "phase", "phase": "done", "label": "Cancelled" if cancelled else "Completed"})
            emit({
                "type": "done",
                "ok": res.rc == 0 and not cancelled,
                "rc": 130 if (cancelled and res.rc == 0) else res.rc,
                "lane_id": res.lane_id,
                "provider": res.provider,
                "instance": res.instance,
                "duration_sec": res.duration_sec,
                "skipped": res.skipped,
                "reason": "cancelled by user" if cancelled else redact(res.reason, max_len=300),
            })
        finally:
            with _LIVE_RUNS_LOCK:
                _LIVE_RUNS.pop(run_id, None)
            self._invalidate_fleet_cache()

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
            self._send_json(self._get_fleet_snapshot())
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

        if path == "/api/doctor":
            if self._demo:
                self._send_json(self._demo.doctor_report())
                return
            self._send_json(_redact_diagnostics(diagnostics.collect_diagnostics()))
            return

        if path == "/api/route/simulate":
            is_b = qs.get("browser", ["0"])[0] in ("1", "true", "yes")
            is_d = qs.get("docker", ["0"])[0] in ("1", "true", "yes")
            raw_allow_local = (qs.get("allow_local", ["1"])[0] or "1").strip().lower()
            allow_local = raw_allow_local not in ("0", "false", "no")
            cmd = (qs.get("cmd", [""])[0] or "").strip()
            if cmd:
                det_b, det_d = router.detect_flags(cmd, is_b, is_d)
                is_b, is_d = det_b, det_d
            try:
                timeout_sec = _parse_int(
                    qs.get("timeout", [None])[0],
                    300,
                    min_val=1,
                    max_val=86400,
                    field_name="timeout",
                )
            except ValueError as exc:
                self._send_error_json(400, str(exc))
                return
            pin_lane = (qs.get("lane", [""])[0] or "").strip() or None
            if self._demo:
                res = self._demo.simulate(
                    is_browser=is_b,
                    uses_docker=is_d,
                    timeout_sec=timeout_sec,
                    pin_lane=pin_lane,
                    allow_local=allow_local,
                )
            else:
                lanes = config.load_config()["lanes"]
                res = router.simulate_route(
                    lanes,
                    is_browser=is_b,
                    uses_docker=is_d,
                    timeout_sec=timeout_sec,
                    pin_lane=pin_lane,
                    allow_local=allow_local,
                    non_blocking=True,
                )
            res["is_browser"] = is_b
            res["uses_docker"] = is_d
            res["timeout_sec"] = timeout_sec
            res["allow_local"] = allow_local
            self._send_json(res)
            return

        if path == "/api/config/export":
            if self._demo:
                self._send_json(self._demo.export_config())
                return
            self._send_json(config.sanitized_export())
            return

        if path == "/api/history":
            try:
                range_sec = _parse_positive_float(qs.get("range", [None])[0], 21600.0, field_name="range")
                limit = _parse_int(qs.get("limit", [None])[0], 120, min_val=1, max_val=1000, field_name="limit")
            except ValueError as exc:
                self._send_error_json(400, str(exc))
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
                    "harnesses": self._demo.get_hooks(),
                    "guides": gate.ecosystem_guides(boxlane_cmd="boxlane"),
                    "settings": self._demo.get_settings(),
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
            diff = self._demo.preview_hook_diff(hid) if self._demo else gate.preview_hook_diff(hid)
            if not diff:
                self._send_error_json(404, f"unknown harness `{hid}`")
                return
            self._send_json(diff)
            return

        if path == "/api/hooks/preview":
            cmd = (qs.get("cmd", [""])[0] or "").strip()
            live_cfg: dict[str, Any] | None = None
            if self._demo:
                demo_settings = self._demo.get_settings()
                explained = gate.explain_rewrite(
                    cmd,
                    custom_rules=(
                        list(demo_settings.get("custom_offload_patterns") or []),
                        list(demo_settings.get("custom_local_patterns") or []),
                    ),
                    boxlane_cmd="boxlane",
                    hooks_enabled=bool(demo_settings.get("auto_offload_hooks", True)),
                )
            else:
                live_cfg = config.load_config()
                explained = gate.explain_rewrite(
                    cmd,
                    hooks_enabled=bool((live_cfg.get("settings") or {}).get("auto_offload_hooks", True)),
                )
            if explained["mode"] == "offload":
                if self._demo:
                    pred = self._demo.simulate(is_browser=explained["is_browser"], uses_docker=explained["uses_docker"], timeout_sec=300)
                else:
                    pred = router.simulate_route(
                        (live_cfg or config.load_config())["lanes"],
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
                secure_attr = "; Secure" if self._is_https_request() else ""
                cookie = f"{AUTH_COOKIE_NAME}={tok}; HttpOnly; SameSite=Strict; Path=/{secure_attr}"
                self._send_json({"ok": True, "authenticated": True}, extra_headers={"Set-Cookie": cookie})
                return
            self._send_error_json(401, "invalid access token")
            return

        if path == "/api/auth/logout":
            secure_attr = "; Secure" if self._is_https_request() else ""
            cookie = f"{AUTH_COOKIE_NAME}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0{secure_attr}"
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
                try:
                    _validate_lane_numeric_fields(body, partial=False)
                except ValueError as exc:
                    self._send_error_json(400, str(exc))
                    return
                time.sleep(0.25)
                self._send_json({"ok": True, "latency_ms": 64, "message": f"Demo connection verified for {drv.meta.name}"})
                return
            try:
                draft_numeric = _validate_lane_numeric_fields(body, partial=False)
            except ValueError as exc:
                self._send_error_json(400, str(exc))
                return
            edit_lane_id = str(body.get("lane_id") or "").strip()
            lane = dict(drv.meta.default_lane)
            saved_creds: dict[str, Any] = {}
            if edit_lane_id:
                existing_lane = config.get_lane(edit_lane_id)
                if existing_lane and existing_lane.get("provider") == provider:
                    lane.update(existing_lane)
                if not existing_lane or existing_lane.get("provider") == provider:
                    saved_creds = load_credentials(f"{provider}-{edit_lane_id}") or load_credentials(provider)
            lane_cfg = body.get("config") if isinstance(body.get("config"), dict) else {}
            for k, v in lane_cfg.items():
                if v is not None:
                    lane[k] = v
            lane.update(draft_numeric)
            for list_field in ("vms", "sandboxes", "profiles"):
                if isinstance(lane.get(list_field), str):
                    lane[list_field] = [x.strip() for x in lane[list_field].split(",") if x.strip()]
            lane["provider"] = provider
            lane["id"] = f"__draft_{uuid.uuid4().hex[:8]}"
            creds = body.get("credentials") if isinstance(body.get("credentials"), dict) else {}
            clean_creds = {k: v for k, v in creds.items() if v not in (None, "")}
            merged_creds = {k: v for k, v in saved_creds.items() if v not in (None, "")}
            merged_creds.update(clean_creds)
            for non_sec in ("host", "user", "port", "identity_file", "config_dir"):
                if non_sec in clean_creds:
                    if non_sec == "port" and "port" in draft_numeric:
                        lane["port"] = draft_numeric["port"]
                        merged_creds["port"] = draft_numeric["port"]
                    else:
                        lane[non_sec] = clean_creds[non_sec]
                elif non_sec not in lane_cfg and non_sec in saved_creds and saved_creds[non_sec] not in (None, ""):
                    val = saved_creds[non_sec]
                    lane[non_sec] = int(val) if non_sec == "port" and str(val).isdigit() else val
            cred_key = f"{provider}-{lane['id']}"
            t0 = time.monotonic()
            saved_temp = False
            try:
                if merged_creds:
                    save_credentials(cred_key, merged_creds)
                    saved_temp = True
                ok, msg = drv.test_connection(lane)
            finally:
                if saved_temp:
                    delete_credentials(cred_key)
                    try:
                        (paths.credentials_dir() / f".{safe_key(cred_key)}.json.lock").unlink(missing_ok=True)
                    except OSError:
                        pass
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
            try:
                position: int | None = None
                if "position" in body and body["position"] is not None:
                    position = _parse_int(body["position"], None, min_val=0, max_val=1000, field_name="position")
                numeric_lane_fields = _validate_lane_numeric_fields(body, partial=False)
            except ValueError as exc:
                self._send_error_json(400, str(exc))
                return
            for k, v in lane_cfg.items():
                if k in ("credentials", "auth", "position", "config", "create_only"):
                    continue
                if v is not None:
                    lane[k] = v
            lane.update(numeric_lane_fields)
            lane["provider"] = provider
            for list_field in ("vms", "sandboxes", "profiles"):
                if isinstance(lane.get(list_field), str):
                    lane[list_field] = [x.strip() for x in lane[list_field].split(",") if x.strip()]

            creds = body.get("credentials") if isinstance(body.get("credentials"), dict) else {}
            clean_creds = {k: v for k, v in creds.items() if v not in (None, "")}
            for non_sec in ("host", "user", "port", "identity_file", "config_dir"):
                if non_sec in clean_creds:
                    if non_sec == "port" and "port" in numeric_lane_fields:
                        lane["port"] = numeric_lane_fields["port"]
                        clean_creds["port"] = numeric_lane_fields["port"]
                    else:
                        lane[non_sec] = clean_creds[non_sec]

            if self._demo:
                lid = safe_key(str(lane.get("id") or provider))
                lane["id"] = lid
                st_code, payload = self._demo.upsert_lane(
                    lane,
                    position=position,
                    create_only=bool(body.get("create_only")),
                )
                self._invalidate_fleet_cache()
                self._send_json(payload, status=st_code)
                return

            lid = safe_key(str(lane.get("id") or provider))
            lane["id"] = lid
            if body.get("create_only") and config.get_lane(lid) is not None:
                self._send_error_json(409, f"lane `{lid}` already exists; choose a unique ID or edit the existing lane")
                return

            saved = config.upsert_lane(lane, position=position)
            if clean_creds:
                save_credentials(f"{provider}-{saved['id']}", clean_creds)

            self._invalidate_fleet_cache()
            self._send_json({"ok": True, "lane": saved}, status=201)
            return

        if path == "/api/lanes/reorder":
            ids = body.get("ids")
            if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
                self._send_error_json(400, "`ids` must be a list of lane IDs")
                return
            if self._demo:
                ordered = self._demo.reorder_lanes(ids)
                self._invalidate_fleet_cache()
                self._send_json({"ok": True, "lanes": ordered})
                return
            lanes = config.reorder_lanes(ids)
            self._invalidate_fleet_cache()
            self._send_json({"ok": True, "lanes": [l["id"] for l in lanes]})
            return

        if path == "/api/hooks/toggle":
            hid = str(body.get("harness") or "").strip().lower()
            enable = bool(body.get("enable", True))
            if self._demo:
                ok_h, msg_h, hooks_list = self._demo.toggle_hook(hid, enable)
                if not ok_h:
                    self._send_error_json(400, msg_h)
                    return
                self._invalidate_fleet_cache()
                self._send_json({"ok": True, "message": msg_h, "harnesses": hooks_list})
                return
            ok, msg = gate.install_hook(hid) if enable else gate.uninstall_hook(hid)
            self._invalidate_fleet_cache()
            self._send_json({"ok": ok, "message": msg, "harnesses": gate.detect_harnesses()}, status=200 if ok else 400)
            return

        if path == "/api/run/stream":
            self._handle_stream_run(body)
            return

        if path == "/api/run/cancel":
            run_id = str(body.get("run_id") or "").strip()
            cancel_cb = None
            proc = None
            found = False
            with _LIVE_RUNS_LOCK:
                entry = _LIVE_RUNS.get(run_id)
                if entry is not None:
                    found = True
                    entry["cancelled"] = True
                    ev = entry.get("cancel_event")
                    if ev is not None:
                        ev.set()
                    cancel_cb = entry.get("cancel")
                    proc = entry.get("proc")
            if found:
                if callable(cancel_cb):
                    try:
                        cancel_cb()
                    except Exception:
                        pass
                elif proc and proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except OSError:
                        try:
                            proc.terminate()
                        except OSError:
                            pass
                    threading.Thread(target=_escalate_kill, args=(proc, _KILL_GRACE_SEC), daemon=True).start()
                self._invalidate_fleet_cache()
                self._send_json({"ok": True, "message": f"Cancelled run {run_id}"})
                return
            self._send_json({"ok": False, "message": "No active cancellable run with that ID"}, status=404)
            return

        if path == "/api/run":
            cmd = str(body.get("cmd") or "").strip()
            if not cmd:
                self._send_error_json(400, "cmd is required")
                return
            try:
                if "timeout_sec" in body:
                    run_timeout_sec = _parse_int(
                        body["timeout_sec"], None, min_val=5, max_val=1800, field_name="timeout_sec"
                    )
                else:
                    run_timeout_sec = 60 if self._demo else 120
            except ValueError as exc:
                self._send_error_json(400, str(exc))
                return
            if self._demo:
                res = self._demo.run_simulated(
                    cmd,
                    pin_lane=(str(body.get("lane") or "").strip()) or None,
                    is_browser=bool(body.get("browser", False)),
                    uses_docker=bool(body.get("docker", False)),
                    timeout_sec=run_timeout_sec,
                    allow_local=bool(body.get("allow_local_fallback", True)),
                )
                self._invalidate_fleet_cache()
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
                timeout_sec=run_timeout_sec,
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
            self._invalidate_fleet_cache()
            self._send_json({
                "ok": res.rc == 0,
                "rc": res.rc,
                "lane_id": res.lane_id,
                "provider": res.provider,
                "instance": res.instance,
                "duration_sec": res.duration_sec,
                "skipped": list(res.skipped or []),
                "stdout": redact(res.stdout, max_len=16000, strip=False),
                "stderr": redact(res.stderr, max_len=8000, strip=False),
                "reason": redact(res.reason, max_len=300),
            })
            return

        if path == "/api/action":
            action = str(body.get("action") or "").strip().lower()
            lane_id = str(body.get("lane_id") or "").strip()

            if action == "test_all":
                if self._demo:
                    results = self._demo.test_all_results()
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
                self._invalidate_fleet_cache()
                self._send_json({"ok": True, "results": results, "message": f"Tested {len(results)} enabled lanes ({passed} healthy)"})
                return

            if action == "pause_all":
                if self._demo:
                    demo_pause = self._demo.pause_all()
                    self._invalidate_fleet_cache()
                    self._send_json(demo_pause)
                    return
                paused: list[str] = []
                skipped_busy: list[str] = []
                for l in config.load_config()["lanes"]:
                    drv = get_driver(l["provider"])
                    if not (drv and drv.meta.supports_pause and l.get("enabled", True)):
                        continue
                    ok_cfg, _ = drv.is_configured(l)
                    if not ok_cfg:
                        continue
                    insts = drv.instances(l)
                    job_cap = int(l.get("job_slots", 2))
                    browser_cap = int(l.get("browser_slots", 1))
                    busy_insts: list[str] = []
                    idle_insts: list[str] = []
                    for inst in insts:
                        sinfo = slots.inspect_instance_slots(
                            l["id"],
                            inst,
                            job_slots=job_cap,
                            browser_slots=browser_cap,
                        )
                        if sinfo.get("any_busy"):
                            busy_insts.append(inst)
                        else:
                            idle_insts.append(inst)
                    if busy_insts and not idle_insts:
                        skipped_busy.append(l["id"])
                        continue
                    supports_only_idle = False
                    try:
                        sig = inspect.signature(drv.pause)
                        supports_only_idle = "only_idle" in sig.parameters or any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                        )
                    except (TypeError, ValueError):
                        supports_only_idle = False
                    if busy_insts and not supports_only_idle:
                        skipped_busy.append(l["id"])
                        continue
                    if supports_only_idle:
                        ok_p, msg_p = drv.pause(l, only_idle=True)
                    else:
                        ok_p, msg_p = drv.pause(l)
                    msg_low = str(msg_p or "").lower()
                    if ok_p:
                        paused.append(l["id"])
                    if busy_insts or "skipped busy" in msg_low:
                        if l["id"] not in skipped_busy:
                            skipped_busy.append(l["id"])
                if paused and skipped_busy:
                    msg_pause = f"Paused {len(paused)} cloud lane(s); skipped busy: {', '.join(skipped_busy)}"
                elif paused:
                    msg_pause = f"Paused {len(paused)} cloud lane(s)"
                elif skipped_busy:
                    msg_pause = f"Skipped {len(skipped_busy)} busy cloud lane(s): {', '.join(skipped_busy)}"
                else:
                    msg_pause = "No active cloud lanes needed pausing"
                self._invalidate_fleet_cache()
                self._send_json({"ok": True, "paused": paused, "skipped_busy": skipped_busy, "message": msg_pause})
                return

            if action == "reset_health":
                if self._demo:
                    if lane_id and not self._demo.has_lane(lane_id):
                        self._send_error_json(404, f"lane `{lane_id}` not found")
                        return
                    self._demo.reset_health(lane_id or None)
                    self._invalidate_fleet_cache()
                    self._send_json({
                        "ok": True,
                        "message": f"Cleared demo circuit breaker for `{lane_id}`" if lane_id else "Cleared demo circuit breakers",
                    })
                    return
                if lane_id:
                    lane = config.get_lane(lane_id)
                    if not lane:
                        self._send_error_json(404, f"lane `{lane_id}` not found")
                        return
                    health.reset(f"{lane['provider']}:{lane_id}")
                    health.reset_prefix(f"{lane['provider']}:{lane_id}:")
                    drv = get_driver(lane["provider"])
                    if drv:
                        for inst in drv.instances(lane):
                            health.reset(f"{lane['provider']}:{lane_id}:{inst}")
                    msg = f"Cleared circuit breaker for `{lane_id}`"
                else:
                    health.reset(None)
                    msg = "Cleared all circuit breakers"
                self._invalidate_fleet_cache()
                self._send_json({"ok": True, "message": msg})
                return

            if action == "kill_slot":
                slot_id = str(body.get("slot_id") or "").strip()
                if self._demo:
                    self._demo.kill_demo_slot(slot_id)
                    self._invalidate_fleet_cache()
                    self._send_json({"ok": True, "message": "Stopped simulated demo job"})
                    return
                ok, msg = slots.kill_slot_job(slot_id)
                self._invalidate_fleet_cache()
                self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
                return

            if action not in ("test", "pause", "prune", "provision"):
                self._send_error_json(400, f"unknown action `{action}`")
                return

            if self._demo:
                if not lane_id or not self._demo.has_lane(lane_id):
                    self._send_error_json(404, f"lane `{lane_id}` not found")
                    return
                self._invalidate_fleet_cache()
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
            self._invalidate_fleet_cache()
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
            settings_patch = dict(body)
            if "default_timeout_sec" in settings_patch:
                try:
                    settings_patch["default_timeout_sec"] = _parse_int(
                        settings_patch["default_timeout_sec"],
                        None,
                        min_val=30,
                        max_val=7200,
                        field_name="default_timeout_sec",
                    )
                except ValueError as exc:
                    self._send_error_json(400, str(exc))
                    return
            if self._demo:
                updated_demo = self._demo.update_settings(settings_patch)
                self._invalidate_fleet_cache()
                self._send_json({"ok": True, "settings": updated_demo})
                return
            updated_settings = config.update_settings(settings_patch)
            self._invalidate_fleet_cache()
            self._send_json({"ok": True, "settings": updated_settings})
            return

        if not parsed.path.startswith("/api/lanes/"):
            self._send_error_json(404, "not found")
            return
        lane_id = urllib.parse.unquote(parsed.path[len("/api/lanes/") :]).strip("/")

        try:
            validated_numeric = _validate_lane_numeric_fields(body, partial=True)
        except ValueError as exc:
            self._send_error_json(400, str(exc))
            return

        if self._demo:
            existing_demo = self._demo.get_lane(lane_id)
            if not existing_demo:
                self._send_error_json(404, f"lane `{lane_id}` not found")
                return
            if "provider" in body:
                req_prov = body.get("provider")
                if not isinstance(req_prov, str) or req_prov.strip().lower() != str(existing_demo.get("provider") or "").strip().lower():
                    self._send_error_json(400, "cannot change lane provider; delete and recreate the lane instead")
                    return
            demo_patch = {k: v for k, v in body.items() if k not in ("credentials", "id", "provider")}
            demo_patch.update(validated_numeric)
            creds = body.get("credentials") if isinstance(body.get("credentials"), dict) else {}
            clean_creds = {k: v for k, v in creds.items() if v not in (None, "")}
            for non_sec in ("host", "user", "port", "identity_file", "config_dir"):
                if non_sec in clean_creds:
                    if non_sec == "port" and "port" in validated_numeric:
                        demo_patch["port"] = validated_numeric["port"]
                    else:
                        demo_patch[non_sec] = clean_creds[non_sec]
            updated_lane = self._demo.update_lane(lane_id, demo_patch)
            if not updated_lane:
                self._send_error_json(404, f"lane `{lane_id}` not found")
                return
            self._invalidate_fleet_cache()
            self._send_json({"ok": True, "lane": updated_lane})
            return

        existing = config.get_lane(lane_id)
        if not existing:
            self._send_error_json(404, f"lane `{lane_id}` not found")
            return

        if "provider" in body:
            req_prov = body.get("provider")
            if not isinstance(req_prov, str) or req_prov.strip().lower() != str(existing.get("provider") or "").strip().lower():
                self._send_error_json(400, "cannot change lane provider; delete and recreate the lane instead")
                return

        patch = {k: v for k, v in body.items() if k not in ("credentials", "id", "provider")}
        patch.update(validated_numeric)
        for list_field in ("vms", "sandboxes", "profiles"):
            if isinstance(patch.get(list_field), str):
                patch[list_field] = [x.strip() for x in patch[list_field].split(",") if x.strip()]

        creds = body.get("credentials") if isinstance(body.get("credentials"), dict) else {}
        clean_creds = {k: v for k, v in creds.items() if v not in (None, "")}
        for non_sec in ("host", "user", "port", "identity_file", "config_dir"):
            if non_sec in clean_creds:
                if non_sec == "port" and "port" in validated_numeric:
                    patch["port"] = validated_numeric["port"]
                    clean_creds["port"] = validated_numeric["port"]
                else:
                    patch[non_sec] = clean_creds[non_sec]

        # Keep Modal's max_slots_per_profile synced with job_slots
        if existing.get("provider") == "modal" and "job_slots" in patch:
            patch["max_slots_per_profile"] = patch["job_slots"]
            patch["browser_slots"] = patch["job_slots"]

        updated = config.update_lane(lane_id, patch)
        if clean_creds:
            save_credentials(f"{existing['provider']}-{lane_id}", clean_creds)
        self._invalidate_fleet_cache()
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
            if not self._demo.delete_lane(lane_id):
                self._send_error_json(404, f"lane `{lane_id}` not found")
                return
            self._invalidate_fleet_cache()
            self._send_json({"ok": True, "deleted": lane_id})
            return

        existing = config.get_lane(lane_id)
        if not existing:
            self._send_error_json(404, f"lane `{lane_id}` not found")
            return
        delete_credentials(f"{existing['provider']}-{lane_id}")
        health.reset(f"{existing['provider']}:{lane_id}")
        health.reset_prefix(f"{existing['provider']}:{lane_id}:")
        config.delete_lane(lane_id)
        self._invalidate_fleet_cache()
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
    srv = BoxlaneHTTPServer((host, port), BoxlaneAPIHandler)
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
