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
