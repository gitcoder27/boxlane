"""Round-3 integration tests for Control Plane /api/doctor, idle-safe pause_all, numeric validation & stream/demo parity."""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import pathlib
import subprocess
import threading
import urllib.error
import urllib.request
from typing import Any, Iterator

import pytest

from boxlane import config, diagnostics, health, paths, platform as bl_platform, security, server as bl_server, slots
from boxlane.providers import get_driver
from boxlane.providers.base import RunResult
from boxlane.server import create_server


def _seed_local_config() -> None:
    """Relax local load threshold so tests run reliably on any host load."""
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


def _req(
    base: str,
    path: str,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    csrf: bool = True,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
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
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _stream_req(base: str, body: dict[str, Any], timeout: float = 15.0) -> list[dict[str, Any]]:
    req = urllib.request.Request(
        base + "/api/run/stream",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Boxlane-CSRF": "1"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return [json.loads(ln) for ln in r.read().decode("utf-8").splitlines() if ln.strip()]


def test_doctor_endpoint_live_mode_reports_breakers_creds_hooks_and_redacts_secrets(api_server: str):
    # Clean baseline: ok=True, zero warnings/breakers
    st0, doc0 = _req(api_server, "/api/doctor")
    assert st0 == 200
    expected_keys = set(diagnostics.collect_diagnostics().keys())
    assert expected_keys.issubset(set(doc0.keys()))
    assert doc0["ok"] is True
    assert doc0["tripped_breakers"] == []
    assert doc0["warnings"] == []
    assert doc0["credentials"]["ok"] is True

    # Seed permissive credential file (0o644), tripped breaker with secret in reason, and broken Claude hook JSON
    cred_path = security.save_credentials("e2b-prod", {"api_key": "e2b_saved_key_1234567890"})
    os.chmod(cred_path, 0o644)

    leaked_secret = "e2b_super_secret_leaked_999999"
    health.record("e2b:e2b-prod:sb-1", False, f"401 Unauthorized using {leaked_secret}")

    fake_home = pathlib.Path(os.environ["HOME"])
    (fake_home / ".claude").mkdir(parents=True, exist_ok=True)
    (fake_home / ".claude" / "settings.json").write_text("{not valid json", encoding="utf-8")

    st1, doc1 = _req(api_server, "/api/doctor")
    assert st1 == 200
    assert doc1["ok"] is False

    # Tripped breaker reported with structured fields and secret redacted
    assert len(doc1["tripped_breakers"]) == 1
    tb = doc1["tripped_breakers"][0]
    assert tb["key"] == "e2b:e2b-prod:sb-1"
    assert tb["provider"] == "e2b"
    assert tb["lane_id"] == "e2b-prod"
    assert tb["instance"] == "sb-1"
    assert tb["remaining_sec"] > 0
    assert "health.reset" in tb["reset_hint"]
    assert "boxlane lanes reset-health" in tb["reset_hint"]
    assert leaked_secret not in json.dumps(doc1)
    assert "[redacted]" in tb["reason"]

    # Credential permission audit flags 0o644
    assert doc1["credentials"]["ok"] is False
    bad_file = next(f for f in doc1["credentials"]["files"] if f["name"] == "e2b-prod.json")
    assert bad_file["ok"] is False and bad_file["mode"] == "0o644"
    assert any("0o644" in w for w in doc1["credentials"]["warnings"])

    # Invalid harness JSON flagged
    claude_hook = next(h for h in doc1["hooks"] if h["id"] == "claude")
    assert claude_hook["config_exists"] is True
    assert claude_hook["json_valid"] is False
    assert claude_hook["json_error"]

    # Auth guard and read-only mode apply to GET /api/doctor
    with _running_server(auth_token="doctor-token-xyz") as (base_auth, _):
        st_u, _ = _req(base_auth, "/api/doctor")
        assert st_u == 401
        st_a, doc_a = _req(base_auth, "/api/doctor", headers={"Authorization": "Bearer doctor-token-xyz"})
        assert st_a == 200 and "tripped_breakers" in doc_a

    with _running_server(read_only=True) as (base_ro, _):
        st_ro, doc_ro = _req(base_ro, "/api/doctor")
        assert st_ro == 200 and "credentials" in doc_ro


def test_doctor_endpoint_demo_mode_is_fully_host_isolated_and_matches_schema(monkeypatch):
    # Poison host dotfiles, credentials, health breakers, executable lookup, and SDK lookup
    fake_home = pathlib.Path(os.environ["HOME"])
    (fake_home / ".claude").mkdir(parents=True, exist_ok=True)
    (fake_home / ".claude" / "settings.json").write_text("{SENTINEL_BROKEN_HOST_HOOK", encoding="utf-8")

    cred_path = security.save_credentials("e2b-host-sentinel", {"api_key": "e2b_host_secret_123456789"})
    os.chmod(cred_path, 0o644)
    health.record("e2b:host-sentinel:sb-x", False, "SENTINEL_HOST_BREAKER_REASON")

    expected_keys = set(diagnostics.collect_diagnostics().keys())

    monkeypatch.setattr(bl_platform, "find_executable", lambda name: f"/home/secretuser/bin/{name}")

    def _forbid_find_spec(name: str):
        raise AssertionError(f"demo /api/doctor must not probe host SDK `{name}`")

    monkeypatch.setattr(importlib.util, "find_spec", _forbid_find_spec)

    with _running_server(demo=True) as (base_d, srv_d):
        st, doc = _req(base_d, "/api/doctor")
        assert st == 200
        assert set(doc.keys()) == expected_keys
        raw = json.dumps(doc)
        assert "SENTINEL_BROKEN_HOST_HOOK" not in raw
        assert "SENTINEL_HOST_BREAKER_REASON" not in raw
        assert "e2b-host-sentinel" not in raw
        assert "/home/secretuser" not in raw

        assert doc["ok"] is True
        assert doc["tripped_breakers"] == []
        assert doc["warnings"] == []
        assert doc["credentials"]["ok"] is True
        assert doc["credentials"]["dir_mode"] == "0o700"
        assert all(f["mode"] == "0o600" and f["ok"] is True for f in doc["credentials"]["files"])
        assert all(h["json_valid"] is True for h in doc["hooks"])
        assert len(doc["lanes"]) == 6

        # Synthetic demo tripped breaker surfaces in /api/doctor & clears on reset_health
        assert srv_d.demo_sandbox.trip_breaker("e2b-firecracker", "demo quota limit", instance="boxlane-e2b-1") is True
        st2, doc2 = _req(base_d, "/api/doctor")
        assert st2 == 200 and doc2["ok"] is False
        assert len(doc2["tripped_breakers"]) == 1
        assert doc2["tripped_breakers"][0]["lane_id"] == "e2b-firecracker"
        assert "health.reset" in doc2["tripped_breakers"][0]["reset_hint"]

        st_rst, _ = _req(base_d, "/api/action", method="POST", body={"action": "reset_health", "lane_id": "e2b-firecracker"})
        assert st_rst == 200
        st3, doc3 = _req(base_d, "/api/doctor")
        assert st3 == 200 and doc3["ok"] is True and doc3["tripped_breakers"] == []


def test_pause_all_skips_busy_cloud_vms_and_codespaces_and_pauses_idle(api_server: str, monkeypatch):
    # Configure Freestyle (2 VMs: one busy, one idle), Codespaces (busy), Daytona (idle), Simular (busy)
    for lane in (
        {
            "id": "fs-mixed",
            "provider": "freestyle",
            "label": "Freestyle Mixed",
            "enabled": True,
            "vms": ["fs-busy", "fs-idle"],
            "job_slots": 2,
            "browser_slots": 1,
        },
        {
            "id": "cs-busy",
            "provider": "codespaces",
            "label": "Codespaces Busy",
            "enabled": True,
            "repo": "acme/web",
            "job_slots": 2,
            "browser_slots": 1,
        },
        {
            "id": "dt-idle",
            "provider": "daytona",
            "label": "Daytona Idle",
            "enabled": True,
            "sandbox": "dt-sb-1",
            "job_slots": 2,
            "browser_slots": 1,
        },
        {
            "id": "sim-busy",
            "provider": "simular",
            "label": "Simular Busy",
            "enabled": True,
            "box": "sim-main",
            "job_slots": 2,
            "browser_slots": 1,
        },
    ):
        config.upsert_lane(lane)

    security.save_credentials("freestyle-fs-mixed", {"api_key": "fs_test_key_1234567890"})
    security.save_credentials("codespaces-cs-busy", {"github_token": "ghp_123456789012345678901234"})
    security.save_credentials("daytona-dt-idle", {"api_key": "dtn_test_key_1234567890"})
    security.save_credentials("simular-sim-busy", {"api_key": "sbx_test_key_1234567890"})

    fs_drv = get_driver("freestyle")
    cs_drv = get_driver("codespaces")
    dt_drv = get_driver("daytona")
    sim_drv = get_driver("simular")
    assert fs_drv and cs_drv and dt_drv and sim_drv

    # Ensure CLI detection succeeds in isolated test env
    from boxlane.providers import codespaces as cs_mod, freestyle as fs_mod, simular as sim_mod

    monkeypatch.setattr(fs_mod, "_freestyle_bin", lambda: "/usr/bin/freestyle")
    monkeypatch.setattr(cs_mod, "_gh_bin", lambda: "/usr/bin/gh")

    paused_fs_vms: list[str] = []
    deleted_cs_repos: list[str] = []
    stopped_dt_sbs: list[str] = []
    hibernated_sim_boxes: list[str] = []

    def _fake_subprocess_run(cmd, *args, **kwargs):
        if cmd and cmd[0] == "/usr/bin/freestyle" and cmd[1:3] == ["vm", "pause"]:
            paused_fs_vms.append(cmd[3])
            return subprocess.CompletedProcess(cmd, 0, stdout="paused", stderr="")
        if cmd and cmd[0] == "/usr/bin/gh" and cmd[1:3] == ["cs", "delete"]:
            deleted_cs_repos.append(cmd[4] if len(cmd) > 4 else "")
            return subprocess.CompletedProcess(cmd, 0, stdout="deleted", stderr="")
        raise AssertionError(f"unexpected subprocess.run: {cmd!r}")

    monkeypatch.setattr(subprocess, "run", _fake_subprocess_run)
    monkeypatch.setattr(dt_drv, "_stop_sandbox", lambda api_key, sb_name: (stopped_dt_sbs.append(sb_name) or True, f"Stopped {sb_name}"))
    monkeypatch.setattr(
        sim_mod,
        "_mcp_call",
        lambda key, tool, args, timeout=30: (hibernated_sim_boxes.append(args.get("box", "")) or True, "hibernated"),
    )

    # Acquire real flock leases on fs-busy, cs-busy/acme/web, and sim-busy/sim-main
    lease_fs = slots.try_acquire_slot(
        lane_id="fs-mixed", provider="freestyle", instance="fs-busy",
        is_browser=False, job_slots=2, browser_slots=1, cwd="/tmp", cmd="pytest",
    )
    lease_cs = slots.try_acquire_slot(
        lane_id="cs-busy", provider="codespaces", instance="acme/web",
        is_browser=False, job_slots=2, browser_slots=1, cwd="/tmp", cmd="docker compose up",
    )
    lease_sim = slots.try_acquire_slot(
        lane_id="sim-busy", provider="simular", instance="sim-main",
        is_browser=True, job_slots=2, browser_slots=1, cwd="/tmp", cmd="playwright test",
    )
    assert lease_fs is not None and lease_cs is not None and lease_sim is not None

    try:
        st, res = _req(api_server, "/api/action", method="POST", body={"action": "pause_all"})
        assert st == 200 and res["ok"] is True

        # Busy instances must NEVER be paused/hibernated/deleted; idle instances MUST be paused
        assert paused_fs_vms == ["fs-idle"]
        assert deleted_cs_repos == []
        assert hibernated_sim_boxes == []
        assert stopped_dt_sbs == ["dt-sb-1"]

        assert "fs-mixed" in res["paused"]
        assert "dt-idle" in res["paused"]
        assert "cs-busy" not in res["paused"]
        assert "sim-busy" not in res["paused"]
        assert set(res["skipped_busy"]) == {"fs-mixed", "cs-busy", "sim-busy"}
        assert "skipped busy" in res["message"].lower()

        # Fallback guard: legacy 1-arg pause() without only_idle must never be called while busy
        legacy_called: list[str] = []
        with monkeypatch.context() as mp:
            mp.setattr(fs_drv, "pause", lambda lane: (legacy_called.append(lane["id"]) or True, "paused"))
            st_leg, res_leg = _req(api_server, "/api/action", method="POST", body={"action": "pause_all"})
        assert st_leg == 200
        assert legacy_called == []
        assert "fs-mixed" in res_leg["skipped_busy"]
    finally:
        lease_fs.release()
        lease_cs.release()
        lease_sim.release()

    # Once leases are released, previously busy lanes can now be paused cleanly
    paused_fs_vms.clear()
    deleted_cs_repos.clear()
    hibernated_sim_boxes.clear()
    stopped_dt_sbs.clear()

    st2, res2 = _req(api_server, "/api/action", method="POST", body={"action": "pause_all"})
    assert st2 == 200 and res2["ok"] is True
    assert res2["skipped_busy"] == []
    assert set(paused_fs_vms) == {"fs-busy", "fs-idle"}
    assert deleted_cs_repos == ["acme/web"]
    assert hibernated_sim_boxes == ["sim-main"]
    assert stopped_dt_sbs == ["dt-sb-1"]

    # Demo mode pause_all also returns paused + skipped_busy
    with _running_server(demo=True) as (base_d, _):
        st_d, res_d = _req(base_d, "/api/action", method="POST", body={"action": "pause_all"})
        assert st_d == 200 and res_d["ok"] is True
        assert "e2b-firecracker" in res_d["paused"]
        assert "freestyle-kvm" in res_d["skipped_busy"]


def test_provider_numeric_and_port_validation_rejects_400_and_never_corrupts_fleet(api_server: str):
    # Direct unit tests for _validate_lane_numeric_fields
    assert bl_server._validate_lane_numeric_fields({"port": "2222", "local_budget_usd": 42.5, "min_runway_min": 0}) == {
        "port": 2222,
        "local_budget_usd": 42.5,
        "min_runway_min": 0.0,
    }
    assert bl_server._validate_lane_numeric_fields({"credentials": {"port": "2200"}}) == {"port": 2200}

    # Seed valid lanes for PATCH validation across every provider numeric field
    for prov, cfg in (
        ("ssh", {"id": "ssh-v", "host": "10.0.0.1", "port": 22}),
        ("e2b", {"id": "e2b-v", "local_budget_usd": 85.0}),
        ("modal", {"id": "modal-v", "local_budget_usd_per_profile": 25.0}),
        ("freestyle", {"id": "fs-v", "monthly_vcpu_hrs_cap": 180.0, "docker_reserve_vcpu_hrs": 20.0}),
        ("codespaces", {"id": "cs-v", "repo": "acme/repo", "monthly_core_hrs_cap": 108.0}),
        ("simular", {"id": "sim-v", "local_budget_credits": 4500.0, "credits_per_hour": 200.0}),
        ("instabox", {"id": "ib-v", "min_runway_min": 10}),
    ):
        st_s, _ = _req(api_server, "/api/lanes", method="POST", body={"provider": prov, "config": cfg})
        assert st_s == 201

    bad_post_bodies: list[dict[str, Any]] = [
        {"provider": "ssh", "config": {"id": "b1", "port": "abc"}},
        {"provider": "ssh", "config": {"id": "b2", "port": 99999}},
        {"provider": "ssh", "config": {"id": "b3", "port": 0}},
        {"provider": "ssh", "config": {"id": "b4", "port": True}},
        {"provider": "ssh", "config": {"id": "b5"}, "credentials": {"port": "abc"}},
        {"provider": "ssh", "config": {"id": "b6"}, "credentials": {"port": 99999}},
        {"provider": "ssh", "config": {"id": "b7"}, "credentials": {"port": 0}},
        {"provider": "ssh", "config": {"id": "b8"}, "credentials": {"port": False}},
        {"provider": "e2b", "config": {"id": "b9", "local_budget_usd": -5}},
        {"provider": "e2b", "config": {"id": "b10", "local_budget_usd": "bad"}},
        {"provider": "e2b", "config": {"id": "b11", "local_budget_usd": True}},
        {"provider": "e2b", "config": {"id": "b12", "local_budget_usd": float("nan")}},
        {"provider": "modal", "config": {"id": "b13", "local_budget_usd_per_profile": -1}},
        {"provider": "freestyle", "config": {"id": "b14", "monthly_vcpu_hrs_cap": "bad"}},
        {"provider": "freestyle", "config": {"id": "b15", "docker_reserve_vcpu_hrs": float("inf")}},
        {"provider": "codespaces", "config": {"id": "b16", "monthly_core_hrs_cap": -2}},
        {"provider": "simular", "config": {"id": "b17", "local_budget_credits": -10}},
        {"provider": "simular", "config": {"id": "b18", "credits_per_hour": "nope"}},
        {"provider": "instabox", "config": {"id": "b19", "min_runway_min": -3}},
        {"provider": "local", "config": {"id": "b20", "spillover_max_load": float("nan")}},
        {"provider": "local", "config": {"id": "b21", "min_free_ram_gib": True}},
    ]
    for payload in bad_post_bodies:
        st, err = _req(api_server, "/api/lanes", method="POST", body=payload)
        assert st == 400, f"expected 400 for POST /api/lanes {payload!r}, got {st}: {err!r}"
        assert err.get("ok") is False

    bad_patches: list[tuple[str, dict[str, Any]]] = [
        ("ssh-v", {"port": "abc"}),
        ("ssh-v", {"port": 99999}),
        ("ssh-v", {"port": None}),
        ("ssh-v", {"credentials": {"port": "abc"}}),
        ("ssh-v", {"credentials": {"port": 65536}}),
        ("e2b-v", {"local_budget_usd": -5}),
        ("e2b-v", {"local_budget_usd": "bad"}),
        ("e2b-v", {"local_budget_usd": float("inf")}),
        ("modal-v", {"local_budget_usd_per_profile": False}),
        ("fs-v", {"monthly_vcpu_hrs_cap": "bad"}),
        ("fs-v", {"docker_reserve_vcpu_hrs": -1}),
        ("cs-v", {"monthly_core_hrs_cap": float("nan")}),
        ("sim-v", {"local_budget_credits": "bad"}),
        ("sim-v", {"credits_per_hour": -10}),
        ("ib-v", {"min_runway_min": "bad"}),
        ("local", {"spillover_max_load": float("nan")}),
        ("local", {"min_free_ram_gib": True}),
    ]
    for lid, patch in bad_patches:
        st, err = _req(api_server, f"/api/lanes/{lid}", method="PATCH", body=patch)
        assert st == 400, f"expected 400 for PATCH /api/lanes/{lid} {patch!r}, got {st}: {err!r}"
        assert err.get("ok") is False

    # Valid credentials["port"] string normalizes to int and persists cleanly
    st_ok, patched_ssh = _req(api_server, "/api/lanes/ssh-v", method="PATCH", body={"credentials": {"port": "2222"}})
    assert st_ok == 200 and patched_ssh["lane"]["port"] == 2222

    # /api/fleet remains healthy (200) after all invalid mutation attempts
    st_fl, fleet = _req(api_server, "/api/fleet")
    assert st_fl == 200 and len(fleet["lanes"]) == 8


def test_patch_blocks_provider_mutation_and_delete_clears_breakers(api_server: str):
    st_add, _ = _req(
        api_server,
        "/api/lanes",
        method="POST",
        body={"provider": "e2b", "config": {"id": "e2b-mut", "sandboxes": ["sb-1", "sb-2"]}},
    )
    assert st_add == 201
    st_other, _ = _req(
        api_server,
        "/api/lanes",
        method="POST",
        body={"provider": "ssh", "config": {"id": "ssh-keep", "host": "10.0.0.9"}},
    )
    assert st_other == 201

    # PATCH changing provider -> 400 and provider stays intact
    st_bad, err_bad = _req(api_server, "/api/lanes/e2b-mut", method="PATCH", body={"provider": "ssh"})
    assert st_bad == 400 and err_bad["ok"] is False
    assert config.get_lane("e2b-mut")["provider"] == "e2b"

    st_bad_none, _ = _req(api_server, "/api/lanes/e2b-mut", method="PATCH", body={"provider": None})
    assert st_bad_none == 400

    # PATCH sending the same unchanged provider alongside valid fields -> 200
    st_same, same_res = _req(api_server, "/api/lanes/e2b-mut", method="PATCH", body={"provider": "e2b", "label": "E2B Same"})
    assert st_same == 200 and same_res["lane"]["provider"] == "e2b" and same_res["lane"]["label"] == "E2B Same"

    # Trip lane-level and instance-level breakers for e2b-mut plus unrelated lane
    health.record("e2b:e2b-mut", False, "lane down")
    health.record("e2b:e2b-mut:sb-1", False, "sb-1 down")
    health.record("e2b:e2b-mut:sb-2", False, "sb-2 down")
    health.record("ssh:ssh-keep:10.0.0.9", False, "keep me")

    st_del, d_res = _req(api_server, "/api/lanes/e2b-mut", method="DELETE")
    assert st_del == 200 and d_res["deleted"] == "e2b-mut"

    state = health.read_all()
    assert not any(k.startswith("e2b:e2b-mut") for k in state)
    assert state.get("ssh:ssh-keep:10.0.0.9", {}).get("tripped") is True


def test_stream_rest_simulate_and_demo_parity(api_server: str, monkeypatch):
    # 1. /api/run/stream with allow_local_fallback=False emits meta.lane_id=None (not "local") when only local exists
    events = _stream_req(api_server, {"cmd": "echo no-local", "allow_local_fallback": False, "no_sync": False})
    meta_ev = next(ev for ev in events if ev.get("type") == "meta")
    assert meta_ev["lane_id"] is None
    assert meta_ev["provider"] is None
    assert meta_ev["instance"] is None
    assert any(s.get("lane_id") == "local" and "local fallback disabled" in s.get("reason", "") for s in meta_ev["skipped"])
    assert not any(ev.get("type") == "phase" and ev.get("phase") == "syncing" for ev in events)
    done_ev = next(ev for ev in events if ev.get("type") == "done")
    assert done_ev["ok"] is False and done_ev["rc"] == 125 and done_ev["lane_id"] == "none"

    # 2. POST /api/run returns `skipped` and preserves leading/trailing whitespace while redacting secrets
    st_r, run_res = _req(
        api_server,
        "/api/run",
        method="POST",
        body={
            "cmd": "printf '  leading-line\\n    secret=e2b_secret_value_123456  \\n'",
            "lane": "local",
            "no_sync": True,
        },
    )
    assert st_r == 200 and run_res["ok"] is True
    assert "skipped" in run_res and isinstance(run_res["skipped"], list)
    assert run_res["stdout"] == "  leading-line\n    secret=[redacted]  \n"

    # Verify POST /api/run populates `skipped` on failover
    st_add, _ = _req(api_server, "/api/lanes", method="POST", body={"provider": "ssh", "config": {"id": "ssh-skip", "host": "10.0.0.5"}})
    assert st_add == 201
    ssh_drv = get_driver("ssh")
    assert ssh_drv is not None
    monkeypatch.setattr(ssh_drv, "check_ready", lambda lane, **kw: (True, "ready", "10.0.0.5"))
    monkeypatch.setattr(
        ssh_drv,
        "run",
        lambda lane, req, instance=None: RunResult(
            rc=health.EXIT_INFRA_UNAVAILABLE,
            lane_id=lane["id"],
            provider="ssh",
            instance="10.0.0.5",
            duration_sec=0.02,
            infra_error=True,
            reason="ssh host down",
        ),
    )
    st_fo, fo_res = _req(api_server, "/api/run", method="POST", body={"cmd": "printf '  ok'", "no_sync": True})
    assert st_fo == 200 and fo_res["ok"] is True and fo_res["lane_id"] == "local"
    assert fo_res["stdout"] == "  ok"
    assert any(s.get("lane_id") == "ssh-skip" and "ssh host down" in s.get("reason", "") for s in fo_res["skipped"])

    # Remove ssh-skip so only local remains for simulate checks
    st_del, _ = _req(api_server, "/api/lanes/ssh-skip", method="DELETE")
    assert st_del == 200

    # 3. GET /api/route/simulate validates timeout (400) and honors allow_local=0/false
    for bad_q in ("timeout=bogus", "timeout=0", "timeout=-5", "timeout=999999"):
        st_b, err_b = _req(api_server, f"/api/route/simulate?{bad_q}")
        assert st_b == 400, f"expected 400 for {bad_q}, got {st_b}: {err_b}"
        assert err_b["ok"] is False

    st_al0, sim_al0 = _req(api_server, "/api/route/simulate?allow_local=0")
    assert st_al0 == 200 and sim_al0["selected_lane"] is None
    assert sim_al0["allow_local"] is False
    assert "local fallback disabled" in sim_al0["reason"]

    st_alf, sim_alf = _req(api_server, "/api/route/simulate?allow_local=false")
    assert st_alf == 200 and sim_alf["selected_lane"] is None

    # Live unknown action returns 400 even without a valid lane
    st_act_bad, _ = _req(api_server, "/api/action", method="POST", body={"action": "unknown_op", "lane_id": "local"})
    assert st_act_bad == 400

    # 4. --demo parity: unknown action (400), unknown lane (404), PATCH provider block & _instances refresh, allow_local_fallback=False
    with _running_server(demo=True) as (base_d, _srv_d):
        st_da1, _ = _req(base_d, "/api/action", method="POST", body={"action": "bogus_action", "lane_id": "instabox-1"})
        assert st_da1 == 400
        st_da2, _ = _req(base_d, "/api/action", method="POST", body={"action": "bogus_action"})
        assert st_da2 == 400
        st_da3, _ = _req(base_d, "/api/action", method="POST", body={"action": "test", "lane_id": "ghost-lane"})
        assert st_da3 == 404
        st_da4, _ = _req(base_d, "/api/action", method="POST", body={"action": "test", "lane_id": "instabox-1"})
        assert st_da4 == 200

        # Demo simulate validates timeout
        st_dt_bad, _ = _req(base_d, "/api/route/simulate?timeout=bogus")
        assert st_dt_bad == 400

        # Demo PATCH blocks provider mutation
        st_dp_bad, _ = _req(base_d, "/api/lanes/freestyle-kvm", method="PATCH", body={"provider": "ssh"})
        assert st_dp_bad == 400

        # Demo PATCH updating vms / sandboxes / profiles / box / host refreshes _instances in GET /api/fleet
        st_p1, _ = _req(base_d, "/api/lanes/freestyle-kvm", method="PATCH", body={"vms": ["vm-alpha", "vm-beta", "vm-gamma"]})
        assert st_p1 == 200
        st_p2, _ = _req(base_d, "/api/lanes/e2b-firecracker", method="PATCH", body={"sandboxes": "sb-one, sb-two, sb-three"})
        assert st_p2 == 200
        st_p3, _ = _req(base_d, "/api/lanes/modal-burst", method="PATCH", body={"profiles": ["acct-1", "acct-2", "acct-3"]})
        assert st_p3 == 200
        st_p4, _ = _req(base_d, "/api/lanes/instabox-1", method="PATCH", body={"box": "worker-us-9"})
        assert st_p4 == 200
        st_p5, _ = _req(base_d, "/api/lanes/hetzner-ssh", method="PATCH", body={"host": "builder2.acme.dev"})
        assert st_p5 == 200

        st_df, fleet_d = _req(base_d, "/api/fleet")
        assert st_df == 200
        by_id = {l["id"]: l for l in fleet_d["lanes"]}
        assert [i["instance"] for i in by_id["freestyle-kvm"]["instances"]] == ["vm-alpha", "vm-beta", "vm-gamma"]
        assert by_id["freestyle-kvm"]["slots"]["job_total"] == 6
        assert [i["instance"] for i in by_id["e2b-firecracker"]["instances"]] == ["sb-one", "sb-two", "sb-three"]
        assert [i["instance"] for i in by_id["modal-burst"]["instances"]] == ["acct-1", "acct-2", "acct-3"]
        assert [i["instance"] for i in by_id["instabox-1"]["instances"]] == ["worker-us-9"]
        assert [i["instance"] for i in by_id["hetzner-ssh"]["instances"]] == ["builder2.acme.dev"]

        # Disable all cloud lanes in demo -> test allow_local=0 on simulate, /api/run, and /api/run/stream
        for cloud_id in ("instabox-1", "modal-burst", "freestyle-kvm", "hetzner-ssh", "e2b-firecracker"):
            st_dis, _ = _req(base_d, f"/api/lanes/{cloud_id}", method="PATCH", body={"enabled": False})
            assert st_dis == 200

        st_ds1, dsim1 = _req(base_d, "/api/route/simulate?allow_local=1")
        assert st_ds1 == 200 and dsim1["selected_lane"] == "local"

        st_ds0, dsim0 = _req(base_d, "/api/route/simulate?allow_local=0")
        assert st_ds0 == 200 and dsim0["selected_lane"] is None
        assert "local fallback disabled" in dsim0["reason"]

        st_dr, drun = _req(base_d, "/api/run", method="POST", body={"cmd": "pytest -q", "allow_local_fallback": False})
        assert st_dr == 200 and drun["ok"] is False and drun["rc"] == 125 and drun["provider"] == "none"

        d_events = _stream_req(base_d, {"cmd": "pytest -q", "allow_local_fallback": False})
        d_meta = next(ev for ev in d_events if ev.get("type") == "meta")
        assert d_meta["lane_id"] is None and d_meta["provider"] is None
        d_done = next(ev for ev in d_events if ev.get("type") == "done")
        assert d_done["ok"] is False and d_done["rc"] == 125 and d_done["lane_id"] == "none"
