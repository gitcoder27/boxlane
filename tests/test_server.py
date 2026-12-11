"""Integration tests for Boxlane standalone HTTP server & REST API."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import Any

import pytest

from boxlane import config
from boxlane.server import create_server


@pytest.fixture()
def api_server():
    # Relax local load threshold so playground run always succeeds even on busy test hosts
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
    srv = create_server(host="127.0.0.1", port=0, quiet=True)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{port}"
    srv.shutdown()
    srv.server_close()


def _req(base: str, path: str, method: str = "GET", body: dict[str, Any] | None = None, csrf: bool = True):
    headers = {}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if csrf and method != "GET":
        headers["X-Boxlane-CSRF"] = "1"
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def test_full_api_lifecycle_and_csrf_guard(api_server: str):
    # Static UI serves HTML
    with urllib.request.urlopen(api_server + "/", timeout=5) as r:
        html = r.read().decode("utf-8")
    assert "Boxlane" in html

    # Health & fleet
    st, data = _req(api_server, "/api/health")
    assert st == 200 and data["ok"] is True

    st, fleet = _req(api_server, "/api/fleet")
    assert st == 200
    assert len(fleet["catalog"]) == 10
    assert fleet["lanes"][0]["id"] == "local"

    # Mutating call without CSRF header must be rejected (403)
    st_csrf, err_csrf = _req(api_server, "/api/lanes", method="POST", body={"provider": "ssh"}, csrf=False)
    assert st_csrf == 403
    assert "CSRF" in err_csrf["error"]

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
    assert st_add == 201
    assert added["lane"]["id"] == "e2b-prod"

    st, fleet2 = _req(api_server, "/api/fleet")
    assert [l["id"] for l in fleet2["lanes"]] == ["e2b-prod", "local"]
    e2b_card = fleet2["lanes"][0]
    assert e2b_card["credentials"]["api_key"]["set"] is True
    assert "super_secret" not in json.dumps(fleet2)

    # Patch lane settings
    st_p, patched = _req(api_server, "/api/lanes/e2b-prod", method="PATCH", body={"enabled": False, "max_timeout_sec": 1500})
    assert st_p == 200
    assert patched["lane"]["enabled"] is False
    assert patched["lane"]["max_timeout_sec"] == 1500

    # Reorder lanes
    st_r, reordered = _req(api_server, "/api/lanes/reorder", method="POST", body={"ids": ["local", "e2b-prod"]})
    assert st_r == 200
    assert reordered["lanes"] == ["local", "e2b-prod"]

    # Hook preview & toggle
    st_hp, hp = _req(api_server, "/api/hooks/preview?cmd=npx+playwright+test")
    assert st_hp == 200
    assert hp["mode"] == "offload"

    st_ht, ht = _req(api_server, "/api/hooks/toggle", method="POST", body={"harness": "claude", "enable": True})
    assert st_ht == 200 and ht["ok"] is True

    # Live Playground Run -> executes on local and appears in history
    st_run, rdata = _req(api_server, "/api/run", method="POST", body={"cmd": "echo boxlane-api-ok", "lane": "local", "no_sync": True})
    assert st_run == 200
    assert rdata["ok"] is True
    assert "boxlane-api-ok" in rdata["stdout"]

    st_hist, hist = _req(api_server, "/api/history?range=3600")
    assert st_hist == 200
    assert hist["total"] >= 1

    # Duplicate create_only lane ID must return 409 Conflict
    st_dup, err_dup = _req(
        api_server,
        "/api/lanes",
        method="POST",
        body={"provider": "e2b", "config": {"id": "e2b-prod"}, "create_only": True},
    )
    assert st_dup == 409

    # Preflight, custom route simulation, hooks diff, settings, and config export
    st_pf, pf = _req(api_server, "/api/preflight")
    assert st_pf == 200 and "providers" in pf and "ssh" in pf

    st_sim, sim = _req(api_server, "/api/route/simulate?browser=1&docker=1&timeout=300")
    assert st_sim == 200 and sim["selected_lane"] == "local"

    st_diff, diff = _req(api_server, "/api/hooks/diff?harness=claude")
    assert st_diff == 200 and "PreToolUse" in diff["after_json"]

    st_set, sets = _req(api_server, "/api/settings", method="PATCH", body={"auto_offload_hooks": False})
    assert st_set == 200 and sets["settings"]["auto_offload_hooks"] is False

    st_exp, exp = _req(api_server, "/api/config/export")
    assert st_exp == 200 and "super_secret" not in json.dumps(exp)

    # Streaming NDJSON Playground execution
    req_s = urllib.request.Request(
        api_server + "/api/run/stream",
        data=json.dumps({"cmd": "echo boxlane-stream-ok", "lane": "local", "no_sync": True}).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Boxlane-CSRF": "1"},
        method="POST",
    )
    with urllib.request.urlopen(req_s, timeout=10) as r:
        lines = [json.loads(ln) for ln in r.read().decode("utf-8").splitlines() if ln.strip()]
    assert any(ev.get("type") == "chunk" and "boxlane-stream-ok" in ev.get("text", "") for ev in lines)
    assert any(ev.get("type") == "done" and ev.get("ok") is True for ev in lines)

    # Delete lane
    st_del, ddata = _req(api_server, "/api/lanes/e2b-prod", method="DELETE")
    assert st_del == 200 and ddata["deleted"] == "e2b-prod"


def test_remote_bind_auth_guard_and_demo_mode():
    # Binding non-loopback without auth_token or demo must be refused
    with pytest.raises(ValueError, match="Refusing to bind"):
        create_server(host="0.0.0.0", port=0, quiet=True)

    # Auth token protects /api/* endpoints
    srv_auth = create_server(host="127.0.0.1", port=0, quiet=True, auth_token="secret-token-xyz")
    port = srv_auth.server_address[1]
    t = threading.Thread(target=srv_auth.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
        st_unauth, _ = _req(base, "/api/fleet")
        assert st_unauth == 401
        req_ok = urllib.request.Request(base + "/api/fleet", headers={"Authorization": "Bearer secret-token-xyz"})
        with urllib.request.urlopen(req_ok, timeout=5) as r:
            assert r.status == 200
    finally:
        srv_auth.shutdown()
        srv_auth.server_close()

    # Demo sandbox runs cleanly with 6 simulated lanes & zero host shell execution
    srv_demo = create_server(host="127.0.0.1", port=0, quiet=True, demo=True)
    port_d = srv_demo.server_address[1]
    t_d = threading.Thread(target=srv_demo.serve_forever, daemon=True)
    t_d.start()
    base_d = f"http://127.0.0.1:{port_d}"
    try:
        st_f, fleet_d = _req(base_d, "/api/fleet")
        assert st_f == 200 and fleet_d["demo"] is True and len(fleet_d["lanes"]) == 6
        st_r, run_d = _req(base_d, "/api/run", method="POST", body={"cmd": "rm -rf / # never executed"})
        assert st_r == 200 and "Simulated execution" in run_d["stdout"]
    finally:
        srv_demo.shutdown()
        srv_demo.server_close()


def _stream_req(base: str, body: dict[str, Any], timeout: float = 15.0) -> list[dict[str, Any]]:
    req = urllib.request.Request(
        base + "/api/run/stream",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Boxlane-CSRF": "1"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return [json.loads(ln) for ln in r.read().decode("utf-8").splitlines() if ln.strip()]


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

    srv = create_server(host="127.0.0.1", port=0, quiet=True, demo=True)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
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
    finally:
        srv.shutdown()
        srv.server_close()


def test_stream_run_multiline_whitespace_redaction_and_local_slot_hardening(api_server: str, monkeypatch):
    import os
    import signal
    import time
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

    # 3. Local stream holds a real flock slot visible in /api/fleet, blocks excess slot-busy runs, and supports /api/run/cancel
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

    # 3b. TOCTOU race: if try_acquire_slot returns None after simulate_route picked local, must NOT run unbounded
    from boxlane import slots as bl_slots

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

    # 4. Timeout escalates from SIGTERM -> SIGKILL when child ignores SIGTERM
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
    elapsed = time.monotonic() - t0
    assert elapsed < 6.0
    to_done = next(ev for ev in to_events if ev.get("type") == "done")
    assert to_done["ok"] is False and to_done["rc"] == 124
    assert signal.SIGTERM in sent_signals
    assert signal.SIGKILL in sent_signals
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


def test_fleet_cache_coalescing_mutation_invalidation_and_sse_compact_shutdown(monkeypatch):
    import concurrent.futures
    import time
    from boxlane import router as bl_router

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

    snap_calls = {"count": 0}
    orig_snap = bl_router.fleet_snapshot

    def _counting_snap():
        snap_calls["count"] += 1
        time.sleep(0.06)
        return orig_snap()

    monkeypatch.setattr(bl_router, "fleet_snapshot", _counting_snap)

    srv = create_server(host="127.0.0.1", port=0, quiet=True)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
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
        assert st4 == 200
        assert snap_calls["count"] == 2
        assert [l["id"] for l in d4["lanes"]] == ["ssh-cache-test", "local"]

        # 3. PATCH mutation invalidates cache immediately
        st_patch, _ = _req(base, "/api/lanes/ssh-cache-test", method="PATCH", body={"label": "Renamed SSH"})
        assert st_patch == 200
        st5, d5 = _req(base, "/api/fleet")
        assert st5 == 200
        assert snap_calls["count"] == 3
        assert d5["lanes"][0]["label"] == "Renamed SSH"

        # 4. DELETE mutation invalidates cache immediately
        st_del, _ = _req(base, "/api/lanes/ssh-cache-test", method="DELETE")
        assert st_del == 200
        st6, d6 = _req(base, "/api/fleet")
        assert st6 == 200
        assert snap_calls["count"] == 4
        assert [l["id"] for l in d6["lanes"]] == ["local"]

        # 5. SSE tick 0 includes static `catalog` (and shares cache with /api/fleet);
        # subsequent SSE frames omit `catalog` (>50% smaller) and exit cleanly on shutdown_event.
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

        # Wait for tick 0 (should reuse d6's cached snapshot -> still count 4!)
        deadline = time.monotonic() + 3.0
        while len(sse_frames) < 1 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(sse_frames) >= 1
        size0, frame0 = sse_frames[0]
        assert "catalog" in frame0 and len(frame0["catalog"]) == 10
        assert snap_calls["count"] == 4  # shared cache with d6 within TTL

        # Trigger a mutation so tick 1 emits a changed SSE frame without static `catalog`
        st_set, _ = _req(base, "/api/settings", method="PATCH", body={"auto_offload_hooks": False})
        assert st_set == 200

        deadline2 = time.monotonic() + 4.0
        while len(sse_frames) < 2 and time.monotonic() < deadline2:
            time.sleep(0.05)
        t_sse.join(timeout=3.0)
        assert not sse_err
        assert len(sse_frames) >= 2
        size1, frame1 = sse_frames[1]
        assert "catalog" not in frame1
        assert frame1["settings"]["auto_offload_hooks"] is False
        assert size1 < size0 * 0.5, f"expected >50% smaller steady-state SSE frame ({size1} vs {size0})"

        # 6. Active SSE client exits promptly when server shuts down (shutdown_event.wait)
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
    finally:
        srv.shutdown()
        srv.server_close()


