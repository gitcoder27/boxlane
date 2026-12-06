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

    # Delete lane
    st_del, ddata = _req(api_server, "/api/lanes/e2b-prod", method="DELETE")
    assert st_del == 200 and ddata["deleted"] == "e2b-prod"
