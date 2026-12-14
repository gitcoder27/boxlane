"""Round-3 engine tests: sync containment/portability, quote-aware ledger, Modal/browser router, and safe migration."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import pathlib
import stat
import subprocess
import tarfile
from typing import Any

import pytest

from boxlane import config, health, ledger, migrate, paths, router, security, slots, sync
from boxlane.providers import get_driver
from boxlane.providers.base import RunRequest, RunResult


# ---------------------------------------------------------------------------
# 1. sync.py: git-mode symlink containment, portable sha256, pull safety
# ---------------------------------------------------------------------------


def test_sync_git_mode_blocks_escaping_symlinks_in_files_and_tarballs(tmp_path: pathlib.Path):
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP_SECRET_DATA\n", encoding="utf-8")
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "leak.txt").write_text("LEAK\n", encoding="utf-8")

    repo = tmp_path / "git-repo"
    (repo / "src").mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)

    (repo / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
    (repo / "src" / "untracked.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "safe_link").symlink_to("src/app.py")
    (repo / "escape_tracked").symlink_to(outside_secret)
    (repo / "escape_untracked").symlink_to(outside_secret)
    (repo / "escape_dir").symlink_to(outside_dir)
    (repo / "dangling_outside").symlink_to(tmp_path / "nonexistent_outside.txt")
    (repo / "dangling_rel_outside").symlink_to("../../outside_missing.txt")

    subprocess.run(
        ["git", "-C", str(repo), "add", "src/app.py", "safe_link", "escape_tracked", "dangling_outside"],
        check=True,
    )

    files = sync.collect_workspace_files(repo)
    assert "src/app.py" in files
    assert "src/untracked.py" in files
    assert "safe_link" in files
    for forbidden in ("escape_tracked", "escape_untracked", "escape_dir", "dangling_outside", "dangling_rel_outside"):
        assert forbidden not in files

    tar_bytes, count = sync.build_sync_tar_bytes(repo)
    assert count == len(files)
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        names = set(tf.getnames())
    assert {"src/app.py", "src/untracked.py", "safe_link"} <= names
    assert names.isdisjoint({"escape_tracked", "escape_untracked", "escape_dir", "dangling_outside", "dangling_rel_outside"})

    tar_path, count_disk, _size = sync.build_sync_tarball(repo)
    try:
        assert count_disk == len(files)
        with tarfile.open(tar_path, mode="r:gz") as tf:
            disk_names = set(tf.getnames())
        assert disk_names == names
    finally:
        pathlib.Path(tar_path).unlink(missing_ok=True)


def test_sync_remote_exec_script_portable_sha256_fallbacks(tmp_path: pathlib.Path):
    remote_dir = tmp_path / "remote"
    remote_dir.mkdir()
    pkg_json = '{"name":"portable-demo"}\n'
    pkg_lock = '{"lockfileVersion":3}\n'
    pyproj = '[project]\nname="portable-demo"\n'
    uv_lock = "version = 1\n"
    (remote_dir / "package.json").write_text(pkg_json, encoding="utf-8")
    (remote_dir / "package-lock.json").write_text(pkg_lock, encoding="utf-8")
    (remote_dir / "pyproject.toml").write_text(pyproj, encoding="utf-8")
    (remote_dir / "uv.lock").write_text(uv_lock, encoding="utf-8")

    expected_node_hash = hashlib.sha256((pkg_json + pkg_lock).encode("utf-8")).hexdigest()
    expected_py_hash = hashlib.sha256((pyproj + uv_lock).encode("utf-8")).hexdigest()

    script = sync.build_remote_exec_script(
        str(remote_dir),
        "echo ok",
        install_mode="auto",
        cache_root=str(tmp_path / "caches"),
    )
    assert "_bl_sha256()" in script
    assert "shasum -a 256" in script
    assert "openssl dgst -sha256" in script
    assert "| _bl_sha256" in script

    # Place shims in isolated $HOME/.local/bin (prepended to PATH by the script)
    fake_bin = pathlib.Path(os.environ["HOME"]) / ".local" / "bin"
    fake_bin.mkdir(parents=True, exist_ok=True)
    for tool_name, target_dir in (("npm", "node_modules"), ("uv", ".venv/bin")):
        shim = fake_bin / tool_name
        shim.write_text(f"#!/bin/sh\nmkdir -p {target_dir}\nexit 0\n", encoding="utf-8")
        shim.chmod(0o755)

    # Provide a BSD/macOS-style `shasum` shim supporting `-a 256`
    shasum_shim = fake_bin / "shasum"
    shasum_shim.write_text(
        "#!/usr/bin/env python3\n"
        "import hashlib, sys\n"
        "assert sys.argv[1:3] == ['-a', '256'], sys.argv\n"
        "data = sys.stdin.buffer.read()\n"
        "print(f'{hashlib.sha256(data).hexdigest()}  -')\n",
        encoding="utf-8",
    )
    shasum_shim.chmod(0o755)

    # 1. Hide GNU `sha256sum` -> must fall back cleanly to `shasum -a 256`
    hide_sha256sum = (
        'command() { if [ "${1:-}" = "-v" ] && [ "${2:-}" = "sha256sum" ]; then return 1; fi; builtin command "$@"; }\n'
    )
    proc_bsd = subprocess.run(
        ["bash", "-s"],
        input=hide_sha256sum + script,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc_bsd.returncode == 0, proc_bsd.stderr
    assert (remote_dir / ".boxlane-node-hash").read_text(encoding="utf-8") == expected_node_hash
    assert (remote_dir / ".boxlane-py-hash").read_text(encoding="utf-8") == expected_py_hash

    # 2. Hide both `sha256sum` and `shasum` -> must fall back cleanly to `openssl dgst -sha256`
    (remote_dir / ".boxlane-node-hash").unlink()
    (remote_dir / ".boxlane-py-hash").unlink()
    openssl_shim = fake_bin / "openssl"
    openssl_shim.write_text(
        "#!/usr/bin/env python3\n"
        "import hashlib, sys\n"
        "assert sys.argv[1:3] == ['dgst', '-sha256'], sys.argv\n"
        "data = sys.stdin.buffer.read()\n"
        "print(f'SHA2-256(stdin)= {hashlib.sha256(data).hexdigest()}')\n",
        encoding="utf-8",
    )
    openssl_shim.chmod(0o755)

    hide_both = (
        'command() { if [ "${1:-}" = "-v" ] && { [ "${2:-}" = "sha256sum" ] || [ "${2:-}" = "shasum" ]; }; '
        'then return 1; fi; builtin command "$@"; }\n'
    )
    proc_ossl = subprocess.run(
        ["bash", "-s"],
        input=hide_both + script,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc_ossl.returncode == 0, proc_ossl.stderr
    assert (remote_dir / ".boxlane-node-hash").read_text(encoding="utf-8") == expected_node_hash
    assert (remote_dir / ".boxlane-py-hash").read_text(encoding="utf-8") == expected_py_hash


def test_sync_unpack_pull_tar_traversal_guards_and_corrupt_archive_resilience(tmp_path: pathlib.Path):
    dest_root = tmp_path / "workspace"
    dest_root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    (dest_root / "sym_escape").symlink_to(outside_dir)

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for idx, payload in enumerate((b"bad1", b"bad2", b"bad3", b"good-rel", b"good-abs")):
            ti = tarfile.TarInfo(f"pull_{idx}")
            ti.size = len(payload)
            tf.addfile(ti, io.BytesIO(payload))
    valid_tar = buf.getvalue()

    abs_target = tmp_path / "explicit-abs" / "report.txt"
    specs = [
        ("a.txt", "../escape1.txt"),
        ("b.txt", "nested/../../escape2.txt"),
        ("c.txt", "sym_escape/escape3.txt"),
        ("d.txt", "artifacts/ok.txt"),
        ("e.txt", str(abs_target)),
    ]
    extracted = sync.unpack_pull_tar(valid_tar, dest_root, specs)
    assert extracted == 2
    assert not (tmp_path / "escape1.txt").exists()
    assert not (tmp_path / "escape2.txt").exists()
    assert not (outside_dir / "escape3.txt").exists()
    assert (dest_root / "artifacts" / "ok.txt").read_text(encoding="utf-8") == "good-rel"
    assert abs_target.read_text(encoding="utf-8") == "good-abs"

    # Corrupt, truncated, and non-gzip bytes return 0 cleanly without crashing
    for broken in (b"", b"not-a-gzip-archive", valid_tar[: max(1, len(valid_tar) // 2)]):
        assert sync.unpack_pull_tar(broken, dest_root, [("d.txt", "artifacts/broken.txt")]) == 0
        b64_broken = base64.b64encode(broken).decode("ascii")
        assert sync.unpack_pull_base64(b64_broken, dest_root, [("d.txt", "artifacts/broken.txt")]) == 0
    assert not (dest_root / "artifacts" / "broken.txt").exists()


# ---------------------------------------------------------------------------
# 2. ledger.py: quote-aware _command_segments & workload detection
# ---------------------------------------------------------------------------


def test_ledger_quote_aware_command_segments_and_classification():
    # Quoted delimiters & command names must NOT cause false Docker or Browser classification
    assert ledger.detect_workload_flags('pytest -k "foo; docker"') == (False, False)
    assert ledger.classify_workload('pytest -k "foo; docker"') == "test"

    assert ledger.detect_workload_flags("vitest -t 'build && docker'") == (False, False)
    assert ledger.classify_workload("vitest -t 'build && docker'") == "test"

    assert ledger.detect_workload_flags("echo 'docker compose up' && pytest -q") == (False, False)
    assert ledger.classify_workload("echo 'docker compose up' && pytest -q") == "test"

    assert ledger.detect_workload_flags('echo "a; npx playwright test"') == (False, False)
    assert ledger.classify_workload('echo "a; npx playwright test"') == "job"

    assert ledger.detect_workload_flags('pytest -k "foo | docker"') == (False, False)
    assert ledger.detect_workload_flags(r'echo "escaped \" ; docker compose up"') == (False, False)
    assert ledger.detect_workload_flags(r"pytest -k foo\;docker") == (False, False)
    assert ledger.detect_workload_flags("FOO='a; docker' pytest -q") == (False, False)
    assert ledger.classify_workload("FOO='a; docker' pytest -q") == "test"

    # Shell wrappers preserve inner quoting cleanly
    assert ledger.detect_workload_flags('bash -lc \'pytest -k "foo; docker"\'') == (False, False)
    assert ledger.detect_workload_flags('sh -c "pytest -k \\"foo; docker\\""') == (False, False)

    # Real unquoted segments across &&, ||, ;, |, and \n still classify accurately
    assert ledger.detect_workload_flags("pytest -q && docker compose up") == (False, True)
    assert ledger.classify_workload("pytest -q && docker compose up") == "docker"
    assert ledger.detect_workload_flags("echo hi | docker run -i alpine cat") == (False, True)
    assert ledger.detect_workload_flags("false || docker ps") == (False, True)
    assert ledger.detect_workload_flags("echo hi\ndocker compose up && npx playwright test") == (True, True)
    assert ledger.detect_workload_flags("bash -lc 'pytest -q && docker compose up'") == (False, True)
    assert ledger.detect_workload_flags("bash -lc 'pytest -q' && docker ps") == (False, True)


# ---------------------------------------------------------------------------
# 3. router.py: Modal per-profile memoization, browser_slots=0 & zero phantom probes
# ---------------------------------------------------------------------------


def test_router_modal_per_profile_memoized_snapshot_simulate_and_dispatch(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    fake_home = pathlib.Path(os.environ["HOME"])
    (fake_home / ".modal.toml").write_text(
        '[prof1]\ntoken_id = "ak-p1"\ntoken_secret = "as-p1"\nactive = true\n\n'
        '[prof2]\ntoken_id = "ak-p2"\ntoken_secret = "as-p2"\n',
        encoding="utf-8",
    )

    lanes = [
        {
            "id": "m1",
            "provider": "modal",
            "enabled": True,
            "app_name": "boxlane-offload",
            "supports_browser": True,
            "supports_docker": False,
            "max_timeout_sec": 840,
            "job_slots": 8,
            "browser_slots": 8,
            "local_budget_usd_per_profile": 25.0,
        },
        {
            "id": "local",
            "provider": "local",
            "enabled": True,
            "supports_browser": True,
            "supports_docker": True,
            "max_timeout_sec": 900,
            "job_slots": 2,
            "browser_slots": 1,
            "spillover_max_load": 99.0,
            "min_free_ram_gib": 0.05,
        },
    ]
    config.save_config({"version": 1, "lanes": lanes})

    # 1. Trip only prof1 -> fleet_snapshot() and simulate_route() both skip prof1 and select prof2
    health.record("modal:m1:prof1", False, reason="prof1 auth expired", fail_ttl=60.0)
    snap1 = router.fleet_snapshot()
    m_card1 = next(c for c in snap1["lanes"] if c["id"] == "m1")
    assert m_card1["state"] == "ready"
    assert "1/2" in m_card1["ready_reason"] and "degraded" in m_card1["ready_reason"]
    assert snap1["scenarios"]["job"]["selected_lane"] == "m1"
    assert snap1["scenarios"]["job"]["instance"] == "prof2"
    assert snap1["scenarios"]["browser"]["selected_lane"] == "m1"
    assert snap1["scenarios"]["browser"]["instance"] == "prof2"

    sim1 = router.simulate_route(lanes, is_browser=False, uses_docker=False, timeout_sec=300)
    assert sim1["selected_lane"] == "m1"
    assert sim1["instance"] == "prof2"

    # 2. Trip prof2 as well -> fleet_snapshot() reports degraded and both memoized & direct routes cascade to local
    health.record("modal:m1:prof2", False, reason="prof2 quota exceeded", fail_ttl=60.0)
    snap2 = router.fleet_snapshot()
    m_card2 = next(c for c in snap2["lanes"] if c["id"] == "m1")
    assert m_card2["state"] == "degraded"
    assert snap2["scenarios"]["job"]["selected_lane"] == "local"
    m1_skip_memo = next(s for s in snap2["scenarios"]["job"]["skipped"] if s["lane_id"] == "m1")
    assert "prof2 quota exceeded" in m1_skip_memo["reason"]

    sim2 = router.simulate_route(lanes, is_browser=False, uses_docker=False, timeout_sec=300)
    assert sim2["selected_lane"] == "local"
    m1_skip_direct = next(s for s in sim2["skipped"] if s["lane_id"] == "m1")
    assert "prof2 quota exceeded" in m1_skip_direct["reason"]

    # 3. End-to-end dispatch failover: prof1 infra failure trips modal:m1:prof1 and retries healthy prof2
    health.reset_prefix("modal:m1:")
    modal_drv = get_driver("modal")
    assert modal_drv is not None
    attempts: list[str | None] = []

    def fake_modal_run(lane: dict[str, Any], req: RunRequest, instance: str | None = None) -> RunResult:
        attempts.append(instance)
        if instance == "prof1":
            health.record(f"modal:{lane['id']}:prof1", False, reason="prof1 401", fail_ttl=60.0)
            return RunResult(
                rc=health.EXIT_INFRA_UNAVAILABLE,
                lane_id=lane["id"],
                provider="modal",
                instance="prof1",
                duration_sec=0.05,
                infra_error=True,
                reason="prof1 401",
            )
        return RunResult(
            rc=0,
            lane_id=lane["id"],
            provider="modal",
            instance=str(instance),
            duration_sec=0.1,
            stdout="ok-from-prof2",
        )

    monkeypatch.setattr(modal_drv, "run", fake_modal_run)
    res = router.dispatch(RunRequest(cmd="pytest -q", workdir=tmp_path, capture_output=True), verbose=False)
    assert res.rc == 0
    assert res.lane_id == "m1"
    assert res.instance == "prof2"
    assert res.stdout == "ok-from-prof2"
    assert attempts == ["prof1", "prof2"]


def test_router_browser_slots_zero_skipped_cleanly_on_non_modal_lanes(monkeypatch: pytest.MonkeyPatch):
    lanes = [
        {
            "id": "e2b-no-browser-slots",
            "provider": "e2b",
            "enabled": True,
            "sandboxes": ["sb-1", "sb-2"],
            "supports_browser": True,
            "supports_docker": False,
            "max_timeout_sec": 1800,
            "job_slots": 2,
            "browser_slots": 0,
        },
        {
            "id": "altare-no-browser",
            "provider": "altare",
            "enabled": True,
            "host": "node.altare.sh",
            "user": "root",
            "supports_browser": False,
            "supports_docker": False,
            "max_timeout_sec": 600,
            "job_slots": 1,
            "browser_slots": 0,
        },
        {
            "id": "local",
            "provider": "local",
            "enabled": True,
            "supports_browser": True,
            "supports_docker": True,
            "max_timeout_sec": 900,
            "job_slots": 2,
            "browser_slots": 1,
            "spillover_max_load": 99.0,
            "min_free_ram_gib": 0.05,
        },
    ]
    security.save_credentials("e2b-e2b-no-browser-slots", {"api_key": "e2b_test_123456"})

    # lane_skip_reason distinguishes supports_browser=False vs browser_slots=0
    assert (
        router.lane_skip_reason(lanes[0], is_browser=True, uses_docker=False, timeout_sec=300)
        == "no browser slots configured"
    )
    assert router.lane_skip_reason(lanes[0], is_browser=False, uses_docker=False, timeout_sec=300) is None
    assert (
        router.lane_skip_reason(lanes[1], is_browser=True, uses_docker=False, timeout_sec=300)
        == "no browser support"
    )

    # Modal uses job_slots for browser containers and is NOT rejected when browser_slots=0
    modal_lane = {
        "id": "modal-b",
        "provider": "modal",
        "enabled": True,
        "supports_browser": True,
        "supports_docker": False,
        "max_timeout_sec": 840,
        "job_slots": 4,
        "browser_slots": 0,
    }
    assert router.lane_skip_reason(modal_lane, is_browser=True, uses_docker=False, timeout_sec=300) is None

    # simulate_route skips e2b-no-browser-slots cleanly for browser workloads, but selects it for normal jobs
    sim_browser = router.simulate_route(lanes, is_browser=True, uses_docker=False, timeout_sec=300)
    assert sim_browser["selected_lane"] == "local"
    reasons = {s["lane_id"]: s["reason"] for s in sim_browser["skipped"]}
    assert reasons["e2b-no-browser-slots"] == "no browser slots configured"
    assert reasons["altare-no-browser"] == "no browser support"

    sim_job = router.simulate_route(lanes, is_browser=False, uses_docker=False, timeout_sec=300)
    assert sim_job["selected_lane"] == "e2b-no-browser-slots"

    # _slot_accepts and _pick_untried_instance reject browser_total == 0 / browser_slots == 0
    sinfo_zero = {"any_busy": False, "browser_busy": 0, "browser_total": 0, "job_busy": 0, "job_total": 2}
    assert router._slot_accepts(sinfo_zero, is_browser=True, exclusive_browser=True) is False
    assert router._slot_accepts(sinfo_zero, is_browser=True, exclusive_browser=False) is False
    assert router._slot_accepts(sinfo_zero, is_browser=False, exclusive_browser=True) is True

    e2b_drv = get_driver("e2b")
    assert router._pick_untried_instance(
        e2b_drv, lanes[0], ["sb-1", "sb-2"], is_browser=True, uses_docker=False, cwd=""
    ) is None
    assert router._pick_untried_instance(
        e2b_drv, lanes[0], ["sb-1", "sb-2"], is_browser=False, uses_docker=False, cwd=""
    ) == "sb-1"


def test_router_fleet_snapshot_zero_phantom_modal_browser_lock_probes(monkeypatch: pytest.MonkeyPatch):
    fake_home = pathlib.Path(os.environ["HOME"])
    (fake_home / ".modal.toml").write_text(
        '[prof1]\ntoken_id = "ak-p1"\ntoken_secret = "as-p1"\nactive = true\n\n'
        '[prof2]\ntoken_id = "ak-p2"\ntoken_secret = "as-p2"\n',
        encoding="utf-8",
    )
    config.save_config({
        "version": 1,
        "lanes": [
            {
                "id": "modal-pool",
                "provider": "modal",
                "enabled": True,
                "supports_browser": True,
                "supports_docker": False,
                "max_timeout_sec": 840,
                "job_slots": 8,
                "browser_slots": 8,
            },
            {
                "id": "modal-nobrowser",
                "provider": "modal",
                "enabled": True,
                "supports_browser": False,
                "supports_docker": False,
                "max_timeout_sec": 840,
                "job_slots": 4,
                "browser_slots": 0,
            },
            {
                "id": "local",
                "provider": "local",
                "enabled": True,
                "supports_browser": True,
                "supports_docker": True,
                "max_timeout_sec": 900,
                "job_slots": 2,
                "browser_slots": 1,
                "spillover_max_load": 99.0,
                "min_free_ram_gib": 0.05,
            },
        ],
    })

    probed_paths: list[str] = []
    lock_path_calls: list[tuple[str, str, str, int]] = []
    orig_probe = slots.probe_lock
    orig_lock_path = slots.slot_lock_path

    def spy_probe(path: str, **kw: Any):
        probed_paths.append(path)
        return orig_probe(path, **kw)

    def spy_lock_path(lane_id: str, instance: str, kind: str, slot: int) -> str:
        lock_path_calls.append((lane_id, instance, kind, slot))
        return orig_lock_path(lane_id, instance, kind, slot)

    monkeypatch.setattr(slots, "probe_lock", spy_probe)
    monkeypatch.setattr(slots, "slot_lock_path", spy_lock_path)

    snap = router.fleet_snapshot()

    # Zero browser lock paths opened or constructed for any Modal lane
    modal_browser_calls = [
        c for c in lock_path_calls if c[0] in ("modal-pool", "modal-nobrowser") and c[2] == "browser"
    ]
    assert modal_browser_calls == []
    assert not any("modal-pool" in p and "-browser-" in p for p in probed_paths)
    assert not any("modal-nobrowser" in p and "-browser-" in p for p in probed_paths)

    # Modal browser capacity & browser scenario remain fully intact in memory
    pool_card = next(c for c in snap["lanes"] if c["id"] == "modal-pool")
    assert pool_card["slots"]["job_total"] == 16
    assert pool_card["slots"]["browser_total"] == 16
    assert [inst["browser_total"] for inst in pool_card["instances"]] == [8, 8]
    assert snap["scenarios"]["browser"]["selected_lane"] == "modal-pool"

    nb_card = next(c for c in snap["lanes"] if c["id"] == "modal-nobrowser")
    assert nb_card["slots"]["job_total"] == 8
    assert nb_card["slots"]["browser_total"] == 0
    assert [inst["browser_total"] for inst in nb_card["instances"]] == [0, 0]


# ---------------------------------------------------------------------------
# 4. migrate.py: empty stages guard, default local lane & non-destructive merge
# ---------------------------------------------------------------------------


def test_migrate_empty_stages_refuses_to_wipe_existing_config(tmp_path: pathlib.Path):
    # Pre-populate existing Boxlane routing config
    config.save_config({
        "version": 1,
        "lanes": [
            {"id": "ssh-existing", "provider": "ssh", "enabled": True, "host": "10.0.0.5", "user": "ubuntu"},
            {"id": "local", "provider": "local", "enabled": True},
        ],
    })

    fake_home = tmp_path / "home"
    (fake_home / ".config" / "vps-offload").mkdir(parents=True)

    for bad_payload in ({"version": 1, "stages": []}, {"version": 1, "stages": [{}]}):
        (fake_home / ".config" / "vps-offload" / "routing.json").write_text(
            json.dumps(bad_payload), encoding="utf-8"
        )
        rep = migrate.migrate_legacy_vps(base_home=fake_home)
        assert rep["ok"] is False
        assert "no valid lanes" in rep["reason"]
        assert rep["lanes_imported"] == 0

        # Existing config must remain completely untouched
        lanes = config.load_config()["lanes"]
        assert [l["id"] for l in lanes] == ["ssh-existing", "local"]


def test_migrate_auto_appends_local_and_merges_usage_ledgers_non_destructively(tmp_path: pathlib.Path):
    fake_home = tmp_path / "home"
    (fake_home / ".config" / "vps-offload").mkdir(parents=True)
    (fake_home / ".config" / "e2b-offload").mkdir(parents=True)
    (fake_home / ".local" / "state" / "e2b-offload").mkdir(parents=True)

    # Legacy routing omits `local` fallback
    (fake_home / ".config" / "vps-offload" / "routing.json").write_text(
        json.dumps({"version": 1, "stages": [{"id": "e2b", "kind": "e2b", "enabled": True}]}),
        encoding="utf-8",
    )
    (fake_home / ".config" / "e2b-offload" / "api_key").write_text("e2b_secret_key_123456\n", encoding="utf-8")

    legacy_usage_path = fake_home / ".local" / "state" / "e2b-offload" / "usage.jsonl"
    legacy_rows = [
        json.dumps({"ts": 1000.0, "month": "2026-12", "est_usd": 10.0}, separators=(",", ":")),
        json.dumps({"ts": 1001.0, "month": "2026-12", "est_usd": 2.5}, separators=(",", ":")),
    ]
    legacy_usage_path.write_text("\n".join(legacy_rows) + "\n", encoding="utf-8")

    # Pre-existing Boxlane usage recorded before first migration must NOT be clobbered
    ledger.record_usage("e2b", {"est_usd": 5.0, "tag": "pre-existing"})

    rep1 = migrate.migrate_legacy_vps(base_home=fake_home)
    assert rep1["ok"] is True
    assert rep1["lanes_imported"] == 2
    assert "e2b" in rep1["credentials_imported"]
    assert "e2b" in rep1["ledgers_imported"]

    # Local fallback auto-appended and DEFAULT_CONFIG untouched
    lanes = config.load_config()["lanes"]
    assert [l["provider"] for l in lanes] == ["e2b", "local"]
    assert config.DEFAULT_CONFIG["lanes"][0]["id"] == "local"

    # Imported credentials file has strict 0600 permissions
    cred_mode = stat.S_IMODE(os.stat(security._cred_path("e2b")).st_mode)
    assert cred_mode == 0o600

    # Pre-existing Boxlane row (5.0) + legacy rows (10.0 + 2.5) = 17.5
    assert ledger.sum_usage("e2b", "est_usd", monthly=False) == (17.5, 3)

    # Record newer Boxlane usage (7.5) and re-run migration -> must neither drop 7.5 nor duplicate legacy rows
    ledger.record_usage("e2b", {"est_usd": 7.5, "tag": "post-migrate"})
    assert ledger.sum_usage("e2b", "est_usd", monthly=False) == (25.0, 4)

    rep2 = migrate.migrate_legacy_vps(base_home=fake_home)
    assert rep2["ok"] is True
    assert ledger.sum_usage("e2b", "est_usd", monthly=False) == (25.0, 4)

    # Appending one brand-new legacy row merges only that new row on next re-run
    extra_row = json.dumps({"ts": 1002.0, "month": "2026-12", "est_usd": 4.0}, separators=(",", ":"))
    legacy_usage_path.write_text("\n".join(legacy_rows + [extra_row]) + "\n", encoding="utf-8")
    rep3 = migrate.migrate_legacy_vps(base_home=fake_home)
    assert rep3["ok"] is True
    assert ledger.sum_usage("e2b", "est_usd", monthly=False) == (29.0, 5)

    # Verify exact order preservation and zero leftover temp files
    dst_usage = paths.usage_log_path("e2b")
    lines = [ln for ln in dst_usage.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 5
    assert json.loads(lines[0])["tag"] == "pre-existing"
    assert json.loads(lines[3])["tag"] == "post-migrate"
    assert json.loads(lines[4])["est_usd"] == 4.0
    assert list(dst_usage.parent.glob("*.tmp")) == []
