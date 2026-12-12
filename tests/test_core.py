"""Unit tests for Boxlane core primitives: security, slots, circuit breaker, sync, and ledger."""
from __future__ import annotations

import io
import os
import pathlib
import stat
import tarfile

from boxlane import config, health, ledger, security, slots, sync


def test_secret_redaction_and_chmod600_storage():
    raw = "Authorization: Bearer sk-1234567890abcdef --api-key=secret123 https://user:pw@example.com/path"
    cleaned = security.redact(raw)
    assert "sk-1234567890abcdef" not in cleaned
    assert "secret123" not in cleaned
    assert "user:pw@" not in cleaned
    assert "[redacted]" in cleaned

    p = security.save_credentials("e2b-lane1", {"api_key": "e2b_supersecretvalue999", "host": "example.com"})
    mode = stat.S_IMODE(os.stat(p).st_mode)
    assert mode == 0o600

    loaded = security.load_credentials("e2b-lane1")
    assert loaded["api_key"] == "e2b_supersecretvalue999"

    summary = security.redacted_credentials_summary("e2b-lane1")
    assert summary["api_key"]["set"] is True
    assert "supersecret" not in summary["api_key"]["preview"]
    assert summary["host"]["value"] == "example.com"


def test_exclusive_browser_locking_and_cwd_collision(tmp_path: pathlib.Path):
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    repo_a.mkdir()
    repo_b.mkdir()

    # Acquire job slot 1 on repo_a
    lease1 = slots.try_acquire_slot(
        lane_id="vm1", provider="ssh", instance="host1", is_browser=False,
        job_slots=2, browser_slots=1, cwd=str(repo_a), cmd="pytest",
    )
    assert lease1 is not None

    # Same cwd on same instance must be rejected to prevent stomping remote workspace
    lease_dup = slots.try_acquire_slot(
        lane_id="vm1", provider="ssh", instance="host1", is_browser=False,
        job_slots=2, browser_slots=1, cwd=str(repo_a), cmd="pytest",
    )
    assert lease_dup is None

    # Exclusive browser lock must fail while job slot 1 is held
    lease_browser = slots.try_acquire_slot(
        lane_id="vm1", provider="ssh", instance="host1", is_browser=True,
        job_slots=2, browser_slots=1, exclusive_browser=True, cwd=str(repo_b), cmd="playwright test",
    )
    assert lease_browser is None

    # Different cwd job slot 2 succeeds
    lease2 = slots.try_acquire_slot(
        lane_id="vm1", provider="ssh", instance="host1", is_browser=False,
        job_slots=2, browser_slots=1, cwd=str(repo_b), cmd="npm test",
    )
    assert lease2 is not None

    info = slots.inspect_instance_slots("vm1", "host1", job_slots=2, browser_slots=1)
    assert info["job_busy"] == 2
    assert len(info["jobs"]) == 2

    lease1.release()
    lease2.release()

    # Now exclusive browser lock succeeds and claims all job slots
    lease_b = slots.try_acquire_slot(
        lane_id="vm1", provider="ssh", instance="host1", is_browser=True,
        job_slots=2, browser_slots=1, exclusive_browser=True, cwd=str(repo_b), cmd="playwright test",
    )
    assert lease_b is not None
    info_b = slots.inspect_instance_slots("vm1", "host1", job_slots=2, browser_slots=1)
    assert info_b["browser_busy"] == 1
    assert info_b["job_busy"] == 2
    assert len(info_b["jobs"]) == 1  # placeholder job slots filtered out cleanly
    lease_b.release()


def test_circuit_breaker_exponential_backoff_and_reset():
    ok, _ = health.check("modal:pool")
    assert ok is True

    health.record("modal:pool", False, reason="timeout", fail_ttl=60.0, max_fail_ttl=300.0)
    ok2, reason2 = health.check("modal:pool")
    assert ok2 is False
    assert "timeout" in reason2

    st = health.read_all()["modal:pool"]
    assert st["tripped"] is True
    assert st["fails"] == 1

    health.record("modal:pool", False, reason="timeout again", fail_ttl=60.0, max_fail_ttl=300.0)
    st2 = health.read_all()["modal:pool"]
    assert st2["fails"] == 2
    assert st2["remaining_sec"] > 60.0

    health.reset("modal:pool")
    assert health.check("modal:pool")[0] is True


def test_sync_tarball_exclusions_and_pull_traversal_guard(tmp_path: pathlib.Path):
    proj = tmp_path / "demo"
    (proj / "src").mkdir(parents=True)
    (proj / "node_modules" / "pkg").mkdir(parents=True)
    (proj / "dist").mkdir(parents=True)
    (proj / "src" / "app.ts").write_text("export const x = 1;\n")
    (proj / "node_modules" / "pkg" / "index.js").write_text("heavy")
    (proj / "dist" / "out.js").write_text("compiled")

    tar_bytes, count = sync.build_sync_tar_bytes(proj)
    assert count == 1
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        names = tf.getnames()
    assert "src/app.ts" in names
    assert all("node_modules" not in n for n in names)
    assert all("dist/" not in n for n in names)

    # Extra include overrides excluded dir
    tar_bytes2, count2 = sync.build_sync_tar_bytes(proj, extra_includes=["dist"])
    assert count2 == 2

    # Pull unpack rejects path traversal
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        bad = tarfile.TarInfo("../evil.txt")
        bad.size = 4
        tf.addfile(bad, io.BytesIO(b"evil"))
        good = tarfile.TarInfo("pull_0")
        good.size = 2
        tf.addfile(good, io.BytesIO(b"ok"))
    extracted = sync.unpack_pull_tar(buf.getvalue(), proj, [("report.txt", "out/report.txt")])
    assert extracted == 1
    assert (proj / "out" / "report.txt").read_text() == "ok"
    assert not (tmp_path / "evil.txt").exists()


def test_pull_base64_unpack(tmp_path: pathlib.Path):
    import base64

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        ti = tarfile.TarInfo("pull_0")
        ti.size = 5
        tf.addfile(ti, io.BytesIO(b"hello"))
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    out_dir = tmp_path / "dest"
    out_dir.mkdir()
    assert sync.unpack_pull_base64(b64, out_dir, [("a.txt", "sub/a.txt")]) == 1
    assert (out_dir / "sub" / "a.txt").read_text() == "hello"


def test_config_lane_crud_and_ordering():
    cfg = config.load_config()
    assert cfg["lanes"][0]["provider"] == "local"

    config.upsert_lane({"id": "ssh-1", "provider": "ssh", "label": "Hetzner", "host": "10.0.0.1", "supports_docker": True})
    lanes = config.load_config()["lanes"]
    # Remote lanes automatically inserted before local fallback
    assert [l["id"] for l in lanes] == ["ssh-1", "local"]

    config.reorder_lanes(["local", "ssh-1"])
    assert [l["id"] for l in config.load_config()["lanes"]] == ["local", "ssh-1"]


def test_ledger_summary_spillovers_and_workload_classification():
    empty = ledger.summarize_history(range_sec=3600.0)
    assert empty["total"] == 0
    assert empty["success_rate"] is None

    ledger.record_event(
        lane_id="ssh-1", provider="ssh", instance="10.0.0.1",
        cmd="pytest -q", cwd="/work/demo", rc=0,
        started_epoch=100.0, ended_epoch=104.5,
        skipped=[{"lane_id": "instabox", "reason": "busy"}],
    )
    summary = ledger.summarize_history(range_sec=9999999999.0)
    assert summary["total"] == 1
    assert summary["spillovers"] == 1

    # Pinned runs and legacy `pinned to ...` skip entries must NOT count as spillovers
    ledger.record_event(
        lane_id="local", provider="local", instance="host",
        cmd="echo boxlane-playwright-verified", cwd="/work/demo", rc=0,
        started_epoch=200.0, ended_epoch=200.2,
        skipped=[{"lane_id": "ssh-1", "reason": "pinned to local"}],
        pinned=True,
    )
    summary2 = ledger.summarize_history(range_sec=9999999999.0)
    assert summary2["total"] == 2
    assert summary2["spillovers"] == 1  # pinned run excluded from failover spillover count
    assert summary2["events"][0]["pinned"] is True
    assert summary2["events"][0]["skipped"] == []
    # echo containing "playwright" must NOT be misclassified as browser workload
    assert summary2["events"][0]["workload"] == "job"
    assert ledger.classify_workload("npx playwright test --workers=2") == "browser"
    assert ledger.classify_workload("docker compose run tests") == "docker"
    assert "timeline" in summary2 and len(summary2["timeline"]) > 0
    assert summary2["offload_pct"] == 50.0


def test_legacy_vps_migration(tmp_path: pathlib.Path):
    import json
    from boxlane import migrate

    # Verify legacy vps-offload migration (routing + creds + usage + events)
    fake_home = tmp_path / "home"
    (fake_home / ".config" / "vps-offload").mkdir(parents=True)
    (fake_home / ".config" / "e2b-offload").mkdir(parents=True)
    (fake_home / ".local" / "state" / "e2b-offload").mkdir(parents=True)
    (fake_home / ".local" / "state" / "vps-offload").mkdir(parents=True)
    (fake_home / ".config" / "vps-offload" / "routing.json").write_text(
        json.dumps({"version": 1, "stages": [{"id": "e2b", "kind": "e2b", "enabled": True}, {"id": "local", "kind": "local", "enabled": True}]})
    )
    (fake_home / ".config" / "e2b-offload" / "api_key").write_text("e2b_test_secret_98765\n")
    (fake_home / ".local" / "state" / "e2b-offload" / "usage.jsonl").write_text(json.dumps({"est_usd": 12.5}) + "\n")
    (fake_home / ".local" / "state" / "vps-offload" / "events.jsonl").write_text(
        json.dumps({"tier": "e2b", "stage_id": "e2b", "rc": 0, "duration_sec": 3.2, "cmd": "pytest", "ended": 1700000000}) + "\n"
    )

    rep = migrate.migrate_legacy_vps(base_home=fake_home)
    assert rep["lanes_imported"] == 2
    assert "e2b" in rep["credentials_imported"]
    assert "e2b" in rep["ledgers_imported"]
    assert rep["events_imported"] == 1
    assert security.load_credentials("e2b")["api_key"] == "e2b_test_secret_98765"
    assert ledger.sum_usage("e2b", "est_usd", monthly=False)[0] == 12.5
    assert config.get_lane("e2b")["template"] == "vps-offload-base"


def test_concurrent_same_cwd_slot_acquire_has_single_winner(tmp_path: pathlib.Path):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    repo = tmp_path / "contended-repo"
    repo.mkdir()
    workers = 8

    for round_idx in range(5):
        barrier = threading.Barrier(workers)

        def _worker(_i: int):
            barrier.wait()
            return slots.try_acquire_slot(
                lane_id="race-lane",
                provider="ssh",
                instance="host-race",
                is_browser=False,
                job_slots=2,
                browser_slots=1,
                cwd=str(repo),
                cmd=f"pytest round-{round_idx}",
                prevent_same_cwd=True,
            )

        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(_worker, range(workers)))

        winners = [lease for lease in results if lease is not None]
        try:
            assert len(winners) == 1
        finally:
            for lease in winners:
                lease.release()


def test_browser_multislot_same_cwd_rollback_and_ipv6_kill(tmp_path: pathlib.Path):
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    repo_c = tmp_path / "repo-c"
    repo_a.mkdir()
    repo_b.mkdir()
    repo_c.mkdir()

    # Non-exclusive browser_slots=2 acquires slot 1 then slot 2, and enforces prevent_same_cwd
    b1 = slots.try_acquire_slot(
        lane_id="multi-b", provider="local", instance="host", is_browser=True,
        job_slots=2, browser_slots=2, exclusive_browser=False,
        cwd=str(repo_a), cmd="playwright test a", prevent_same_cwd=True,
    )
    assert b1 is not None and b1.slot_num == 1

    b_dup = slots.try_acquire_slot(
        lane_id="multi-b", provider="local", instance="host", is_browser=True,
        job_slots=2, browser_slots=2, exclusive_browser=False,
        cwd=str(repo_a), cmd="playwright test a-dup", prevent_same_cwd=True,
    )
    assert b_dup is None

    b2 = slots.try_acquire_slot(
        lane_id="multi-b", provider="local", instance="host", is_browser=True,
        job_slots=2, browser_slots=2, exclusive_browser=False,
        cwd=str(repo_b), cmd="playwright test b", prevent_same_cwd=True,
    )
    assert b2 is not None and b2.slot_num == 2

    b3 = slots.try_acquire_slot(
        lane_id="multi-b", provider="local", instance="host", is_browser=True,
        job_slots=2, browser_slots=2, exclusive_browser=False,
        cwd=str(repo_c), cmd="playwright test c", prevent_same_cwd=True,
    )
    assert b3 is None

    info = slots.inspect_instance_slots("multi-b", "host", job_slots=2, browser_slots=2)
    assert info["browser_busy"] == 2
    assert {j["slot_id"] for j in info["jobs"]} == {"multi-b:host:browser:1", "multi-b:host:browser:2"}
    b1.release()
    b2.release()

    # Exclusive browser rollback must not leak [exclusive-browser] metadata into partially-acquired job slot 1
    j1 = slots.try_acquire_slot(
        lane_id="rb", provider="ssh", instance="host1", is_browser=False,
        job_slots=2, browser_slots=1, cwd=str(repo_a), cmd="pytest 1",
    )
    j2 = slots.try_acquire_slot(
        lane_id="rb", provider="ssh", instance="host1", is_browser=False,
        job_slots=2, browser_slots=1, cwd=str(repo_b), cmd="pytest 2",
    )
    assert j1 is not None and j2 is not None
    j1.release()  # slot 1 is free, slot 2 is held -> exclusive browser acquires browser+slot1 then fails on slot2
    try:
        failed_b = slots.try_acquire_slot(
            lane_id="rb", provider="ssh", instance="host1", is_browser=True,
            job_slots=2, browser_slots=1, exclusive_browser=True,
            cwd=str(repo_c), cmd="playwright test",
        )
        assert failed_b is None
        slot1_text = pathlib.Path(slots.slot_lock_path("rb", "host1", "job", 1)).read_text(encoding="utf-8")
        assert slots.EXCLUSIVE_TAG not in slot1_text
    finally:
        j2.release()

    # IPv6 & host:port slot_id parsing in kill_slot_job
    ok_v6, msg_v6 = slots.kill_slot_job("ssh-v6:2001:db8::1:job:1")
    assert ok_v6 is False and msg_v6 == "slot is already free"
    ok_hp, msg_hp = slots.kill_slot_job("ssh-hp:build.example.com:2222:browser:2")
    assert ok_hp is False and msg_hp == "slot is already free"
    for bad_id in ("bad", "a:b:c", ":inst:job:1", "lane::job:1"):
        ok_bad, msg_bad = slots.kill_slot_job(bad_id)
        assert ok_bad is False and msg_bad == "invalid slot_id format"


def test_config_default_immutability_and_concurrent_writes(tmp_path: pathlib.Path):
    from concurrent.futures import ThreadPoolExecutor
    import json
    import threading

    # Empty lanes falls back to deepcopied DEFAULT_CONFIG without mutating global default
    cfg_path = tmp_path / "empty-lanes.json"
    cfg_path.write_text(json.dumps({"version": 1, "lanes": []}), encoding="utf-8")
    loaded = config.load_config(cfg_path)
    loaded["lanes"][0]["label"] = "MUTATED"
    loaded["settings"]["custom_offload_patterns"].append("MUTATED")
    assert config.DEFAULT_CONFIG["lanes"][0]["label"] == "Local Host"
    assert config.DEFAULT_CONFIG["settings"]["custom_offload_patterns"] == []

    # 8-thread concurrent upsert_lane + update_lane + save_credentials loses zero updates
    workers = 8
    barrier = threading.Barrier(workers)

    def _mutate(i: int) -> None:
        barrier.wait()
        lid = f"worker-{i}"
        config.upsert_lane({"id": lid, "provider": "ssh", "host": f"10.0.0.{i + 1}", "max_timeout_sec": 600})
        updated = config.update_lane(lid, {"max_timeout_sec": 700 + i})
        assert updated is not None and updated["max_timeout_sec"] == 700 + i
        security.save_credentials("shared-creds", {f"key_{i}": f"secret_{i}"})

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(_mutate, range(workers)))

    final_lanes = {l["id"]: l for l in config.load_config()["lanes"]}
    for i in range(workers):
        lid = f"worker-{i}"
        assert lid in final_lanes
        assert final_lanes[lid]["max_timeout_sec"] == 700 + i

    creds = security.load_credentials("shared-creds")
    for i in range(workers):
        assert creds[f"key_{i}"] == f"secret_{i}"
    cred_mode = stat.S_IMODE(os.stat(security._cred_path("shared-creds")).st_mode)
    assert cred_mode == 0o600


def test_redact_strip_false_preserves_multiline_whitespace():
    raw = "  line1 --api-key=secret123\n    line2 Authorization: Bearer sk-1234567890abcdef\n"
    preserved = security.redact(raw, max_len=4000, strip=False)
    assert preserved.startswith("  line1 --api-key=[redacted]\n    line2 ")
    assert preserved.endswith("\n")
    assert "secret123" not in preserved
    assert "sk-1234567890abcdef" not in preserved
    assert security.redact("  a\nb\nc\n", strip=False) == "  a\nb\nc\n"
    assert security.redact("  padded  ") == "padded"


def test_demo_sandbox_thread_safety_bounds_and_hook_diff():
    from concurrent.futures import ThreadPoolExecutor
    import json
    import threading
    from boxlane.demo import DemoSandbox

    sb = DemoSandbox()
    assert isinstance(sb._lock, type(threading.Lock()))

    # Synthetic hook diff reflects toggle state and never uses host binary paths
    diff_c = sb.preview_hook_diff("claude")
    assert diff_c is not None
    assert diff_c["config_path"] == "~/.claude/settings.json"
    assert diff_c["installed"] is True
    assert "PreToolUse" in diff_c["after_json"]
    assert "boxlane-gate --harness claude" in diff_c["after_json"]
    assert json.loads(diff_c["before_json"])["hooks"]["PreToolUse"]

    ok_t, _, _ = sb.toggle_hook("claude", False)
    assert ok_t is True
    diff_off = sb.preview_hook_diff("claude")
    assert diff_off is not None and diff_off["installed"] is False
    assert "hooks" not in json.loads(diff_off["before_json"])
    assert "PreToolUse" in diff_off["after_json"]

    diff_ag = sb.preview_hook_diff("antigravity")
    assert diff_ag is not None and "preToolUse" in diff_ag["after_json"]
    assert sb.preview_hook_diff("unknown-harness") is None

    # Concurrent mutations stay thread-safe and enforce MAX_EVENTS (200) and MAX_LANES (16)
    workers = 8

    def _stress(worker_id: int) -> None:
        for i in range(35):
            sb.run_simulated(f"pytest worker-{worker_id}-{i}")
            if i % 5 == 0:
                sb.fleet_snapshot()
                sb.history_summary(range_sec=3600)
                sb.update_settings({"custom_offload_patterns": [f"pat-{worker_id}-{i}"]})
                sb.upsert_lane({"id": f"extra-{worker_id}-{i}", "provider": "ssh", "host": "10.0.0.1"})
                sb.kill_demo_slot(f"slot-{worker_id}-{i}")

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(_stress, range(workers)))

    assert len(sb.events) == DemoSandbox.MAX_EVENTS
    assert len(sb.lanes) <= DemoSandbox.MAX_LANES
    assert len(sb.lanes) == DemoSandbox.MAX_LANES
    assert len(sb.killed_demo_slots) <= DemoSandbox.MAX_KILLED_SLOTS

    # Adding a 17th distinct lane is rejected cleanly with 400
    st_cap, payload_cap = sb.upsert_lane({"id": "overflow-lane-999", "provider": "ssh", "host": "10.0.0.9"})
    assert st_cap == 400
    assert payload_cap["ok"] is False
    assert len(sb.lanes) == DemoSandbox.MAX_LANES


def test_slots_parse_cwd_origin_summarize_command_and_live_ipv6_kill(monkeypatch):
    import signal

    # parse_cwd_origin handles empty, T3 worktrees, git .worktrees, Windows paths, and normal dirs
    assert slots.parse_cwd_origin("") == ("", "")
    assert slots.parse_cwd_origin(None) == ("", "")
    assert slots.parse_cwd_origin("/") == ("", "")
    assert slots.parse_cwd_origin("/home/ubuntu/.t3/worktrees/boxlane/marathon-v2-t-box-06") == (
        "boxlane",
        "marathon-v2-t-box-06",
    )
    assert slots.parse_cwd_origin("/home/ubuntu/Development/myapp/.worktrees/feat-auth/") == (
        "myapp",
        "feat-auth",
    )
    assert slots.parse_cwd_origin(r"C:\Users\dev\.t3\worktrees\web\wt-1") == ("web", "wt-1")
    assert slots.parse_cwd_origin("/home/ubuntu/Development/boxlane/") == ("boxlane", "")

    # summarize_command strips wrappers, diagnostic prefixes, redirections, and truncates cleanly
    assert slots.summarize_command("") == "running task"
    assert slots.summarize_command(None) == "running task"
    assert slots.summarize_command(f"{slots.EXCLUSIVE_TAG} npx playwright test") == "npx playwright test"
    assert (
        slots.summarize_command("bash -lc 'cd /work/app && node --version; export CI=1 && set -e; pytest -q 2>&1 >/dev/null'")
        == "pytest -q"
    )
    assert (
        slots.summarize_command('sh -c "uv --version && pytest -q && npm run build && echo done"')
        == "pytest -q && npm run build"
    )
    assert slots.summarize_command("cd /tmp && set -e") == "cd /tmp && set -e"
    long_cmd = "pytest " + "a" * 150
    summarized_long = slots.summarize_command(long_cmd)
    assert len(summarized_long) == 121 and summarized_long.endswith("…")

    # kill_slot_job parses IPv6 instance slot_ids to the exact lock path and verifies PID ownership
    expected_path = slots.slot_lock_path("ssh-v6", "2001:db8::1", "job", 1)
    probed_paths: list[str] = []
    killed: list[tuple[int, int]] = []
    probe_result: dict[str, object] = {"value": (True, {"pid": 424242}, {424242})}

    def fake_probe(path: str, **_kw):
        probed_paths.append(path)
        return probe_result["value"]

    monkeypatch.setattr(slots, "probe_lock", fake_probe)
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append((pid, sig)))

    ok, msg = slots.kill_slot_job("ssh-v6:2001:db8::1:job:1")
    assert ok is True and "424242" in msg
    assert probed_paths == [expected_path]
    assert killed == [(424242, signal.SIGTERM)]

    # Mismatched kernel holder PID or own PID must never be signalled
    probe_result["value"] = (True, {"pid": 424242}, {999999})
    ok_mis, msg_mis = slots.kill_slot_job("ssh-v6:2001:db8::1:job:1")
    assert ok_mis is False and "mismatch" in msg_mis

    probe_result["value"] = (True, {"pid": os.getpid()}, {os.getpid()})
    ok_self, msg_self = slots.kill_slot_job("ssh-v6:2001:db8::1:job:1")
    assert ok_self is False and "PID" in msg_self
    assert len(killed) == 1


def test_sync_monorepo_gitignore_and_include_containment(tmp_path: pathlib.Path):
    import subprocess

    # 1. Monorepo subdirectory respects parent .git / .gitignore and excludes .env secrets
    repo = tmp_path / "monorepo"
    web = repo / "packages" / "web"
    (web / "src").mkdir(parents=True)
    (web / "certs").mkdir(parents=True)
    (web / "node_modules" / "pkg").mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    (repo / ".gitignore").write_text(".env\n.env.local\n*.pem\n", encoding="utf-8")
    (web / "src" / "index.ts").write_text("export const a = 1;\n", encoding="utf-8")
    (web / "src" / "extra.ts").write_text("export const b = 2;\n", encoding="utf-8")
    (web / ".env").write_text("SECRET_TOKEN=supersecret\n", encoding="utf-8")
    (web / ".env.local").write_text("LOCAL_SECRET=123\n", encoding="utf-8")
    (web / "certs" / "priv.pem").write_text("PRIVATE KEY\n", encoding="utf-8")
    (web / "node_modules" / "pkg" / "index.js").write_text("heavy\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "packages/web/src/index.ts"], check=True)

    assert not (web / ".git").exists()
    files = sync.collect_workspace_files(web)
    assert "src/index.ts" in files
    assert "src/extra.ts" in files
    assert ".env" not in files
    assert ".env.local" not in files
    assert "certs/priv.pem" not in files
    assert all("node_modules" not in f for f in files)

    # Explicit --include .env or ./.env inside workdir is preserved without stripping leading dot
    files_with_env = sync.collect_workspace_files(web, extra_includes=["./.env"])
    assert ".env" in files_with_env

    # 2. Path traversal and symlink escape rejection in both os.walk and extra_includes
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP_SECRET\n", encoding="utf-8")
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "leak.txt").write_text("LEAK\n", encoding="utf-8")

    proj = tmp_path / "standalone"
    (proj / "src").mkdir(parents=True)
    (proj / "dist").mkdir(parents=True)
    (proj / "src" / "app.ts").write_text("ok\n", encoding="utf-8")
    (proj / "dist" / "bundle.js").write_text("bundle\n", encoding="utf-8")
    (proj / "escape_file").symlink_to(outside_secret)
    (proj / "escape_dir").symlink_to(outside_dir)
    (proj / "dist" / "inner_escape").symlink_to(outside_secret)
    (proj / "safe_link").symlink_to(proj / "src" / "app.ts")

    collected = sync.collect_workspace_files(
        proj,
        extra_includes=[
            "../outside_secret.txt",
            "/etc/hosts",
            "src/../../outside_secret.txt",
            "escape_file",
            "escape_dir",
            "dist",
        ],
    )
    assert "src/app.ts" in collected
    assert "safe_link" in collected
    assert "dist/bundle.js" in collected
    assert "escape_file" not in collected
    assert "escape_dir" not in collected
    assert "dist/inner_escape" not in collected
    assert all("outside" not in f and "hosts" not in f and ".." not in pathlib.Path(f).parts for f in collected)


def test_build_remote_exec_script_conditional_hashes_and_unset_vars(tmp_path: pathlib.Path):
    import subprocess

    remote_dir = tmp_path / "remote"
    remote_dir.mkdir()
    (remote_dir / "package.json").write_text('{"name":"demo"}\n', encoding="utf-8")
    (remote_dir / "package-lock.json").write_text('{"lockfileVersion":3}\n', encoding="utf-8")
    (remote_dir / "pyproject.toml").write_text('[project]\nname="demo"\n', encoding="utf-8")
    (remote_dir / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    # Place fake shims in isolated $HOME/.local/bin so they precede system binaries
    fake_bin = pathlib.Path(os.environ["HOME"]) / ".local" / "bin"
    fake_bin.mkdir(parents=True, exist_ok=True)
    npm_shim = fake_bin / "npm"
    uv_shim = fake_bin / "uv"

    # 1. Failing npm & uv must NOT write .boxlane-node-hash or .boxlane-py-hash,
    #    and user_cmd referencing an unset variable + pipeline must exit 0 (set +u +o pipefail).
    npm_shim.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    npm_shim.chmod(0o755)
    uv_shim.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    uv_shim.chmod(0o755)

    script_fail = sync.build_remote_exec_script(
        str(remote_dir),
        'false | true; echo "unset=$UNSET_TEST_VAR"',
        install_mode="auto",
        cache_root=str(tmp_path / "caches"),
    )
    assert "set +u +o pipefail" in script_fail
    env = dict(os.environ)
    env.pop("UNSET_TEST_VAR", None)
    p_fail = subprocess.run(["bash", "-s"], input=script_fail, text=True, capture_output=True, env=env, check=False)
    assert p_fail.returncode == 0, p_fail.stderr
    assert "unset=" in p_fail.stdout
    assert "unbound variable" not in p_fail.stderr
    assert not (remote_dir / ".boxlane-node-hash").exists()
    assert not (remote_dir / ".boxlane-py-hash").exists()

    # 2. Failing uv with pyproject.toml (no uv.lock) and requirements.txt must also NOT write .boxlane-py-hash
    (remote_dir / "uv.lock").unlink()
    p_fail2 = subprocess.run(["bash", "-s"], input=script_fail, text=True, capture_output=True, env=env, check=False)
    assert p_fail2.returncode == 0
    assert not (remote_dir / ".boxlane-py-hash").exists()

    (remote_dir / "pyproject.toml").unlink()
    (remote_dir / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    p_fail_req = subprocess.run(["bash", "-s"], input=script_fail, text=True, capture_output=True, env=env, check=False)
    assert p_fail_req.returncode == 0
    assert not (remote_dir / ".boxlane-py-hash").exists()

    # 3. Missing uv (`command -v uv` fails) must NOT write .boxlane-py-hash
    hide_uv_prelude = 'command() { if [ "${1:-}" = "-v" ] && [ "${2:-}" = "uv" ]; then return 1; fi; builtin command "$@"; }\n'
    p_no_uv = subprocess.run(
        ["bash", "-s"],
        input=hide_uv_prelude + script_fail,
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    assert p_no_uv.returncode == 0
    assert not (remote_dir / ".boxlane-py-hash").exists()

    # 4. Succeeding npm & uv DO write .boxlane-node-hash and .boxlane-py-hash
    (remote_dir / "requirements.txt").unlink()
    (remote_dir / "pyproject.toml").write_text('[project]\nname="demo"\n', encoding="utf-8")
    (remote_dir / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    npm_shim.write_text("#!/bin/sh\nmkdir -p node_modules\nexit 0\n", encoding="utf-8")
    uv_shim.write_text("#!/bin/sh\nmkdir -p .venv/bin\nexit 0\n", encoding="utf-8")
    p_ok = subprocess.run(["bash", "-s"], input=script_fail, text=True, capture_output=True, env=env, check=False)
    assert p_ok.returncode == 0, p_ok.stderr
    assert (remote_dir / ".boxlane-node-hash").is_file()
    assert (remote_dir / ".boxlane-py-hash").is_file()


def test_pull_pack_portable_base64_safe_failure_and_symlink_unpack(tmp_path: pathlib.Path):
    import subprocess

    # 1. Portable base64 (no GNU-only -w 0) + roundtrip unpack
    src_dir = tmp_path / "remote_proj"
    (src_dir / "artifacts").mkdir(parents=True)
    (src_dir / "artifacts" / "report.txt").write_text("portable-ok\n", encoding="utf-8")
    specs = [("artifacts", "pulled/artifacts")]
    cmd = sync.build_pull_pack_cmd(str(src_dir), specs, base64_output=True)
    assert "-w 0" not in cmd
    assert "base64" in cmd

    p_ok = subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, text=True, check=False)
    assert p_ok.returncode == 0, p_ok.stderr
    dest_dir = tmp_path / "local_proj"
    dest_dir.mkdir()
    assert sync.unpack_pull_base64(p_ok.stdout, dest_dir, specs) == 1
    assert (dest_dir / "pulled" / "artifacts" / "report.txt").read_text(encoding="utf-8") == "portable-ok\n"

    # 2. Missing remote_dir exits non-zero cleanly without deleting anything
    sentinel = tmp_path / "keep_me.txt"
    sentinel.write_text("intact\n", encoding="utf-8")
    missing_cmd = sync.build_pull_pack_cmd(str(tmp_path / "no-such-dir"), specs, base64_output=True)
    p_miss = subprocess.run(["/bin/sh", "-c", missing_cmd], capture_output=True, text=True, check=False)
    assert p_miss.returncode != 0
    assert p_miss.stdout == ""
    assert sentinel.read_text(encoding="utf-8") == "intact\n"

    # 3. unpack_pull_tar skips broken, live, escaping, and top-level symlinks without crashing
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        ti_dir = tarfile.TarInfo("pull_0")
        ti_dir.type = tarfile.DIRTYPE
        tf.addfile(ti_dir)

        ti_good = tarfile.TarInfo("pull_0/good.txt")
        ti_good.size = 4
        tf.addfile(ti_good, io.BytesIO(b"good"))

        ti_broken = tarfile.TarInfo("pull_0/broken_link")
        ti_broken.type = tarfile.SYMTYPE
        ti_broken.linkname = "missing_target.txt"
        tf.addfile(ti_broken)

        ti_live = tarfile.TarInfo("pull_0/live_link")
        ti_live.type = tarfile.SYMTYPE
        ti_live.linkname = "good.txt"
        tf.addfile(ti_live)

        ti_escape = tarfile.TarInfo("pull_0/escape_link")
        ti_escape.type = tarfile.SYMTYPE
        ti_escape.linkname = "/etc/passwd"
        tf.addfile(ti_escape)

        ti_top_sym = tarfile.TarInfo("pull_1")
        ti_top_sym.type = tarfile.SYMTYPE
        ti_top_sym.linkname = "pull_0/good.txt"
        tf.addfile(ti_top_sym)

    out_root = tmp_path / "unpacked"
    out_root.mkdir()
    extracted = sync.unpack_pull_tar(buf.getvalue(), out_root, [("dir", "d"), ("file", "f.txt")])
    assert extracted == 1
    assert (out_root / "d" / "good.txt").read_text(encoding="utf-8") == "good"
    assert not (out_root / "d" / "broken_link").exists()
    assert not (out_root / "d" / "broken_link").is_symlink()
    assert not (out_root / "d" / "live_link").exists()
    assert not (out_root / "d" / "escape_link").exists()
    assert not (out_root / "f.txt").exists()


def test_ledger_excludes_provider_none_from_cloud_kpis():
    import time

    now = time.time()
    ledger.record_event(
        lane_id="none",
        provider="none",
        instance="none",
        cmd="pytest -q",
        cwd="/work/demo",
        rc=125,
        started_epoch=now - 5.0,
        ended_epoch=now,
    )

    summary = ledger.summarize_history(range_sec=3600.0)
    assert summary["total"] == 1
    assert summary["cloud_runs"] == 0
    assert summary["local_runs"] == 0
    assert summary["unrouted_runs"] == 1
    assert summary["offload_pct"] == 0.0
    assert summary["local_cpu_saved_sec"] == 0.0
    assert sum(b["cloud"] for b in summary["timeline"]) == 0
    assert sum(b["local"] for b in summary["timeline"]) == 0
    assert sum(b["failed"] for b in summary["timeline"]) == 1

    _recent, stats = ledger.read_recent_tail(limit=8)
    assert stats["window_runs"] == 1
    assert stats["cloud_runs"] == 0
    assert stats["local_runs"] == 0
    assert stats["unrouted_runs"] == 1
    assert stats["offload_pct"] == 0.0
    assert stats["cpu_saved_sec"] == 0.0

    # Add 1 real cloud run (10s) and 1 local run (3s); provider="none" must still never count as cloud
    ledger.record_event(
        lane_id="e2b-1",
        provider="e2b",
        instance="sb-1",
        cmd="pytest -q",
        cwd="/work/demo",
        rc=0,
        started_epoch=now - 10.0,
        ended_epoch=now,
    )
    ledger.record_event(
        lane_id="local",
        provider="local",
        instance="host",
        cmd="pytest -q",
        cwd="/work/demo",
        rc=0,
        started_epoch=now - 3.0,
        ended_epoch=now,
    )

    summary2 = ledger.summarize_history(range_sec=3600.0)
    assert summary2["total"] == 3
    assert summary2["cloud_runs"] == 1
    assert summary2["local_runs"] == 1
    assert summary2["unrouted_runs"] == 1
    assert summary2["offload_pct"] == 33.3
    assert summary2["local_cpu_saved_sec"] == 10.0
    assert sum(b["cloud"] for b in summary2["timeline"]) == 1
    assert sum(b["local"] for b in summary2["timeline"]) == 1

    _recent2, stats2 = ledger.read_recent_tail(limit=8)
    assert stats2["window_runs"] == 3
    assert stats2["cloud_runs"] == 1
    assert stats2["local_runs"] == 1
    assert stats2["unrouted_runs"] == 1
    assert stats2["offload_pct"] == 33.3
    assert stats2["cpu_saved_sec"] == 10.0


def test_health_reset_prefix_and_tmp_cleanup(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from boxlane.paths import health_file_path

    health.record("e2b:pool", False, reason="lane err", fail_ttl=60.0)
    health.record("e2b:pool:sb-1", False, reason="sb1 err", fail_ttl=60.0)
    health.record("e2b:pool:stale-sb", False, reason="stale err", fail_ttl=60.0)
    health.record("e2b:pool-2:sb-1", False, reason="other lane err", fail_ttl=60.0)
    health.record("freestyle:fs-1:vm-1", False, reason="fs err", fail_ttl=60.0)

    removed = health.reset_prefix("e2b:pool:")
    assert removed == 3
    remaining = health.read_all()
    assert "e2b:pool" not in remaining
    assert "e2b:pool:sb-1" not in remaining
    assert "e2b:pool:stale-sb" not in remaining
    assert remaining["e2b:pool-2:sb-1"]["tripped"] is True
    assert remaining["freestyle:fs-1:vm-1"]["tripped"] is True

    # Idempotent and ignores empty/colon-only prefixes
    assert health.reset_prefix("e2b:pool:") == 0
    assert health.reset_prefix("") == 0
    assert health.reset_prefix(":") == 0
    assert set(health.read_all().keys()) == {"e2b:pool-2:sb-1", "freestyle:fs-1:vm-1"}

    # Failed os.replace must clean up thread-unique .tmp file
    hpath = health_file_path()
    monkeypatch.setattr(os, "replace", lambda _src, _dst: (_ for _ in ()).throw(OSError("disk full")))
    health.record("ssh:fail-tmp", False, reason="boom", fail_ttl=60.0)
    leftover_tmps = list(hpath.parent.glob("*.tmp"))
    assert leftover_tmps == []
    monkeypatch.undo()

    # Concurrent multi-threaded writes produce valid JSON and zero leftover .tmp files
    workers = 8
    barrier = threading.Barrier(workers)

    def _writer(i: int) -> None:
        barrier.wait()
        health.record(f"ssh:lane-{i}", False, reason=f"err-{i}", fail_ttl=60.0)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(_writer, range(workers)))

    state = health.read_all()
    for i in range(workers):
        assert state[f"ssh:lane-{i}"]["tripped"] is True
    assert list(hpath.parent.glob("*.tmp")) == []


