"""Tests for Boxlane multi-lane routing, capability filtering, failover cascade, and live execution."""
from __future__ import annotations

import pathlib
import shutil

from boxlane import config, health, router
from boxlane.providers import get_driver, list_drivers
from boxlane.providers.base import ProviderDriver, RunRequest, RunResult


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
    kinds = {p["kind"] for p in snap["catalog"]}
    assert kinds == {"ssh", "instabox", "modal", "freestyle", "simular", "codespaces", "altare", "e2b", "daytona", "local"}


def test_altare_health_key_and_modal_slot_tuning(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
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


def test_all_drivers_implement_advertised_ops():
    # Every registered driver advertising provision / pause / prune must override base methods
    drivers = list_drivers()
    assert len(drivers) == 10
    for drv in drivers:
        if drv.meta.supports_provision:
            assert type(drv).provision is not ProviderDriver.provision, f"{drv.meta.kind} missing provision()"
        if drv.meta.supports_pause:
            assert type(drv).pause is not ProviderDriver.pause, f"{drv.meta.kind} missing pause()"
        if drv.meta.supports_prune:
            assert type(drv).prune is not ProviderDriver.prune, f"{drv.meta.kind} missing prune()"


def test_detect_flags_combined_docker_and_browser_routes_to_docker_lane():
    assert router.detect_flags("docker compose up -d && npx playwright test") == (True, True)
    assert router.detect_flags("docker compose up -d && echo hi", explicit_browser=True) == (True, True)
    assert router.detect_flags("docker compose build && pytest -q") == (False, True)
    assert router.detect_flags("echo docker playwright") == (False, False)

    lanes = [
        {"id": "modal", "provider": "modal", "enabled": True, "supports_browser": True, "supports_docker": False, "max_timeout_sec": 840},
        {"id": "e2b", "provider": "e2b", "enabled": True, "supports_browser": True, "supports_docker": False, "max_timeout_sec": 1800},
        {"id": "local", "provider": "local", "enabled": True, "supports_browser": True, "supports_docker": True, "max_timeout_sec": 900, "spillover_max_load": 99.0, "min_free_ram_gib": 0.05},
    ]
    is_b, uses_d = router.detect_flags("docker compose up -d && npx playwright test")
    sim = router.simulate_route(lanes, is_browser=is_b, uses_docker=uses_d, timeout_sec=300)
    assert sim["selected_lane"] == "local"
    reasons = {s["lane_id"]: s["reason"] for s in sim["skipped"]}
    assert reasons["modal"] == "no Docker support"
    assert reasons["e2b"] == "no Docker support"


def test_providers_check_ready_enforces_same_cwd_and_sibling_selection(tmp_path: pathlib.Path, monkeypatch):
    from boxlane import security, slots

    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    repo_a.mkdir()
    repo_b.mkdir()

    # E2B multi-instance: repo_a busy on sb-1 -> check_ready routes directly to idle sibling sb-2
    e2b_drv = get_driver("e2b")
    e2b_lane = {"id": "e2b-pool", "provider": "e2b", "sandboxes": ["sb-1", "sb-2"], "job_slots": 2, "browser_slots": 1}
    security.save_credentials("e2b-e2b-pool", {"api_key": "e2b_test_123456789"})
    l_sb1 = slots.try_acquire_slot(
        lane_id="e2b-pool", provider="e2b", instance="sb-1", is_browser=False,
        job_slots=2, browser_slots=1, cwd=str(repo_a), cmd="pytest",
    )
    assert l_sb1 is not None
    try:
        ok, _, chosen = e2b_drv.check_ready(e2b_lane, is_browser=False, cwd=str(repo_a))
        assert ok is True and chosen == "sb-2"
        # Different repo can still use sb-1's 2nd job slot
        ok_b, _, chosen_b = e2b_drv.check_ready(e2b_lane, is_browser=False, cwd=str(repo_b))
        assert ok_b is True and chosen_b == "sb-1"
    finally:
        l_sb1.release()

    # Freestyle multi-VM: repo_a busy on fs-1 -> check_ready routes directly to idle sibling fs-2
    monkeypatch.setattr("boxlane.providers.freestyle._freestyle_bin", lambda: "/usr/local/bin/freestyle")
    fs_drv = get_driver("freestyle")
    fs_lane = {"id": "fs-pool", "provider": "freestyle", "vms": ["fs-1", "fs-2"], "job_slots": 2, "browser_slots": 1}
    security.save_credentials("freestyle-fs-pool", {"api_key": "fs_test_123456789"})
    l_fs1 = slots.try_acquire_slot(
        lane_id="fs-pool", provider="freestyle", instance="fs-1", is_browser=False,
        job_slots=2, browser_slots=1, cwd=str(repo_a), cmd="pytest",
    )
    assert l_fs1 is not None
    try:
        ok_fs, _, chosen_fs = fs_drv.check_ready(fs_lane, is_browser=False, cwd=str(repo_a))
        assert ok_fs is True and chosen_fs == "fs-2"
        # Different repo can still share fs-1's 2nd job slot
        ok_fs_b, _, chosen_fs_b = fs_drv.check_ready(fs_lane, is_browser=False, cwd=str(repo_b))
        assert ok_fs_b is True and chosen_fs_b == "fs-1"
        # When both VMs are busy on repo_a, check_ready reports unavailable
        l_fs2 = slots.try_acquire_slot(
            lane_id="fs-pool", provider="freestyle", instance="fs-2", is_browser=False,
            job_slots=2, browser_slots=1, cwd=str(repo_a), cmd="pytest",
        )
        assert l_fs2 is not None
        try:
            ok_none, _, inst_none = fs_drv.check_ready(fs_lane, is_browser=False, cwd=str(repo_a))
            assert ok_none is False and inst_none is None
        finally:
            l_fs2.release()
    finally:
        l_fs1.release()

    # Daytona, Codespaces, and Simular reject same-repo cwd when slot 1 is busy on that cwd
    monkeypatch.setattr("boxlane.providers.codespaces._gh_bin", lambda: "/usr/bin/gh")
    cases = [
        ("daytona", {"id": "dt-1", "provider": "daytona", "sandbox": "box-dt", "job_slots": 2, "browser_slots": 1}, "box-dt", {"api_key": "dtn_test_123456789"}),
        ("codespaces", {"id": "cs-1", "provider": "codespaces", "repo": "org/dev", "job_slots": 2, "browser_slots": 1}, "org/dev", {}),
        ("simular", {"id": "sim-1", "provider": "simular", "box": "main", "job_slots": 2, "browser_slots": 1}, "main", {"api_key": "sbx_test_123456789"}),
    ]
    for kind, lane, inst, creds in cases:
        drv = get_driver(kind)
        if creds:
            security.save_credentials(f"{kind}-{lane['id']}", creds)
        lease = slots.try_acquire_slot(
            lane_id=lane["id"], provider=kind, instance=inst, is_browser=False,
            job_slots=2, browser_slots=1, cwd=str(repo_a), cmd="pytest",
        )
        assert lease is not None
        try:
            ok_same, reason_same, _ = drv.check_ready(lane, is_browser=False, cwd=str(repo_a))
            assert ok_same is False and reason_same == "same-repo busy"
            ok_diff, _, inst_diff = drv.check_ready(lane, is_browser=False, cwd=str(repo_b))
            assert ok_diff is True and inst_diff == inst
        finally:
            lease.release()


def test_dispatch_retries_same_lane_instances_before_cascading(tmp_path: pathlib.Path, monkeypatch):
    from boxlane import security

    config.save_config({
        "version": 1,
        "lanes": [
            {"id": "e2b-pool", "provider": "e2b", "enabled": True, "sandboxes": ["sb-1", "sb-2"], "supports_browser": True, "supports_docker": False, "max_timeout_sec": 1800},
            {"id": "local", "provider": "local", "enabled": True, "supports_browser": True, "supports_docker": True, "max_timeout_sec": 900, "spillover_max_load": 99.0, "min_free_ram_gib": 0.05},
        ],
    })
    security.save_credentials("e2b-e2b-pool", {"api_key": "e2b_test_123456789"})
    e2b_drv = get_driver("e2b")

    # Scenario 1: sb-1 returns slot_busy, sb-2 succeeds -> stays on e2b-pool without cascading to local
    attempts: list[str | None] = []

    def fake_run_second_ok(lane, req, instance=None):
        attempts.append(instance)
        if instance == "sb-1":
            return RunResult(rc=health.EXIT_SLOT_BUSY, lane_id=lane["id"], provider="e2b", instance="sb-1", duration_sec=0.05, slot_busy=True, reason="sandbox busy")
        return RunResult(rc=0, lane_id=lane["id"], provider="e2b", instance=str(instance), duration_sec=0.1, stdout="ok-from-sb2")

    monkeypatch.setattr(e2b_drv, "run", fake_run_second_ok)
    res = router.dispatch(RunRequest(cmd="echo hi", workdir=tmp_path, capture_output=True), verbose=False)
    assert res.rc == 0
    assert res.lane_id == "e2b-pool"
    assert res.instance == "sb-2"
    assert attempts == ["sb-1", "sb-2"]

    # Scenario 2: both sb-1 and sb-2 return slot_busy -> tries both, then cascades to local
    attempts_all_busy: list[str | None] = []

    def fake_run_all_busy(lane, req, instance=None):
        attempts_all_busy.append(instance)
        return RunResult(rc=health.EXIT_SLOT_BUSY, lane_id=lane["id"], provider="e2b", instance=str(instance), duration_sec=0.05, slot_busy=True, reason="sandbox busy")

    monkeypatch.setattr(e2b_drv, "run", fake_run_all_busy)
    res2 = router.dispatch(RunRequest(cmd="echo cascaded", workdir=tmp_path, capture_output=True), verbose=False)
    assert res2.rc == 0
    assert res2.lane_id == "local"
    assert "cascaded" in res2.stdout
    assert attempts_all_busy == ["sb-1", "sb-2"]


def test_dispatch_exhausted_fleet_and_missing_pin_lane_logged(tmp_path: pathlib.Path):
    from boxlane import ledger

    config.save_config({
        "version": 1,
        "lanes": [
            {"id": "ssh-disabled", "provider": "ssh", "enabled": False, "host": "10.0.0.1"},
            {"id": "local", "provider": "local", "enabled": True, "spillover_max_load": 99.0, "min_free_ram_gib": 0.05},
        ],
    })

    # Missing pin_lane reports exact clear reason and logs rc=125 event
    res_pin = router.dispatch(
        RunRequest(cmd="pytest -q", workdir=tmp_path, capture_output=True),
        pin_lane="nonexistent",
        verbose=False,
    )
    assert res_pin.rc == 125
    assert res_pin.reason == "lane 'nonexistent' not found"
    assert "lane 'nonexistent' not found" in res_pin.stderr

    # Exhausted fleet (no local fallback, only lane disabled) logs rc=125 event with skipped reasons
    res_exh = router.dispatch(
        RunRequest(cmd="pytest -q", workdir=tmp_path, capture_output=True),
        allow_local_fallback=False,
        verbose=False,
    )
    assert res_exh.rc == 125

    events = ledger.read_events(limit=10)
    assert len(events) == 2
    assert events[0]["rc"] == 125 and events[0]["ok"] is False and events[0]["lane_id"] == "none"
    assert any(s["lane_id"] == "ssh-disabled" and s["reason"] == "disabled" for s in events[0]["skipped"])
    assert events[1]["rc"] == 125 and events[1]["ok"] is False and events[1]["pinned"] is True


def test_fleet_snapshot_partial_vs_full_degradation(tmp_path: pathlib.Path):
    from boxlane import security, slots

    config.save_config({
        "version": 1,
        "lanes": [
            {"id": "e2b-pool", "provider": "e2b", "enabled": True, "sandboxes": ["sb-1", "sb-2"], "job_slots": 2, "browser_slots": 1},
            {"id": "local", "provider": "local", "enabled": True},
        ],
    })
    security.save_credentials("e2b-e2b-pool", {"api_key": "e2b_test_123456789"})

    # 1 of 2 instances tripped, healthy sibling idle -> state remains "ready", partial degradation in ready_reason
    health.record("e2b:e2b-pool:sb-1", False, reason="timeout", fail_ttl=60.0)
    snap1 = router.fleet_snapshot()
    card1 = next(c for c in snap1["lanes"] if c["id"] == "e2b-pool")
    assert card1["state"] == "ready"
    assert "1/2" in card1["ready_reason"] and "degraded" in card1["ready_reason"]

    # 1 of 2 instances tripped, healthy sibling busy -> state remains "busy", partial degradation surfaced
    lease = slots.try_acquire_slot(
        lane_id="e2b-pool", provider="e2b", instance="sb-2", is_browser=False,
        job_slots=2, browser_slots=1, cwd=str(tmp_path), cmd="pytest",
    )
    assert lease is not None
    try:
        snap2 = router.fleet_snapshot()
        card2 = next(c for c in snap2["lanes"] if c["id"] == "e2b-pool")
        assert card2["state"] == "busy"
        assert "1/2" in card2["ready_reason"] and "degraded" in card2["ready_reason"]
    finally:
        lease.release()

    # All instances tripped -> state is "degraded"
    health.record("e2b:e2b-pool:sb-2", False, reason="unreachable", fail_ttl=60.0)
    snap3 = router.fleet_snapshot()
    card3 = next(c for c in snap3["lanes"] if c["id"] == "e2b-pool")
    assert card3["state"] == "degraded"


def test_fleet_snapshot_10_lane_io_memoization_and_scenario_equivalence(tmp_path: pathlib.Path, monkeypatch):
    from boxlane import ledger, security, slots
    from boxlane.providers import codespaces as cs_mod, freestyle as fs_mod, instabox as ib_mod

    lanes = [
        {"id": "instabox-1", "provider": "instabox", "enabled": True, "box": "ib-1", "supports_docker": True, "supports_browser": True, "max_timeout_sec": 600, "job_slots": 2, "browser_slots": 1},
        {"id": "instabox-2", "provider": "instabox", "enabled": True, "box": "ib-2", "supports_docker": True, "supports_browser": True, "max_timeout_sec": 600, "job_slots": 2, "browser_slots": 1},
        {"id": "modal", "provider": "modal", "enabled": True, "supports_docker": False, "supports_browser": True, "max_timeout_sec": 840, "job_slots": 8, "browser_slots": 8, "local_budget_usd_per_profile": 25.0},
        {"id": "freestyle", "provider": "freestyle", "enabled": True, "vms": ["fs-1", "fs-2"], "supports_docker": True, "supports_browser": True, "max_timeout_sec": 1200, "job_slots": 2, "browser_slots": 1, "monthly_vcpu_hrs_cap": 180.0, "docker_reserve_vcpu_hrs": 20.0},
        {"id": "simular", "provider": "simular", "enabled": True, "box": "main", "supports_docker": False, "supports_browser": True, "max_timeout_sec": 1200, "job_slots": 2, "browser_slots": 1},
        {"id": "codespaces", "provider": "codespaces", "enabled": True, "repo": "org/dev", "supports_docker": True, "supports_browser": True, "max_timeout_sec": 1800, "job_slots": 2, "browser_slots": 1},
        {"id": "altare", "provider": "altare", "enabled": True, "host": "node.altare.sh", "user": "root", "supports_docker": False, "supports_browser": False, "max_timeout_sec": 600, "job_slots": 1, "browser_slots": 0},
        {"id": "e2b", "provider": "e2b", "enabled": True, "sandboxes": ["sb-1", "sb-2"], "supports_docker": False, "supports_browser": True, "max_timeout_sec": 1800, "job_slots": 2, "browser_slots": 1},
        {"id": "daytona", "provider": "daytona", "enabled": True, "sandbox": "dt-1", "supports_docker": False, "supports_browser": True, "max_timeout_sec": 1200, "job_slots": 2, "browser_slots": 1},
        {"id": "local", "provider": "local", "enabled": True, "supports_docker": True, "supports_browser": True, "max_timeout_sec": 900, "job_slots": 2, "browser_slots": 1, "spillover_max_load": 99.0, "min_free_ram_gib": 0.05},
    ]
    config.save_config({"version": 1, "lanes": lanes})

    # Configure all 10 lanes so every lane exercises readiness, health, slots, and budget paths
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(ib_mod, "_instabox_bin", lambda: "/usr/bin/instabox")
    monkeypatch.setattr(fs_mod, "_freestyle_bin", lambda: "/usr/bin/freestyle")
    monkeypatch.setattr(cs_mod, "_gh_bin", lambda: "/usr/bin/gh")
    monkeypatch.setattr(get_driver("instabox"), "_get_info", lambda lane, **kw: ({"remaining_minutes": 45}, ""))
    security.save_credentials("modal-modal", {"token_id": "ak-123456", "token_secret": "as-123456"})
    security.save_credentials("freestyle-freestyle", {"api_key": "fs_123456"})
    security.save_credentials("simular-simular", {"api_key": "sbx_123456"})
    security.save_credentials("e2b-e2b", {"api_key": "e2b_123456"})
    security.save_credentials("daytona-daytona", {"api_key": "dtn_123456"})

    # Put freestyle in its Docker-only reserve band (165 of 180 vCPU-hrs) and trip instabox-1
    # so simulation cascades across multiple lanes and exercises Freestyle's Docker reserve branch.
    ledger.record_usage("freestyle", {"vm": "fs-1", "vcpu_hrs": 165.0})
    health.record("instabox:instabox-1:ib-1", False, reason="cooldown", fail_ttl=60.0)

    counts = {"flocks": 0, "health": 0, "usage": 0}
    orig_flocks = slots.read_proc_flocks
    orig_health = health._load_unlocked
    orig_usage = ledger.sum_usage

    def _spy_flocks():
        counts["flocks"] += 1
        return orig_flocks()

    def _spy_health():
        counts["health"] += 1
        return orig_health()

    def _spy_usage(*args, **kwargs):
        counts["usage"] += 1
        return orig_usage(*args, **kwargs)

    monkeypatch.setattr(slots, "read_proc_flocks", _spy_flocks)
    monkeypatch.setattr(health, "_load_unlocked", _spy_health)
    monkeypatch.setattr(ledger, "sum_usage", _spy_usage)

    # 1. Measure memoized fleet_snapshot()
    snap = router.fleet_snapshot()
    memo_counts = dict(counts)

    # 2. Measure unmemoized baseline (lane-card check_ready + 5 unmemoized simulate_route calls)
    counts = {"flocks": 0, "health": 0, "usage": 0}
    orig_flocks()
    counts["flocks"] += 1
    orig_health()
    counts["health"] += 1
    for lane in lanes:
        drv = get_driver(lane["provider"])
        drv.budget_status(lane)
        router._call_check_ready(drv, lane, is_browser=False, uses_docker=False, cwd="", non_blocking=True)
    unmemo_scenarios = {
        "job": router.simulate_route(lanes, is_browser=False, uses_docker=False, timeout_sec=300, non_blocking=True),
        "browser": router.simulate_route(lanes, is_browser=True, uses_docker=False, timeout_sec=300, non_blocking=True),
        "docker": router.simulate_route(lanes, is_browser=False, uses_docker=True, timeout_sec=300, non_blocking=True),
        "long": router.simulate_route(lanes, is_browser=False, uses_docker=False, timeout_sec=720, non_blocking=True),
        "xlong": router.simulate_route(lanes, is_browser=False, uses_docker=False, timeout_sec=1000, non_blocking=True),
    }
    unmemo_counts = dict(counts)

    # Memoized snapshot must match unmemoized simulate_route decisions on every scenario
    import re

    def _norm_scen(s: dict) -> dict:
        return {
            **s,
            "skipped": [
                {**x, "reason": re.sub(r"\(cooldown \d+s\)", "(cooldown Xs)", str(x.get("reason", "")))}
                for x in s.get("skipped", [])
            ],
        }

    assert {k: _norm_scen(v) for k, v in snap["scenarios"].items()} == {k: _norm_scen(v) for k, v in unmemo_scenarios.items()}
    assert snap["scenarios"]["job"]["selected_lane"] == "instabox-2"
    assert snap["scenarios"]["xlong"]["selected_lane"] == "simular"
    # Freestyle is in Docker reserve: skipped for non-docker xlong, but usable for docker when instabox-2 is busy
    lease_ib2 = slots.try_acquire_slot(
        lane_id="instabox-2", provider="instabox", instance="ib-2", is_browser=True,
        job_slots=2, browser_slots=1, cwd=str(tmp_path), cmd="playwright test",
    )
    assert lease_ib2 is not None
    try:
        snap_docker = router.fleet_snapshot()
        assert snap_docker["scenarios"]["docker"]["selected_lane"] == "freestyle"
    finally:
        lease_ib2.release()

    # I/O amplification guarantees:
    assert memo_counts["flocks"] <= 2, f"expected <=2 read_proc_flocks calls, got {memo_counts['flocks']}"
    assert unmemo_counts["flocks"] >= 14
    assert memo_counts["health"] == 1, f"expected 1 health._load_unlocked call, got {memo_counts['health']}"
    assert unmemo_counts["health"] >= 14
    combined_memo = memo_counts["health"] + memo_counts["usage"]
    combined_unmemo = unmemo_counts["health"] + unmemo_counts["usage"]
    reduction = 1.0 - (combined_memo / combined_unmemo)
    assert reduction > 0.70, f"expected >70% reduction in health+usage reads, got {reduction:.1%} ({memo_counts} vs {unmemo_counts})"


def test_dispatch_infra_error_retries_healthy_sibling_before_cascading(tmp_path: pathlib.Path, monkeypatch):
    from boxlane import security

    # 1. E2B 2-instance pool: sb-1 fails with infra_error -> retries healthy sibling sb-2 without cascading
    config.save_config({
        "version": 1,
        "lanes": [
            {"id": "e2b-pool", "provider": "e2b", "enabled": True, "sandboxes": ["sb-1", "sb-2"], "supports_browser": True, "supports_docker": False, "max_timeout_sec": 1800},
            {"id": "local", "provider": "local", "enabled": True, "supports_browser": True, "supports_docker": True, "max_timeout_sec": 900, "spillover_max_load": 99.0, "min_free_ram_gib": 0.05},
        ],
    })
    security.save_credentials("e2b-e2b-pool", {"api_key": "e2b_test_123456789"})
    e2b_drv = get_driver("e2b")

    attempts: list[str | None] = []

    def fake_e2b_first_infra_fail(lane, req, instance=None):
        attempts.append(instance)
        if instance == "sb-1":
            health.record(f"e2b:{lane['id']}:sb-1", False, reason="sandbox timeout", fail_ttl=60.0)
            return RunResult(
                rc=health.EXIT_INFRA_UNAVAILABLE,
                lane_id=lane["id"],
                provider="e2b",
                instance="sb-1",
                duration_sec=0.05,
                infra_error=True,
                reason="sandbox timeout",
            )
        return RunResult(
            rc=0,
            lane_id=lane["id"],
            provider="e2b",
            instance=str(instance),
            duration_sec=0.1,
            stdout="ok-from-sibling-sb2",
        )

    monkeypatch.setattr(e2b_drv, "run", fake_e2b_first_infra_fail)
    res = router.dispatch(RunRequest(cmd="echo hi", workdir=tmp_path, capture_output=True), verbose=False)
    assert res.rc == 0
    assert res.lane_id == "e2b-pool"
    assert res.instance == "sb-2"
    assert res.stdout == "ok-from-sibling-sb2"
    assert attempts == ["sb-1", "sb-2"]
    assert any(s["lane_id"] == "e2b-pool" and "sb-1" in s["reason"] and "sandbox timeout" in s["reason"] for s in res.skipped)

    # 2. Both siblings fail with infra_error -> tries both, records both, cascades cleanly to local
    health.reset_prefix("e2b:e2b-pool:")
    attempts_both: list[str | None] = []

    def fake_e2b_both_fail(lane, req, instance=None):
        attempts_both.append(instance)
        health.record(f"e2b:{lane['id']}:{instance}", False, reason=f"{instance} unreachable", fail_ttl=60.0)
        return RunResult(
            rc=health.EXIT_INFRA_UNAVAILABLE,
            lane_id=lane["id"],
            provider="e2b",
            instance=str(instance),
            duration_sec=0.05,
            infra_error=True,
            reason=f"{instance} unreachable",
        )

    monkeypatch.setattr(e2b_drv, "run", fake_e2b_both_fail)
    res2 = router.dispatch(RunRequest(cmd="echo cascaded-infra", workdir=tmp_path, capture_output=True), verbose=False)
    assert res2.rc == 0
    assert res2.lane_id == "local"
    assert "cascaded-infra" in res2.stdout
    assert attempts_both == ["sb-1", "sb-2"]
    assert any("sb-1" in s["reason"] for s in res2.skipped)
    assert any("sb-2" in s["reason"] for s in res2.skipped)

    # 3. Pre-tripped sibling sb-2 is skipped -> cascades immediately after sb-1 fails
    health.reset_prefix("e2b:e2b-pool:")
    health.record("e2b:e2b-pool:sb-2", False, reason="already down", fail_ttl=60.0)
    attempts_tripped: list[str | None] = []

    def fake_e2b_only_sb1(lane, req, instance=None):
        attempts_tripped.append(instance)
        health.record(f"e2b:{lane['id']}:{instance}", False, reason="sb1 died", fail_ttl=60.0)
        return RunResult(
            rc=health.EXIT_INFRA_UNAVAILABLE,
            lane_id=lane["id"],
            provider="e2b",
            instance=str(instance),
            duration_sec=0.05,
            infra_error=True,
            reason="sb1 died",
        )

    monkeypatch.setattr(e2b_drv, "run", fake_e2b_only_sb1)
    res3 = router.dispatch(RunRequest(cmd="echo skip-tripped-sibling", workdir=tmp_path, capture_output=True), verbose=False)
    assert res3.rc == 0
    assert res3.lane_id == "local"
    assert attempts_tripped == ["sb-1"]

    # 4. Freestyle 2-VM pool: vm-1 infra_error -> retries vm-2 before cascading
    monkeypatch.setattr("boxlane.providers.freestyle._freestyle_bin", lambda: "/usr/local/bin/freestyle")
    config.save_config({
        "version": 1,
        "lanes": [
            {"id": "fs-pool", "provider": "freestyle", "enabled": True, "vms": ["vm-1", "vm-2"], "supports_browser": True, "supports_docker": True, "max_timeout_sec": 1200},
            {"id": "local", "provider": "local", "enabled": True, "supports_browser": True, "supports_docker": True, "max_timeout_sec": 900, "spillover_max_load": 99.0, "min_free_ram_gib": 0.05},
        ],
    })
    security.save_credentials("freestyle-fs-pool", {"api_key": "fs_test_123456789"})
    fs_drv = get_driver("freestyle")
    fs_attempts: list[str | None] = []

    def fake_fs_failover(lane, req, instance=None):
        fs_attempts.append(instance)
        if instance == "vm-1":
            health.record(f"freestyle:{lane['id']}:vm-1", False, reason="vm start timeout", fail_ttl=60.0)
            return RunResult(
                rc=health.EXIT_INFRA_UNAVAILABLE,
                lane_id=lane["id"],
                provider="freestyle",
                instance="vm-1",
                duration_sec=0.05,
                infra_error=True,
                reason="vm start timeout",
            )
        return RunResult(
            rc=0,
            lane_id=lane["id"],
            provider="freestyle",
            instance=str(instance),
            duration_sec=0.1,
            stdout="ok-from-vm2",
        )

    monkeypatch.setattr(fs_drv, "run", fake_fs_failover)
    res_fs = router.dispatch(RunRequest(cmd="echo fs-ok", workdir=tmp_path, capture_output=True), verbose=False)
    assert res_fs.rc == 0
    assert res_fs.lane_id == "fs-pool"
    assert res_fs.instance == "vm-2"
    assert fs_attempts == ["vm-1", "vm-2"]


def test_simulate_route_pinned_and_unroutable_reasons():
    lanes = [
        {"id": "ssh-disabled", "provider": "ssh", "enabled": False, "host": "10.0.0.1", "supports_browser": True, "supports_docker": True, "max_timeout_sec": 600},
        {"id": "altare", "provider": "altare", "enabled": True, "host": "node.altare.sh", "supports_browser": False, "supports_docker": False, "max_timeout_sec": 600},
        {"id": "modal", "provider": "modal", "enabled": True, "supports_browser": True, "supports_docker": False, "max_timeout_sec": 840},
        {"id": "local", "provider": "local", "enabled": True, "supports_browser": True, "supports_docker": True, "max_timeout_sec": 900, "spillover_max_load": 99.0, "min_free_ram_gib": 0.05},
    ]

    # 1. Missing pinned lane
    sim_missing = router.simulate_route(lanes, pin_lane="ghost-lane")
    assert sim_missing["selected_lane"] is None
    assert sim_missing["pinned"] is True
    assert sim_missing["skipped"] == []
    assert sim_missing["reason"] == "lane 'ghost-lane' not found"

    # 2. Disabled pinned lane
    sim_disabled = router.simulate_route(lanes, pin_lane="ssh-disabled")
    assert sim_disabled["selected_lane"] is None
    assert sim_disabled["pinned"] is True
    assert sim_disabled["reason"] == "ssh-disabled: disabled"
    assert sim_disabled["skipped"] == [
        {"stage": 1, "lane_id": "ssh-disabled", "provider": "ssh", "reason": "disabled"}
    ]

    # 3. Incompatible pinned lane (browser on non-browser lane)
    sim_incompat = router.simulate_route(lanes, is_browser=True, pin_lane="altare")
    assert sim_incompat["selected_lane"] is None
    assert sim_incompat["pinned"] is True
    assert sim_incompat["reason"] == "altare: no browser support"
    assert sim_incompat["skipped"] == [
        {"stage": 2, "lane_id": "altare", "provider": "altare", "reason": "no browser support"}
    ]

    # 4. Incompatible pinned lane (timeout exceeded)
    sim_timeout = router.simulate_route(lanes, timeout_sec=1000, pin_lane="modal")
    assert sim_timeout["selected_lane"] is None
    assert sim_timeout["reason"] == "modal: timeout 1000s > 840s"
    assert sim_timeout["skipped"] == [
        {"stage": 3, "lane_id": "modal", "provider": "modal", "reason": "timeout 1000s > 840s"}
    ]

    # 5. Successful route has empty reason
    sim_ok = router.simulate_route(lanes, pin_lane="local")
    assert sim_ok["selected_lane"] == "local"
    assert sim_ok["pinned"] is True
    assert sim_ok["reason"] == ""
    assert sim_ok["skipped"] == []

    # 6. No eligible lane with allow_local=False reports clear failure reason
    sim_no_local = router.simulate_route(lanes, is_browser=True, uses_docker=True, allow_local=False)
    assert sim_no_local["selected_lane"] is None
    assert sim_no_local["reason"] == "local: local fallback disabled"
    assert any(s["lane_id"] == "local" and s["reason"] == "local fallback disabled" for s in sim_no_local["skipped"])



