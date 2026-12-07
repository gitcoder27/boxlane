"""Tests for Boxlane multi-lane routing, capability filtering, failover cascade, and live execution."""
from __future__ import annotations

import pathlib

from boxlane import config, health, router
from boxlane.providers import get_driver, list_catalog
from boxlane.providers.base import RunRequest, RunResult


def test_catalog_exposes_all_10_providers():
    kinds = {p["kind"] for p in list_catalog()}
    assert kinds == {"ssh", "instabox", "modal", "freestyle", "simular", "codespaces", "altare", "e2b", "daytona", "local"}


def test_capability_filtering_and_scenario_simulation():
    lanes = [
        {"id": "altare", "provider": "altare", "enabled": True, "supports_browser": False, "supports_docker": False, "max_timeout_sec": 600},
        {"id": "modal", "provider": "modal", "enabled": True, "supports_browser": True, "supports_docker": False, "max_timeout_sec": 840},
        {"id": "freestyle", "provider": "freestyle", "enabled": True, "supports_browser": True, "supports_docker": True, "max_timeout_sec": 1200},
        {"id": "local", "provider": "local", "enabled": True, "supports_browser": True, "supports_docker": True, "max_timeout_sec": 900, "spillover_max_load": 99.0, "min_free_ram_gib": 0.1},
    ]

    assert router.lane_skip_reason(lanes[0], is_browser=True, uses_docker=False, timeout_sec=300) == "no browser support"
    assert router.lane_skip_reason(lanes[1], is_browser=False, uses_docker=True, timeout_sec=300) == "no Docker support"
    assert router.lane_skip_reason(lanes[1], is_browser=False, uses_docker=False, timeout_sec=900) == "timeout 900s > 840s"
    assert router.lane_skip_reason(lanes[2], is_browser=False, uses_docker=True, timeout_sec=1000) is None

    # Since altare/modal/freestyle have no credentials configured in isolated test env,
    # simulation cascades cleanly all the way to local with skip reasons recorded.
    sim = router.simulate_route(lanes, is_browser=True, uses_docker=False, timeout_sec=300)
    assert sim["selected_lane"] == "local"
    reasons = {s["lane_id"]: s["reason"] for s in sim["skipped"]}
    assert reasons["altare"] == "no browser support"
    assert "modal" in reasons
    assert "freestyle" in reasons


def test_dispatch_cascades_on_infra_error_to_local(tmp_path: pathlib.Path, monkeypatch):
    # Configure an ssh lane ahead of local, make it appear ready, then simulate EXIT_INFRA_UNAVAILABLE
    config.save_config({
        "version": 1,
        "lanes": [
            {"id": "ssh-broken", "provider": "ssh", "label": "Broken SSH", "enabled": True, "host": "10.255.255.1", "max_timeout_sec": 600, "supports_docker": True, "supports_browser": True},
            {"id": "local", "provider": "local", "label": "Local", "enabled": True, "max_timeout_sec": 900, "supports_docker": True, "supports_browser": True, "spillover_max_load": 99.0, "min_free_ram_gib": 0.05},
        ],
    })

    ssh_drv = get_driver("ssh")
    monkeypatch.setattr(ssh_drv, "check_ready", lambda lane, **kw: (True, "ready", "10.255.255.1"))
    monkeypatch.setattr(
        ssh_drv,
        "run",
        lambda lane, req, instance=None: RunResult(
            rc=health.EXIT_INFRA_UNAVAILABLE, lane_id=lane["id"], provider="ssh", instance="10.255.255.1",
            duration_sec=0.1, infra_error=True, reason="connection refused",
        ),
    )

    res = router.dispatch(
        RunRequest(cmd="echo hello-boxlane", workdir=tmp_path, capture_output=True),
        verbose=False,
    )
    assert res.rc == 0
    assert res.lane_id == "local"
    assert "hello-boxlane" in res.stdout


def test_fleet_snapshot_structure():
    snap = router.fleet_snapshot()
    assert "host" in snap
    assert "load_status" in snap["host"]
    assert "version" in snap
    assert "budgets" in snap
    assert "lanes" in snap and len(snap["lanes"]) >= 1
    assert "scenarios" in snap
    assert set(snap["scenarios"].keys()) == {"job", "browser", "docker", "long", "xlong"}
    assert len(snap["catalog"]) == 10


def test_altare_health_key_and_modal_slot_tuning():
    altare_drv = get_driver("altare")
    assert altare_drv is not None
    lane = {"id": "alt-1", "provider": "altare", "host": "node.altare.sh", "user": "root", "enabled": True}
    health.record("altare:alt-1", False, reason="unreachable", fail_ttl=60.0)
    ok, reason, _ = altare_drv.check_ready(lane)
    assert ok is False and "unreachable" in reason
    health.reset("altare:alt-1")

    modal_drv = get_driver("modal")
    assert modal_drv is not None
    assert modal_drv._max_slots({"job_slots": 4, "max_slots_per_profile": 8}) == 4


def test_e2b_daytona_codespaces_implement_advertised_ops():
    # Every driver advertising supports_pause / supports_prune must override base methods
    from boxlane.providers.base import ProviderDriver
    for kind in ("e2b", "daytona", "codespaces"):
        drv = get_driver(kind)
        assert drv is not None
        if drv.meta.supports_pause:
            assert type(drv).pause is not ProviderDriver.pause
        if drv.meta.supports_prune:
            assert type(drv).prune is not ProviderDriver.prune
