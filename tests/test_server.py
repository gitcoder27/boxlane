"""Integration tests for Boxlane standalone HTTP server & REST API."""
from __future__ import annotations

import contextlib
import json
import threading
import urllib.error
import urllib.request
from typing import Any, Iterator

import pytest

from boxlane import config
from boxlane.server import create_server


def _seed_local_config() -> None:
    """Relax local load threshold so playground runs always succeed even on busy test hosts."""
    config.save_config({
        "version": 1,
        "lanes": [
            {
                "id": "local",
                "provider": "local",
                "label": "Local Host",
                "enabled": True,
                "max_timeout_sec": 900,
                "supports_docker": True,
                "supports_browser": True,
                "browser_slots": 1,
                "job_slots": 2,
                "spillover_max_load": 99.0,
                "min_free_ram_gib": 0.05,
            }
        ],
    })


@contextlib.contextmanager
def _running_server(
    *,
    host: str = "127.0.0.1",
    auth_token: str | None = None,
    demo: bool = False,
    read_only: bool = False,
) -> Iterator[tuple[str, Any]]:
    srv = create_server(host=host, port=0, quiet=True, auth_token=auth_token, demo=demo, read_only=read_only)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://{host}:{port}", srv
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture()
def api_server() -> Iterator[str]:
    _seed_local_config()
    with _running_server() as (base, _srv):
        yield base


def _req_full(
    base: str,
    path: str,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    csrf: bool = True,
    headers: dict[str, str] | None = None,
):
    req_headers = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    if csrf and method != "GET":
        req_headers["X-Boxlane-CSRF"] = "1"
    req = urllib.request.Request(base + path, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8")), dict(r.headers.items())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8")), dict(e.headers.items())


def _req(
    base: str,
    path: str,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    csrf: bool = True,
    headers: dict[str, str] | None = None,
):
    status, payload, _ = _req_full(base, path, method=method, body=body, csrf=csrf, headers=headers)
    return status, payload


def _stream_req(base: str, body: dict[str, Any], timeout: float = 15.0) -> list[dict[str, Any]]:
    req = urllib.request.Request(
        base + "/api/run/stream",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Boxlane-CSRF": "1"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return [json.loads(ln) for ln in r.read().decode("utf-8").splitlines() if ln.strip()]


def test_lanes_crud_csrf_conflict_and_secret_masking(api_server: str):
    # Static UI serves HTML & health/fleet endpoints work
    with urllib.request.urlopen(api_server + "/", timeout=5) as r:
        assert "Boxlane" in r.read().decode("utf-8")

    st, data = _req(api_server, "/api/health")
    assert st == 200 and data["ok"] is True

    st, fleet = _req(api_server, "/api/fleet")
    assert st == 200 and len(fleet["catalog"]) == 10 and fleet["lanes"][0]["id"] == "local"

    # Mutating call without CSRF header must be rejected (403)
    st_csrf, err_csrf = _req(api_server, "/api/lanes", method="POST", body={"provider": "ssh"}, csrf=False)
    assert st_csrf == 403 and "CSRF" in err_csrf["error"]

    # Create a new E2B lane with secret credential -> verify secret is never echoed
    st_add, added = _req(
        api_server,
        "/api/lanes",
        method="POST",
        body={
            "provider": "e2b",
            "config": {"id": "e2b-prod", "label": "E2B Burst", "local_budget_usd": 80},
            "credentials": {"api_key": "e2b_super_secret_key_123456"},
        },
    )
    assert st_add == 201 and added["lane"]["id"] == "e2b-prod"

    st, fleet2 = _req(api_server, "/api/fleet")
    assert [l["id"] for l in fleet2["lanes"]] == ["e2b-prod", "local"]
    assert fleet2["lanes"][0]["credentials"]["api_key"]["set"] is True
    assert "super_secret" not in json.dumps(fleet2)

    # Duplicate create_only lane ID returns 409 Conflict
    st_dup, _ = _req(
        api_server,
        "/api/lanes",
        method="POST",
        body={"provider": "e2b", "config": {"id": "e2b-prod"}, "create_only": True},
    )
    assert st_dup == 409

    # Patch, reorder, and delete lane
    st_p, patched = _req(api_server, "/api/lanes/e2b-prod", method="PATCH", body={"enabled": False, "max_timeout_sec": 1500})
    assert st_p == 200 and patched["lane"]["enabled"] is False and patched["lane"]["max_timeout_sec"] == 1500

    st_r, reordered = _req(api_server, "/api/lanes/reorder", method="POST", body={"ids": ["local", "e2b-prod"]})
    assert st_r == 200 and reordered["lanes"] == ["local", "e2b-prod"]

    st_del, ddata = _req(api_server, "/api/lanes/e2b-prod", method="DELETE")
    assert st_del == 200 and ddata["deleted"] == "e2b-prod"


def test_hooks_settings_preflight_and_config_export_api(api_server: str):
    # Seed a lane with credentials so config export exercises secret redaction
    st_add, _ = _req(
        api_server,
        "/api/lanes",
        method="POST",
        body={
            "provider": "e2b",
            "config": {"id": "e2b-export", "label": "E2B Export"},
            "credentials": {"api_key": "e2b_super_secret_export_123456"},
        },
    )
    assert st_add == 201

    st_hp, hp = _req(api_server, "/api/hooks/preview?cmd=npx+playwright+test")
    assert st_hp == 200 and hp["mode"] == "offload"

    st_ht, ht = _req(api_server, "/api/hooks/toggle", method="POST", body={"harness": "claude", "enable": True})
    assert st_ht == 200 and ht["ok"] is True

    st_diff, diff = _req(api_server, "/api/hooks/diff?harness=claude")
    assert st_diff == 200 and "PreToolUse" in diff["after_json"]

    st_set, sets = _req(api_server, "/api/settings", method="PATCH", body={"auto_offload_hooks": False})
    assert st_set == 200 and sets["settings"]["auto_offload_hooks"] is False

    st_pf, pf = _req(api_server, "/api/preflight")
    assert st_pf == 200 and "providers" in pf and "ssh" in pf

    st_sim, sim = _req(api_server, "/api/route/simulate?browser=1&docker=1&timeout=300")
    assert st_sim == 200 and sim["selected_lane"] == "local"

    st_exp, exp = _req(api_server, "/api/config/export")
    assert st_exp == 200 and "super_secret" not in json.dumps(exp)


def test_run_stream_and_history_api(api_server: str):
    # Synchronous playground run executes on local
    st_run, rdata = _req(api_server, "/api/run", method="POST", body={"cmd": "echo boxlane-api-ok", "lane": "local", "no_sync": True})
    assert st_run == 200 and rdata["ok"] is True and "boxlane-api-ok" in rdata["stdout"]

    # Streaming NDJSON playground execution
    lines = _stream_req(api_server, {"cmd": "echo boxlane-stream-ok", "lane": "local", "no_sync": True})
    assert any(ev.get("type") == "chunk" and "boxlane-stream-ok" in ev.get("text", "") for ev in lines)
    assert any(ev.get("type") == "done" and ev.get("ok") is True for ev in lines)

    # Runs recorded in history
    st_hist, hist = _req(api_server, "/api/history?range=3600")
    assert st_hist == 200 and hist["total"] >= 2


def test_auth_guard_readonly_and_demo_mode():
    # Binding non-loopback without auth_token or demo must be refused
    with pytest.raises(ValueError, match="Refusing to bind"):
        create_server(host="0.0.0.0", port=0, quiet=True)

    # Auth token protects /api/* endpoints
    with _running_server(auth_token="secret-token-xyz") as (base, _srv):
        st_unauth, _ = _req(base, "/api/fleet")
        assert st_unauth == 401
        st_auth, _ = _req(base, "/api/fleet", headers={"Authorization": "Bearer secret-token-xyz"})
        assert st_auth == 200

    # Read-only mode allows GETs and rejects all mutations with 403
    with _running_server(read_only=True) as (base_ro, _srv):
        st_get, _ = _req(base_ro, "/api/fleet")
        assert st_get == 200
        for method, path, body in (
            ("POST", "/api/lanes", {"provider": "ssh"}),
            ("PATCH", "/api/settings", {"auto_offload_hooks": False}),
            ("POST", "/api/run", {"cmd": "echo nope", "lane": "local"}),
            ("POST", "/api/run/stream", {"cmd": "echo nope", "lane": "local"}),
            ("POST", "/api/hooks/toggle", {"harness": "claude", "enable": True}),
            ("DELETE", "/api/lanes/local", None),
        ):
            st_ro, err_ro = _req(base_ro, path, method=method, body=body)
            assert st_ro == 403, f"expected 403 for {method} {path}, got {st_ro}"
            assert "read-only" in err_ro["error"].lower()

    # Demo sandbox runs cleanly with 6 simulated lanes & zero host shell execution
    with _running_server(demo=True) as (base_d, _srv):
        st_f, fleet_d = _req(base_d, "/api/fleet")
        assert st_f == 200 and fleet_d["demo"] is True and len(fleet_d["lanes"]) == 6
        st_r, run_d = _req(base_d, "/api/run", method="POST", body={"cmd": "rm -rf / # never executed"})
        assert st_r == 200 and "Simulated execution" in run_d["stdout"]


def test_auth_login_cookie_session_and_logout():
    _seed_local_config()
    token = "secret-cookie-token-42"

    with _running_server(auth_token=token) as (base, _srv):
        # /api/health reports auth_required=True and authenticated=False before login
        st_h0, h0, _ = _req_full(base, "/api/health")
        assert st_h0 == 200 and h0["auth_required"] is True and h0["authenticated"] is False

        # Invalid login token returns 401 and sets no session cookie
        st_bad, err_bad, hdrs_bad = _req_full(base, "/api/auth/login", method="POST", body={"token": "wrong-token"})
        assert st_bad == 401 and err_bad["ok"] is False
        assert "Set-Cookie" not in hdrs_bad

        # Valid login token sets HttpOnly, SameSite=Strict cookie
        st_ok, ok_data, hdrs_ok = _req_full(base, "/api/auth/login", method="POST", body={"token": token})
        assert st_ok == 200 and ok_data == {"ok": True, "authenticated": True}
        set_cookie = hdrs_ok.get("Set-Cookie", "")
        assert f"boxlane_session={token}" in set_cookie
        assert "HttpOnly" in set_cookie
        assert "SameSite=Strict" in set_cookie
        assert "Path=/" in set_cookie

        cookie_pair = set_cookie.split(";", 1)[0]

        # Session cookie authenticates GET and mutating endpoints without Authorization header
        st_h1, h1, _ = _req_full(base, "/api/health", headers={"Cookie": cookie_pair})
        assert st_h1 == 200 and h1["authenticated"] is True
        st_f, fleet, _ = _req_full(base, "/api/fleet", headers={"Cookie": cookie_pair})
        assert st_f == 200 and len(fleet["lanes"]) >= 1
        st_p, patched, _ = _req_full(
            base,
            "/api/settings",
            method="PATCH",
            body={"auto_offload_hooks": False},
            headers={"Cookie": cookie_pair},
        )
        assert st_p == 200 and patched["settings"]["auto_offload_hooks"] is False

        # Tampered cookie is rejected with 401
        st_tamper, _, _ = _req_full(base, "/api/fleet", headers={"Cookie": "boxlane_session=forged-token"})
        assert st_tamper == 401

        # Logout clears cookie with Max-Age=0 and HttpOnly
        st_out, out_data, hdrs_out = _req_full(base, "/api/auth/logout", method="POST", body={})
        assert st_out == 200 and out_data == {"ok": True, "authenticated": False}
        clear_cookie = hdrs_out.get("Set-Cookie", "")
        assert "boxlane_session=;" in clear_cookie
        assert "Max-Age=0" in clear_cookie
        assert "HttpOnly" in clear_cookie

        # Cleared cookie is no longer authenticated
        st_after, _, _ = _req_full(base, "/api/fleet", headers={"Cookie": clear_cookie.split(";", 1)[0]})
        assert st_after == 401

    # When auth is disabled, /api/auth/login still responds cleanly
    with _running_server(auth_token=None) as (base_open, _srv):
        st_open, open_data, _ = _req_full(base_open, "/api/auth/login", method="POST", body={})
        assert st_open == 200 and open_data == {"ok": True, "authenticated": True}


def test_demo_mode_isolates_host_dotfiles_config_and_binary_paths(tmp_path, monkeypatch):
    import os
    import pathlib
    from boxlane import platform as bl_platform

    fake_home = pathlib.Path(os.environ["HOME"])
    (fake_home / ".claude").mkdir(parents=True, exist_ok=True)
    (fake_home / ".codex").mkdir(parents=True, exist_ok=True)
    (fake_home / ".gemini" / "config").mkdir(parents=True, exist_ok=True)
    (fake_home / ".claude" / "settings.json").write_text(
        json.dumps({"env": {"TOP_SECRET": "SENTINEL_CLAUDE_SECRET_999"}}),
        encoding="utf-8",
    )
    (fake_home / ".codex" / "hooks.json").write_text(
        json.dumps({"token": "SENTINEL_CODEX_SECRET_999"}),
        encoding="utf-8",
    )
    (fake_home / ".gemini" / "config" / "hooks.json").write_text(
        json.dumps({"secret": "SENTINEL_GEMINI_SECRET_999"}),
        encoding="utf-8",
    )
    config.update_settings({
        "custom_offload_patterns": ["SENTINEL_HOST_OFFLOAD_CMD"],
        "custom_local_patterns": ["pytest"],
    })
    monkeypatch.setattr(bl_platform, "find_executable", lambda name: f"/home/secretuser/.local/bin/{name}")

    with _running_server(demo=True) as (base, _srv):
        for hid, key, sentinel in (
            ("claude", "PreToolUse", "SENTINEL_CLAUDE_SECRET_999"),
            ("codex", "PreToolUse", "SENTINEL_CODEX_SECRET_999"),
            ("antigravity", "preToolUse", "SENTINEL_GEMINI_SECRET_999"),
        ):
            st, diff = _req(base, f"/api/hooks/diff?harness={hid}")
            assert st == 200
            raw = json.dumps(diff)
            assert key in diff["after_json"]
            assert sentinel not in raw
            assert "/home/secretuser" not in raw

        st_unk, _ = _req(base, "/api/hooks/diff?harness=unknown")
        assert st_unk == 404

        # Host routing.json custom_local_patterns=["pytest"] must NOT suppress demo offload,
        # host custom_offload_patterns=["SENTINEL_HOST_OFFLOAD_CMD"] must NOT apply, and
        # host binary path must NEVER leak.
        st_p1, p1 = _req(base, "/api/hooks/preview?cmd=pytest+-q")
        assert st_p1 == 200
        assert p1["mode"] == "offload"
        assert p1["rewritten"] == "boxlane run -- pytest -q"
        assert "/home/secretuser" not in json.dumps(p1)

        st_p2, p2 = _req(base, "/api/hooks/preview?cmd=SENTINEL_HOST_OFFLOAD_CMD+build")
        assert st_p2 == 200
        assert p2["action"] == "passthrough"
        assert "SENTINEL_HOST_OFFLOAD_CMD" not in (p2.get("matched_rule") or "")

        # Demo's own built-in custom offload rule (`nx run-many`) works
        st_p3, p3 = _req(base, "/api/hooks/preview?cmd=nx+run-many")
        assert st_p3 == 200 and p3["mode"] == "offload"
        assert p3["rewritten"] == "boxlane run -- nx run-many"

        # /api/hooks guides also never leak host binary paths
        st_h, hooks_data = _req(base, "/api/hooks")
        assert st_h == 200
        assert "/home/secretuser" not in json.dumps(hooks_data)


def test_stream_run_multiline_redaction_and_worker_caps(api_server: str, monkeypatch):
    from boxlane import server as bl_server

    # 1. Multi-line stdout preserves leading indentation & newlines while redacting secrets
    events = _stream_req(
        api_server,
        {
            "cmd": "printf '  a\\n    b --api-key=secret123\\nc\\n'",
            "lane": "local",
            "no_sync": True,
        },
    )
    stdout_text = "".join(ev["text"] for ev in events if ev.get("type") == "chunk" and ev.get("stream") == "stdout")
    assert stdout_text == "  a\n    b --api-key=[redacted]\nc\n"
    assert any(ev.get("type") == "done" and ev.get("ok") is True for ev in events)

    # 2. Local stream injects WORKER_CAP_ENV and BOXLANE_LOCAL_SLOT
    for cap_k in bl_server.WORKER_CAP_ENV:
        monkeypatch.delenv(cap_k, raising=False)
    env_events = _stream_req(
        api_server,
        {
            "cmd": 'printf "%s|%s|%s|%s" "$VITEST_MAX_WORKERS" "$PLAYWRIGHT_WORKERS" "$GOMAXPROCS" "$BOXLANE_LOCAL_SLOT"',
            "lane": "local",
            "no_sync": True,
        },
    )
    env_out = "".join(ev["text"] for ev in env_events if ev.get("type") == "chunk" and ev.get("stream") == "stdout")
    assert env_out == "1|1|2|job:1"


def test_local_stream_slot_locking_cancel_and_timeout_escalation(api_server: str, monkeypatch):
    import os
    import signal
    import time
    from boxlane import server as bl_server, slots as bl_slots

    # 1. Local stream holds a real flock slot visible in /api/fleet, blocks excess runs, and supports /api/run/cancel
    st_patch, _ = _req(api_server, "/api/lanes/local", method="PATCH", body={"job_slots": 1})
    assert st_patch == 200

    holder_events: list[dict[str, Any]] = []
    holder_err: list[BaseException] = []

    def _run_holder():
        try:
            holder_events.extend(
                _stream_req(
                    api_server,
                    {"run_id": "local-slot-holder", "cmd": "echo running; sleep 10", "lane": "local", "no_sync": True},
                    timeout=15.0,
                )
            )
        except BaseException as exc:
            holder_err.append(exc)

    t_holder = threading.Thread(target=_run_holder, daemon=True)
    t_holder.start()
    try:
        saw_active = False
        for _ in range(40):
            st_f, fleet = _req(api_server, "/api/fleet")
            assert st_f == 200
            if any(j.get("lane_id") == "local" and j.get("origin_id") == "playground" for j in fleet["active_jobs"]):
                saw_active = True
                break
            time.sleep(0.05)
        assert saw_active, "local stream run must hold a real flock visible in /api/fleet active_jobs"

        # Second run while the single local slot is held must NOT execute unbounded
        busy_events = _stream_req(
            api_server,
            {"cmd": "echo should-not-run-unbounded", "lane": "local", "no_sync": True},
            timeout=10.0,
        )
        busy_out = "".join(ev.get("text", "") for ev in busy_events if ev.get("type") == "chunk" and ev.get("stream") == "stdout")
        assert "should-not-run-unbounded" not in busy_out
        busy_done = next(ev for ev in busy_events if ev.get("type") == "done")
        assert busy_done["ok"] is False and busy_done["rc"] == 125

        # Cancel in-flight local run -> 200 OK and slot released
        st_c, cancel_res = _req(api_server, "/api/run/cancel", method="POST", body={"run_id": "local-slot-holder"})
        assert st_c == 200 and cancel_res["ok"] is True
    finally:
        t_holder.join(timeout=6.0)

    assert not holder_err
    holder_done = next(ev for ev in holder_events if ev.get("type") == "done")
    assert holder_done["ok"] is False and "cancelled" in holder_done["reason"].lower()

    st_f2, fleet_after = _req(api_server, "/api/fleet")
    assert st_f2 == 200 and fleet_after["active_jobs"] == []

    # 2. TOCTOU race: if try_acquire_slot returns None after simulate_route picked local, must NOT run unbounded
    with monkeypatch.context() as mp:
        mp.setattr(bl_slots, "try_acquire_slot", lambda **kw: None)
        race_events = _stream_req(
            api_server,
            {"cmd": "echo race-should-not-run", "lane": "local", "no_sync": True},
            timeout=10.0,
        )
    race_out = "".join(ev.get("text", "") for ev in race_events if ev.get("type") == "chunk" and ev.get("stream") == "stdout")
    assert "race-should-not-run" not in race_out
    race_done = next(ev for ev in race_events if ev.get("type") == "done")
    assert race_done["ok"] is False and race_done["rc"] == 125

    # 3. Timeout escalates from SIGTERM -> SIGKILL when child ignores SIGTERM
    monkeypatch.setattr(bl_server, "_MIN_STREAM_TIMEOUT_SEC", 1)
    monkeypatch.setattr(bl_server, "_KILL_GRACE_SEC", 0.25)
    sent_signals: list[int] = []
    real_killpg = os.killpg

    def _spy_killpg(pgid: int, sig: int) -> None:
        sent_signals.append(sig)
        real_killpg(pgid, sig)

    monkeypatch.setattr(os, "killpg", _spy_killpg)
    t0 = time.monotonic()
    to_events = _stream_req(
        api_server,
        {"cmd": "trap '' TERM; echo trapped; sleep 30", "lane": "local", "timeout_sec": 1, "no_sync": True},
        timeout=10.0,
    )
    assert (time.monotonic() - t0) < 6.0
    to_done = next(ev for ev in to_events if ev.get("type") == "done")
    assert to_done["ok"] is False and to_done["rc"] == 124
    assert signal.SIGTERM in sent_signals and signal.SIGKILL in sent_signals
    assert sent_signals.index(signal.SIGTERM) < sent_signals.index(signal.SIGKILL)


def test_remote_stream_failover_skipped_and_cancel_in_flight(api_server: str, monkeypatch):
    from boxlane import health
    from boxlane.providers import get_driver
    from boxlane.providers.base import RunResult

    # Add an SSH lane ahead of local
    st_add, _ = _req(
        api_server,
        "/api/lanes",
        method="POST",
        body={"provider": "ssh", "config": {"id": "ssh-primary", "host": "10.0.0.10", "supports_docker": True}},
    )
    assert st_add == 201
    ssh_drv = get_driver("ssh")
    assert ssh_drv is not None

    # 1. Remote failover emits real res.skipped hops from router.dispatch()
    monkeypatch.setattr(ssh_drv, "check_ready", lambda lane, **kw: (True, "ready", "10.0.0.10"))
    monkeypatch.setattr(
        ssh_drv,
        "run",
        lambda lane, req, instance=None: RunResult(
            rc=health.EXIT_INFRA_UNAVAILABLE,
            lane_id=lane["id"],
            provider="ssh",
            instance="10.0.0.10",
            duration_sec=0.05,
            infra_error=True,
            reason="ssh connection refused",
        ),
    )
    failover_events = _stream_req(api_server, {"cmd": "echo real-failover-ok", "no_sync": True})
    done_ev = next(ev for ev in failover_events if ev.get("type") == "done")
    assert done_ev["ok"] is True
    assert done_ev["lane_id"] == "local"
    assert any(s.get("lane_id") == "ssh-primary" and "ssh connection refused" in s.get("reason", "") for s in done_ev["skipped"])

    # 2. POST /api/run/cancel terminates an in-flight remote streaming run with 200 OK (not 404)
    entered = threading.Event()
    release = threading.Event()

    def _blocking_remote_run(lane, req, instance=None):
        entered.set()
        release.wait(timeout=8.0)
        return RunResult(rc=0, lane_id=lane["id"], provider="ssh", instance="10.0.0.10", duration_sec=0.1, stdout="late")

    monkeypatch.setattr(ssh_drv, "run", _blocking_remote_run)
    remote_events: list[dict[str, Any]] = []
    remote_err: list[BaseException] = []

    def _run_remote():
        try:
            remote_events.extend(
                _stream_req(
                    api_server,
                    {"run_id": "remote-cancel-1", "cmd": "echo slow-remote", "lane": "ssh-primary", "no_sync": True},
                    timeout=10.0,
                )
            )
        except BaseException as exc:
            remote_err.append(exc)

    t_rem = threading.Thread(target=_run_remote, daemon=True)
    t_rem.start()
    try:
        assert entered.wait(timeout=3.0), "remote driver did not start"
        st_c, cancel_data = _req(api_server, "/api/run/cancel", method="POST", body={"run_id": "remote-cancel-1"})
        assert st_c == 200 and cancel_data["ok"] is True
        t_rem.join(timeout=4.0)
        assert not t_rem.is_alive(), "remote stream did not exit promptly after cancel"
    finally:
        release.set()
        t_rem.join(timeout=2.0)

    assert not remote_err
    rem_done = next(ev for ev in remote_events if ev.get("type") == "done")
    assert rem_done["ok"] is False and rem_done["rc"] == 130 and "cancelled" in rem_done["reason"].lower()


def test_edit_mode_test_draft_reuses_saved_credentials_without_deleting(api_server: str, monkeypatch):
    from boxlane import paths, security
    from boxlane.providers import get_driver

    st_add, _ = _req(
        api_server,
        "/api/lanes",
        method="POST",
        body={
            "provider": "e2b",
            "config": {"id": "e2b-edit", "label": "E2B Edit"},
            "credentials": {"api_key": "e2b_saved_secret_987654321"},
        },
    )
    assert st_add == 201

    e2b_drv = get_driver("e2b")
    assert e2b_drv is not None
    seen_keys: list[str] = []

    def _fake_test(lane: dict[str, Any]) -> tuple[bool, str]:
        creds = security.load_credentials(f"e2b-{lane['id']}") or security.load_credentials("e2b")
        key = str(creds.get("api_key") or "")
        seen_keys.append(key)
        if not key:
            return False, "missing api_key"
        return True, f"verified {lane.get('label', '')}"

    monkeypatch.setattr(e2b_drv, "test_connection", _fake_test)

    # Edit mode with empty credentials reuses saved per-lane key without modifying or deleting it
    st_td, td = _req(
        api_server,
        "/api/lanes/test-draft",
        method="POST",
        body={
            "provider": "e2b",
            "lane_id": "e2b-edit",
            "config": {"label": "E2B Renamed"},
            "credentials": {},
        },
    )
    assert st_td == 200 and td["ok"] is True
    assert seen_keys[-1] == "e2b_saved_secret_987654321"
    assert security.load_credentials("e2b-e2b-edit") == {"api_key": "e2b_saved_secret_987654321"}

    # Explicit override during edit-mode draft test uses new key without mutating saved creds
    st_td2, td2 = _req(
        api_server,
        "/api/lanes/test-draft",
        method="POST",
        body={
            "provider": "e2b",
            "lane_id": "e2b-edit",
            "config": {"label": "E2B Renamed"},
            "credentials": {"api_key": "e2b_new_override_key_1111"},
        },
    )
    assert st_td2 == 200 and td2["ok"] is True
    assert seen_keys[-1] == "e2b_new_override_key_1111"
    assert security.load_credentials("e2b-e2b-edit") == {"api_key": "e2b_saved_secret_987654321"}

    # Add mode (no lane_id) with empty credentials must NOT inherit e2b-edit's key
    st_td3, td3 = _req(
        api_server,
        "/api/lanes/test-draft",
        method="POST",
        body={"provider": "e2b", "config": {"label": "Brand New"}, "credentials": {}},
    )
    assert st_td3 == 400 and td3["ok"] is False
    assert seen_keys[-1] == ""

    # Provider-level fallback (`load_credentials(provider)`) also works when per-lane cred file doesn't exist
    security.save_credentials("daytona", {"api_key": "dtn_provider_level_987654"})
    dt_drv = get_driver("daytona")
    assert dt_drv is not None
    seen_dt: list[str] = []

    def _fake_dt_test(lane: dict[str, Any]) -> tuple[bool, str]:
        c = security.load_credentials(f"daytona-{lane['id']}")
        seen_dt.append(str(c.get("api_key") or ""))
        return (bool(c.get("api_key")), "ok" if c.get("api_key") else "missing")

    monkeypatch.setattr(dt_drv, "test_connection", _fake_dt_test)
    st_dt, dt_res = _req(
        api_server,
        "/api/lanes/test-draft",
        method="POST",
        body={"provider": "daytona", "lane_id": "dt-edit", "config": {"label": "Daytona"}, "credentials": {}},
    )
    assert st_dt == 200 and dt_res["ok"] is True
    assert seen_dt == ["dtn_provider_level_987654"]
    assert security.load_credentials("daytona") == {"api_key": "dtn_provider_level_987654"}

    # No temporary __draft_ credential or lock files left behind
    leftovers = [p.name for p in paths.credentials_dir().iterdir() if "__draft_" in p.name]
    assert leftovers == []


def test_fleet_cache_coalescing_and_mutation_invalidation(monkeypatch):
    import concurrent.futures
    import time
    from boxlane import router as bl_router

    _seed_local_config()
    snap_calls = {"count": 0}
    orig_snap = bl_router.fleet_snapshot

    def _counting_snap():
        snap_calls["count"] += 1
        time.sleep(0.06)
        return orig_snap()

    monkeypatch.setattr(bl_router, "fleet_snapshot", _counting_snap)

    with _running_server() as (base, _srv):
        # 1. Two concurrent /api/fleet calls within TTL coalesce into ONE fleet_snapshot() computation
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_req, base, "/api/fleet")
            f2 = pool.submit(_req, base, "/api/fleet")
            st1, d1 = f1.result(timeout=5)
            st2, d2 = f2.result(timeout=5)
        assert st1 == 200 and st2 == 200
        assert len(d1["catalog"]) == 10 and len(d2["catalog"]) == 10
        assert snap_calls["count"] == 1

        # Subsequent call within TTL reuses cached snapshot (still 1)
        st3, d3 = _req(base, "/api/fleet")
        assert st3 == 200 and len(d3["catalog"]) == 10
        assert snap_calls["count"] == 1

        # 2. POST mutation invalidates cache immediately
        st_add, _ = _req(
            base,
            "/api/lanes",
            method="POST",
            body={"provider": "ssh", "config": {"id": "ssh-cache-test", "host": "10.0.0.99"}},
        )
        assert st_add == 201
        st4, d4 = _req(base, "/api/fleet")
        assert st4 == 200 and snap_calls["count"] == 2
        assert [l["id"] for l in d4["lanes"]] == ["ssh-cache-test", "local"]

        # 3. PATCH mutation invalidates cache immediately
        st_patch, _ = _req(base, "/api/lanes/ssh-cache-test", method="PATCH", body={"label": "Renamed SSH"})
        assert st_patch == 200
        st5, d5 = _req(base, "/api/fleet")
        assert st5 == 200 and snap_calls["count"] == 3
        assert d5["lanes"][0]["label"] == "Renamed SSH"

        # 4. DELETE mutation invalidates cache immediately
        st_del, _ = _req(base, "/api/lanes/ssh-cache-test", method="DELETE")
        assert st_del == 200
        st6, d6 = _req(base, "/api/fleet")
        assert st6 == 200 and snap_calls["count"] == 4
        assert [l["id"] for l in d6["lanes"]] == ["local"]


def test_sse_compact_frames_and_prompt_shutdown(monkeypatch):
    import time
    from boxlane import router as bl_router

    _seed_local_config()
    snap_calls = {"count": 0}
    orig_snap = bl_router.fleet_snapshot

    def _counting_snap():
        snap_calls["count"] += 1
        return orig_snap()

    monkeypatch.setattr(bl_router, "fleet_snapshot", _counting_snap)

    with _running_server() as (base, srv):
        # Prime FleetCache via /api/fleet
        st0, _ = _req(base, "/api/fleet")
        assert st0 == 200 and snap_calls["count"] == 1

        # SSE tick 0 includes static `catalog` and shares cache with /api/fleet;
        # tick 1 omits `catalog` (>50% smaller)
        sse_frames: list[tuple[int, dict[str, Any]]] = []
        sse_err: list[BaseException] = []

        def _read_sse():
            try:
                req = urllib.request.Request(base + "/api/stream")
                with urllib.request.urlopen(req, timeout=10) as resp:
                    for raw in resp:
                        line = raw.decode("utf-8", errors="replace").strip()
                        if line.startswith("data:"):
                            payload_str = line[5:].strip()
                            sse_frames.append((len(payload_str.encode("utf-8")), json.loads(payload_str)))
                            if len(sse_frames) >= 2:
                                break
            except BaseException as exc:
                sse_err.append(exc)

        t_sse = threading.Thread(target=_read_sse, daemon=True)
        t_sse.start()

        deadline = time.monotonic() + 3.0
        while len(sse_frames) < 1 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(sse_frames) >= 1
        size0, frame0 = sse_frames[0]
        assert "catalog" in frame0 and len(frame0["catalog"]) == 10
        assert snap_calls["count"] == 1  # shared cache with /api/fleet within TTL

        # Trigger a mutation so tick 1 emits a changed SSE frame without static `catalog`
        st_set, _ = _req(base, "/api/settings", method="PATCH", body={"auto_offload_hooks": False})
        assert st_set == 200

        deadline2 = time.monotonic() + 4.0
        while len(sse_frames) < 2 and time.monotonic() < deadline2:
            time.sleep(0.05)
        t_sse.join(timeout=3.0)
        assert not sse_err and len(sse_frames) >= 2
        size1, frame1 = sse_frames[1]
        assert "catalog" not in frame1
        assert frame1["settings"]["auto_offload_hooks"] is False
        assert size1 < size0 * 0.5, f"expected >50% smaller steady-state SSE frame ({size1} vs {size0})"

        # Active SSE client exits promptly when server shuts down (shutdown_event.wait)
        sse_connected = threading.Event()
        sse_exited = threading.Event()

        def _hold_sse():
            try:
                with urllib.request.urlopen(base + "/api/stream", timeout=10) as resp:
                    for raw in resp:
                        if raw.startswith(b"data:"):
                            sse_connected.set()
            except Exception:
                pass
            finally:
                sse_exited.set()

        t_hold = threading.Thread(target=_hold_sse, daemon=True)
        t_hold.start()
        assert sse_connected.wait(timeout=3.0)
        t_shut = time.monotonic()
        srv.shutdown()
        assert sse_exited.wait(timeout=1.2), "SSE stream did not exit promptly on server shutdown"
        assert (time.monotonic() - t_shut) < 1.2


def test_strict_numeric_validation_returns_400_json_no_500s(api_server: str):
    from boxlane import server as bl_server

    # Unit checks for helpers
    assert bl_server._parse_int("42", None, min_val=1, max_val=100, field_name="x") == 42
    assert bl_server._parse_int(None, 10, min_val=1, max_val=100, field_name="x") == 10
    for bad_int in (None, True, False, "", "abc", "3.5", 3.5, float("nan"), float("inf"), 0, 101, [], {}):
        with pytest.raises(ValueError, match="invalid x"):
            bl_server._parse_int(bad_int, None, min_val=1, max_val=100, field_name="x")

    assert bl_server._parse_positive_float("3600", 10.0, field_name="range") == 3600.0
    assert bl_server._parse_positive_float(None, 10.0, field_name="range") == 10.0
    for bad_float in (None, True, False, "", "abc", "nan", "inf", "-inf", "-5", "0", 0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="invalid range"):
            bl_server._parse_positive_float(bad_float, None, field_name="range")

    # Seed a modal lane so PATCH /api/lanes/:id exercises modal job_slots sync too
    st_m, _ = _req(
        api_server,
        "/api/lanes",
        method="POST",
        body={"provider": "modal", "config": {"id": "modal-val", "label": "Modal Validation"}},
    )
    assert st_m == 201

    bad_requests: list[tuple[str, str, dict[str, Any] | None]] = [
        # GET /api/history
        ("GET", "/api/history?range=nan", None),
        ("GET", "/api/history?range=inf", None),
        ("GET", "/api/history?range=-inf", None),
        ("GET", "/api/history?range=-5", None),
        ("GET", "/api/history?range=0", None),
        ("GET", "/api/history?range=abc", None),
        ("GET", "/api/history?limit=0", None),
        ("GET", "/api/history?limit=-1", None),
        ("GET", "/api/history?limit=1001", None),
        ("GET", "/api/history?limit=abc", None),
        # POST /api/run
        ("POST", "/api/run", {"cmd": "echo hi", "timeout_sec": "abc"}),
        ("POST", "/api/run", {"cmd": "echo hi", "timeout_sec": None}),
        ("POST", "/api/run", {"cmd": "echo hi", "timeout_sec": True}),
        ("POST", "/api/run", {"cmd": "echo hi", "timeout_sec": 0}),
        ("POST", "/api/run", {"cmd": "echo hi", "timeout_sec": 99999}),
        # POST /api/run/stream
        ("POST", "/api/run/stream", {"cmd": "echo hi", "timeout_sec": "abc"}),
        ("POST", "/api/run/stream", {"cmd": "echo hi", "timeout_sec": None}),
        ("POST", "/api/run/stream", {"cmd": "echo hi", "timeout_sec": True}),
        ("POST", "/api/run/stream", {"cmd": "echo hi", "timeout_sec": 0}),
        # POST /api/lanes
        ("POST", "/api/lanes", {"provider": "ssh", "position": "top", "config": {"id": "bad-pos"}}),
        ("POST", "/api/lanes", {"provider": "ssh", "position": -1, "config": {"id": "bad-pos2"}}),
        ("POST", "/api/lanes", {"provider": "ssh", "position": True, "config": {"id": "bad-pos3"}}),
        ("POST", "/api/lanes", {"provider": "ssh", "config": {"id": "bad-slots", "job_slots": ""}}),
        ("POST", "/api/lanes", {"provider": "ssh", "config": {"id": "bad-slots2", "job_slots": 0}}),
        ("POST", "/api/lanes", {"provider": "ssh", "config": {"id": "bad-to", "max_timeout_sec": "bad"}}),
        ("POST", "/api/lanes", {"provider": "ssh", "config": {"id": "bad-bs", "browser_slots": -1}}),
        ("POST", "/api/lanes", {"provider": "ssh", "config": {"id": "bad-null", "max_timeout_sec": None}}),
        # PATCH /api/lanes/:id
        ("PATCH", "/api/lanes/local", {"job_slots": ""}),
        ("PATCH", "/api/lanes/local", {"job_slots": None}),
        ("PATCH", "/api/lanes/local", {"job_slots": True}),
        ("PATCH", "/api/lanes/local", {"job_slots": 0}),
        ("PATCH", "/api/lanes/local", {"max_timeout_sec": "bad"}),
        ("PATCH", "/api/lanes/local", {"browser_slots": -1}),
        ("PATCH", "/api/lanes/modal-val", {"job_slots": ""}),
        # PATCH /api/settings
        ("PATCH", "/api/settings", {"default_timeout_sec": None}),
        ("PATCH", "/api/settings", {"default_timeout_sec": "bad"}),
        ("PATCH", "/api/settings", {"default_timeout_sec": True}),
        ("PATCH", "/api/settings", {"default_timeout_sec": 10}),
        ("PATCH", "/api/settings", {"default_timeout_sec": 99999}),
    ]

    for method, path, body in bad_requests:
        st, payload = _req(api_server, path, method=method, body=body)
        assert st == 400, f"expected 400 for {method} {path} {body!r}, got {st}: {payload!r}"
        assert payload.get("ok") is False and "error" in payload

    # Demo mode must also enforce strict 400 JSON validation
    with _running_server(demo=True) as (base_d, _srv):
        for method, path, body in (
            ("GET", "/api/history?range=nan", None),
            ("GET", "/api/history?range=-5", None),
            ("GET", "/api/history?limit=0", None),
            ("POST", "/api/run", {"cmd": "echo hi", "timeout_sec": "abc"}),
            ("POST", "/api/run", {"cmd": "echo hi", "timeout_sec": None}),
            ("POST", "/api/run/stream", {"cmd": "echo hi", "timeout_sec": "abc"}),
            ("POST", "/api/lanes", {"provider": "ssh", "position": "top", "config": {"id": "demo-bad-pos"}}),
            ("PATCH", "/api/lanes/local", {"job_slots": ""}),
            ("PATCH", "/api/settings", {"default_timeout_sec": None}),
            ("PATCH", "/api/settings", {"default_timeout_sec": "bad"}),
        ):
            st, payload = _req(base_d, path, method=method, body=body)
            assert st == 400, f"demo expected 400 for {method} {path} {body!r}, got {st}: {payload!r}"
            assert payload.get("ok") is False and "error" in payload


def test_stream_disconnect_kills_local_subprocess_and_conditional_sync_phase(api_server: str, tmp_path):
    import http.client
    import os
    import time
    import urllib.parse
    from boxlane import server as bl_server

    parsed = urllib.parse.urlparse(api_server)
    assert parsed.hostname and parsed.port

    pid_file = tmp_path / "stream_child.pid"
    payload = json.dumps({
        "run_id": "disconnect-cleanup-1",
        "cmd": f"echo $$ > {pid_file}; echo started; sleep 30",
        "lane": "local",
        "no_sync": True,
    }).encode("utf-8")

    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=10)
    conn.request(
        "POST",
        "/api/run/stream",
        body=payload,
        headers={
            "Content-Type": "application/json",
            "X-Boxlane-CSRF": "1",
            "Content-Length": str(len(payload)),
        },
    )
    resp = conn.getresponse()
    assert resp.status == 200

    # Read until child has printed "started"
    saw_started = False
    while True:
        raw_line = resp.readline()
        if not raw_line:
            break
        ev = json.loads(raw_line.decode("utf-8"))
        if ev.get("type") == "chunk" and "started" in ev.get("text", ""):
            saw_started = True
            break
    assert saw_started, "did not observe initial stdout chunk before disconnect"

    # Confirm active job is visible in /api/fleet while running
    st_f, fleet_before = _req(api_server, "/api/fleet")
    assert st_f == 200
    assert any(j.get("lane_id") == "local" for j in fleet_before["active_jobs"])
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())

    # Abruptly close client socket mid-run (close both resp.fp and conn so TCP FIN is actually sent)
    t_close = time.monotonic()
    resp.close()
    conn.close()

    # Child process and active flock slot must clear well within 3 seconds
    cleared = False
    deadline = t_close + 3.0
    while time.monotonic() < deadline:
        st_after, fleet_after = _req(api_server, "/api/fleet")
        assert st_after == 200
        if fleet_after["active_jobs"] == []:
            cleared = True
            break
        time.sleep(0.05)
    assert cleared, "local stream slot was not released within 3s after client disconnect"
    assert (time.monotonic() - t_close) < 3.0

    # Verify child process is actually dead (no orphan left running)
    dead = False
    for _ in range(40):
        try:
            os.kill(child_pid, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            dead = True
            break
    assert dead, f"orphaned subprocess PID {child_pid} is still alive after client disconnect"
    with bl_server._LIVE_RUNS_LOCK:
        assert "disconnect-cleanup-1" not in bl_server._LIVE_RUNS

    # Conditional phase: syncing must NOT fire when no lane is selected (or selected provider is local)
    missing_events = _stream_req(
        api_server,
        {"cmd": "echo nope", "lane": "does-not-exist", "no_sync": False},
    )
    assert not any(ev.get("type") == "phase" and ev.get("phase") == "syncing" for ev in missing_events)
    local_events = _stream_req(
        api_server,
        {"cmd": "echo ok-local", "lane": "local", "no_sync": False},
    )
    assert not any(ev.get("type") == "phase" and ev.get("phase") == "syncing" for ev in local_events)


def test_auth_cookies_secure_flag_behind_https_proxy():
    _seed_local_config()
    token = "proxy-secure-cookie-token"

    with _running_server(auth_token=token) as (base, _srv):
        # Plain HTTP omits ; Secure
        st_http, _, hdrs_http = _req_full(base, "/api/auth/login", method="POST", body={"token": token})
        assert st_http == 200
        assert "Secure" not in hdrs_http.get("Set-Cookie", "")

        st_out_http, _, hdrs_out_http = _req_full(base, "/api/auth/logout", method="POST", body={})
        assert st_out_http == 200
        assert "Secure" not in hdrs_out_http.get("Set-Cookie", "")

        # X-Forwarded-Proto: https appends ; Secure on login & logout
        st_https, _, hdrs_https = _req_full(
            base,
            "/api/auth/login",
            method="POST",
            body={"token": token},
            headers={"X-Forwarded-Proto": "https"},
        )
        assert st_https == 200
        assert "; Secure" in hdrs_https.get("Set-Cookie", "")

        # Multi-hop X-Forwarded-Proto header ("https, http") also triggers ; Secure
        st_multi, _, hdrs_multi = _req_full(
            base,
            "/api/auth/login",
            method="POST",
            body={"token": token},
            headers={"X-Forwarded-Proto": "https, http"},
        )
        assert st_multi == 200
        assert "; Secure" in hdrs_multi.get("Set-Cookie", "")

        st_out_https, _, hdrs_out_https = _req_full(
            base,
            "/api/auth/logout",
            method="POST",
            body={},
            headers={"X-Forwarded-Proto": "https"},
        )
        assert st_out_https == 200
        assert "; Secure" in hdrs_out_https.get("Set-Cookie", "")


def test_reset_health_404_and_stale_prefix_reset(api_server: str):
    from boxlane import health

    # Unknown lane_id must return 404
    st_404, err_404 = _req(api_server, "/api/action", method="POST", body={"action": "reset_health", "lane_id": "no-such-lane"})
    assert st_404 == 404 and err_404["ok"] is False

    # Add two SSH lanes and trip exact, current-instance, and stale/renamed-instance keys
    for lid, host in (("ssh-reset", "10.0.0.10"), ("ssh-other", "10.0.0.20")):
        st_add, _ = _req(api_server, "/api/lanes", method="POST", body={"provider": "ssh", "config": {"id": lid, "host": host}})
        assert st_add == 201

    health.record("ssh:ssh-reset", False, "lane breaker")
    health.record("ssh:ssh-reset:10.0.0.10", False, "current host down")
    health.record("ssh:ssh-reset:old-renamed-host", False, "stale host down")
    health.record("ssh:ssh-other:10.0.0.20", False, "unrelated lane down")

    st_ok, res = _req(api_server, "/api/action", method="POST", body={"action": "reset_health", "lane_id": "ssh-reset"})
    assert st_ok == 200 and res["ok"] is True

    state = health.read_all()
    assert "ssh:ssh-reset" not in state
    assert "ssh:ssh-reset:10.0.0.10" not in state
    assert "ssh:ssh-reset:old-renamed-host" not in state
    assert state.get("ssh:ssh-other:10.0.0.20", {}).get("tripped") is True

    # Demo mode also returns 404 for unknown lane_id on reset_health
    with _running_server(demo=True) as (base_d, _srv):
        st_d404, _ = _req(base_d, "/api/action", method="POST", body={"action": "reset_health", "lane_id": "ghost-lane"})
        assert st_d404 == 404
        st_dok, _ = _req(base_d, "/api/action", method="POST", body={"action": "reset_health", "lane_id": "instabox-1"})
        assert st_dok == 200


def test_hooks_preview_reports_hooks_paused_in_live_and_demo():
    _seed_local_config()

    # Live mode reflects auto_offload_hooks setting
    with _running_server() as (base, _srv):
        st1, p1 = _req(base, "/api/hooks/preview?cmd=pytest+-q")
        assert st1 == 200 and p1["mode"] == "offload" and p1["hooks_paused"] is False

        st_set, _ = _req(base, "/api/settings", method="PATCH", body={"auto_offload_hooks": False})
        assert st_set == 200

        st2, p2 = _req(base, "/api/hooks/preview?cmd=pytest+-q")
        assert st2 == 200 and p2["mode"] == "offload" and p2["hooks_paused"] is True

    # Host config now has auto_offload_hooks=False, but --demo must stay isolated (starts enabled)
    with _running_server(demo=True) as (base_d, _srv):
        st_d1, pd1 = _req(base_d, "/api/hooks/preview?cmd=pytest+-q")
        assert st_d1 == 200 and pd1["mode"] == "offload" and pd1["hooks_paused"] is False

        st_dset, _ = _req(base_d, "/api/settings", method="PATCH", body={"auto_offload_hooks": False})
        assert st_dset == 200

        st_d2, pd2 = _req(base_d, "/api/hooks/preview?cmd=pytest+-q")
        assert st_d2 == 200 and pd2["mode"] == "offload" and pd2["hooks_paused"] is True


def test_demo_pinned_lane_rc125_and_provider_none_excluded_from_cloud_kpis():
    with _running_server(demo=True) as (base_d, _srv):
        st_f0, fleet0 = _req(base_d, "/api/fleet")
        assert st_f0 == 200
        stats0 = fleet0["recent_stats"]
        st_h0, hist0 = _req(base_d, "/api/history?range=86400")
        assert st_h0 == 200

        # 1. Missing pinned lane -> simulate includes reason, /api/run returns rc=125 ok=False
        st_s1, sim1 = _req(base_d, "/api/route/simulate?lane=no-such-lane")
        assert st_s1 == 200 and sim1["selected_lane"] is None
        assert "no-such-lane" in sim1["reason"]

        st_r1, run1 = _req(base_d, "/api/run", method="POST", body={"cmd": "pytest -q", "lane": "no-such-lane"})
        assert st_r1 == 200
        assert run1["ok"] is False and run1["rc"] == 125
        assert run1["lane_id"] == "none" and run1["provider"] == "none" and run1["instance"] == "none"
        assert run1["stdout"] == "" and "no-such-lane" in run1["reason"]

        # 2. Disabled pinned lane -> rc=125 ok=False
        st_dis, _ = _req(base_d, "/api/lanes/hetzner-ssh", method="PATCH", body={"enabled": False})
        assert st_dis == 200

        st_s2, sim2 = _req(base_d, "/api/route/simulate?lane=hetzner-ssh")
        assert st_s2 == 200 and sim2["selected_lane"] is None
        assert sim2["reason"] == "hetzner-ssh: disabled"

        st_r2, run2 = _req(base_d, "/api/run", method="POST", body={"cmd": "pytest -q", "lane": "hetzner-ssh"})
        assert st_r2 == 200
        assert run2["ok"] is False and run2["rc"] == 125
        assert run2["provider"] == "none" and run2["reason"] == "hetzner-ssh: disabled"

        # 3. Incompatible pinned lane (Modal does not support Docker) -> rc=125 ok=False
        st_r3, run3 = _req(base_d, "/api/run", method="POST", body={"cmd": "docker compose up", "lane": "modal-burst", "docker": True})
        assert st_r3 == 200
        assert run3["ok"] is False and run3["rc"] == 125
        assert run3["provider"] == "none" and "Docker" in run3["reason"]

        # Verify provider="none" rc=125 events do NOT inflate cloud_runs, local_runs, cpu_saved, or offload_pct
        st_f1, fleet1 = _req(base_d, "/api/fleet")
        assert st_f1 == 200
        stats1 = fleet1["recent_stats"]
        assert stats1["cloud_runs"] == stats0["cloud_runs"]
        assert stats1["local_runs"] == stats0["local_runs"]
        assert stats1["unrouted_runs"] == stats0["unrouted_runs"] + 3
        assert stats1["cpu_saved_sec"] == stats0["cpu_saved_sec"]
        assert stats1["offload_pct"] < stats0["offload_pct"]

        st_h1, hist1 = _req(base_d, "/api/history?range=86400")
        assert st_h1 == 200
        assert hist1["cloud_runs"] == hist0["cloud_runs"]
        assert hist1["local_runs"] == hist0["local_runs"]
        assert hist1["unrouted_runs"] == hist0["unrouted_runs"] + 3
        assert hist1["local_cpu_saved_sec"] == hist0["local_cpu_saved_sec"]
        assert hist1["offload_pct"] < hist0["offload_pct"]

        # Filtered history strictly on provider=none yields 0 cloud_runs, 0 offload_pct, 0 cpu_saved
        st_hn, hist_none = _req(base_d, "/api/history?range=86400&provider=none")
        assert st_hn == 200
        assert hist_none["total"] == 3
        assert hist_none["cloud_runs"] == 0
        assert hist_none["local_runs"] == 0
        assert hist_none["unrouted_runs"] == 3
        assert hist_none["offload_pct"] == 0.0
        assert hist_none["local_cpu_saved_sec"] == 0.0



