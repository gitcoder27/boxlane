"""Standalone Boxlane Control Plane HTTP server & REST API (zero external deps)."""
from __future__ import annotations

import json
import mimetypes
import pathlib
import sys
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from boxlane import __version__, config, gate, health, ledger, router, slots
from boxlane.providers import get_driver, list_catalog
from boxlane.providers.base import RunRequest
from boxlane.security import delete_credentials, redact, save_credentials

WEB_DIR = pathlib.Path(__file__).resolve().parent / "web"
MAX_BODY_BYTES = 1 << 20


class BoxlaneAPIHandler(BaseHTTPRequestHandler):
    server_version = f"Boxlane/{__version__}"

    def log_message(self, fmt: str, *args: Any) -> None:
        if getattr(self.server, "quiet", False):
            return
        sys.stderr.write(f"[boxlane-ui] {self.address_string()} - {fmt % args}\n")

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data:; connect-src 'self';",
        )

    def _send_json(self, payload: Any, status: int = 200) -> None:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self._send_security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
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
        target = (WEB_DIR / clean).resolve()
        if not str(target).startswith(str(WEB_DIR.resolve())) or not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        ctype, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".woff2":
            ctype = "font/woff2"
        elif target.suffix == ".svg":
            ctype = "image/svg+xml"
        is_text = bool(ctype and (ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml")))
        data = target.read_bytes()
        self.send_response(200)
        self._send_security_headers()
        content_type = f"{ctype}; charset=utf-8" if is_text else (ctype or "application/octet-stream")
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "public, max-age=86400" if target.suffix == ".woff2" else "no-cache")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # ---------- GET ----------
    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            self._send_json({"ok": True, "version": __version__})
            return

        if path == "/api/fleet":
            self._send_json(router.fleet_snapshot())
            return

        if path == "/api/catalog":
            self._send_json({"providers": list_catalog()})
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
            self._send_json(ledger.summarize_history(range_sec=range_sec, provider=provider, lane_id=lane_id, limit=limit))
            return

        if path == "/api/hooks":
            self._send_json({"harnesses": gate.detect_harnesses()})
            return

        if path == "/api/hooks/preview":
            cmd = (qs.get("cmd", [""])[0] or "").strip()
            if not cmd:
                self._send_json({"action": "passthrough", "mode": None, "rewritten": cmd})
                return
            res = gate.rewrite_command(cmd)
            if not res:
                self._send_json({"action": "passthrough", "mode": None, "rewritten": cmd})
            else:
                mode, rewritten = res
                self._send_json({"action": "rewrite", "mode": mode, "rewritten": rewritten})
            return

        if path in ("/", "/index.html"):
            self._serve_static("index.html")
            return
        if path == "/favicon.ico":
            self.send_response(204)
            self._send_security_headers()
            self.end_headers()
            return
        if path.startswith("/static/"):
            self._serve_static(path[len("/static/") :])
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    # ---------- POST ----------
    def do_POST(self) -> None:
        if not self._require_csrf():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self._read_json_body()
        if body is None:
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
                if k in ("credentials", "auth", "position", "config"):
                    continue
                if v is not None:
                    lane[k] = v
            lane["provider"] = provider

            # Normalize list fields from comma-separated strings
            for list_field in ("vms", "sandboxes"):
                if isinstance(lane.get(list_field), str):
                    lane[list_field] = [x.strip() for x in lane[list_field].split(",") if x.strip()]

            saved = config.upsert_lane(lane, position=body.get("position"))

            # Save credentials securely (chmod 600)
            creds = body.get("credentials") if isinstance(body.get("credentials"), dict) else {}
            if creds:
                clean_creds = {k: v for k, v in creds.items() if v not in (None, "")}
                if clean_creds:
                    save_credentials(f"{provider}-{saved['id']}", clean_creds)
                    # Mirror non-secret SSH/InstaBox fields into lane for routing display
                    for non_sec in ("host", "user", "port", "identity_file", "config_dir"):
                        if non_sec in clean_creds:
                            val = clean_creds[non_sec]
                            saved[non_sec] = int(val) if non_sec == "port" and str(val).isdigit() else val
                    config.upsert_lane(saved)

            self._send_json({"ok": True, "lane": saved}, status=201)
            return

        if path == "/api/lanes/reorder":
            ids = body.get("ids")
            if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
                self._send_error_json(400, "`ids` must be a list of lane IDs")
                return
            lanes = config.reorder_lanes(ids)
            self._send_json({"ok": True, "lanes": [l["id"] for l in lanes]})
            return

        if path == "/api/hooks/toggle":
            hid = str(body.get("harness") or "").strip().lower()
            enable = bool(body.get("enable", True))
            ok, msg = gate.install_hook(hid) if enable else gate.uninstall_hook(hid)
            self._send_json({"ok": ok, "message": msg, "harnesses": gate.detect_harnesses()}, status=200 if ok else 400)
            return

        if path == "/api/run":
            cmd = str(body.get("cmd") or "").strip()
            if not cmd:
                self._send_error_json(400, "cmd is required")
                return
            workdir_str = str(body.get("cwd") or "").strip()
            workdir = pathlib.Path(workdir_str).expanduser().resolve() if workdir_str else pathlib.Path.cwd().resolve()
            if not workdir.is_dir():
                self._send_error_json(400, f"directory not found: {workdir}")
                return
            req = RunRequest(
                cmd=cmd,
                workdir=workdir,
                is_browser=bool(body.get("browser", False)),
                uses_docker=bool(body.get("docker", False)),
                timeout_sec=max(5, min(1800, int(body.get("timeout_sec", 120)))),
                install_mode="never" if body.get("no_sync") else "auto",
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

            if action == "reset_health":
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
                ok, msg = slots.kill_slot_job(slot_id)
                self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
                return

            lane = config.get_lane(lane_id)
            if not lane:
                self._send_error_json(404, f"lane `{lane_id}` not found")
                return
            drv = get_driver(lane["provider"])
            if not drv:
                self._send_error_json(400, f"unknown provider `{lane['provider']}`")
                return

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

            self._send_json({"ok": ok, "message": redact(msg, max_len=400)}, status=200 if ok else 400)
            return

        self._send_error_json(404, f"unknown endpoint {path}")

    # ---------- PATCH ----------
    def do_PATCH(self) -> None:
        if not self._require_csrf():
            return
        parsed = urllib.parse.urlparse(self.path)
        if not parsed.path.startswith("/api/lanes/"):
            self._send_error_json(404, "not found")
            return
        lane_id = urllib.parse.unquote(parsed.path[len("/api/lanes/") :]).strip("/")
        body = self._read_json_body()
        if body is None:
            return
        existing = config.get_lane(lane_id)
        if not existing:
            self._send_error_json(404, f"lane `{lane_id}` not found")
            return

        patch = {k: v for k, v in body.items() if k not in ("credentials", "id")}
        for list_field in ("vms", "sandboxes"):
            if isinstance(patch.get(list_field), str):
                patch[list_field] = [x.strip() for x in patch[list_field].split(",") if x.strip()]

        updated = config.update_lane(lane_id, patch)
        creds = body.get("credentials") if isinstance(body.get("credentials"), dict) else {}
        if creds:
            clean_creds = {k: v for k, v in creds.items() if v not in (None, "")}
            if clean_creds:
                save_credentials(f"{existing['provider']}-{lane_id}", clean_creds)
        self._send_json({"ok": True, "lane": updated})

    # ---------- DELETE ----------
    def do_DELETE(self) -> None:
        if not self._require_csrf():
            return
        parsed = urllib.parse.urlparse(self.path)
        if not parsed.path.startswith("/api/lanes/"):
            self._send_error_json(404, "not found")
            return
        lane_id = urllib.parse.unquote(parsed.path[len("/api/lanes/") :]).strip("/")
        existing = config.get_lane(lane_id)
        if not existing:
            self._send_error_json(404, f"lane `{lane_id}` not found")
            return
        delete_credentials(f"{existing['provider']}-{lane_id}")
        config.delete_lane(lane_id)
        self._send_json({"ok": True, "deleted": lane_id})


def create_server(host: str = "127.0.0.1", port: int = 8795, quiet: bool = False) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, port), BoxlaneAPIHandler)
    srv.daemon_threads = True
    srv.quiet = quiet  # type: ignore[attr-defined]
    return srv


def serve(host: str = "127.0.0.1", port: int = 8795) -> None:
    srv = create_server(host=host, port=port)
    sys.stderr.write(f"Boxlane Control Plane v{__version__} listening on http://{host}:{port}\n")
    sys.stderr.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
