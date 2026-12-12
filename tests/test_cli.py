"""Offline unit tests for Boxlane CLI commands, config clamping, and secret redaction."""
from __future__ import annotations

import fcntl
import json
import os
import pathlib

import pytest

from boxlane import cli, config, health, paths, router, security


def test_run_dry_run_json_and_text_no_execution_or_locks(capsys, monkeypatch):
    def fail_dispatch(*_args, **_kwargs):
        raise AssertionError("dry-run must never call router.dispatch")

    monkeypatch.setattr(router, "dispatch", fail_dispatch)

    rc = cli.main([
        "run",
        "--dry-run",
        "--json",
        "--",
        "docker compose up -d && npx playwright test",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True
    assert out["is_browser"] is True
    assert out["uses_docker"] is True
    assert out["selected_lane"] == "local"
    assert out["provider"] == "local"

    # Verify zero lock files were created
    ld = paths.lock_dir()
    assert not ld.exists() or list(ld.iterdir()) == []

    # Human-readable dry-run output
    rc_txt = cli.main(["run", "--dry-run", "--", "pytest -q"])
    assert rc_txt == 0
    txt = capsys.readouterr().out
    assert "Dry-run route" in txt
    assert "local" in txt


def test_run_dry_run_ineligible_returns_125_and_invalid_timeout_returns_2(capsys, monkeypatch):
    def fail_dispatch(*_args, **_kwargs):
        raise AssertionError("invalid timeout or dry-run must never dispatch")

    monkeypatch.setattr(router, "dispatch", fail_dispatch)

    # Missing pinned lane -> exit 125
    rc = cli.main(["run", "--dry-run", "--json", "--lane", "nonexistent", "--", "pytest -q"])
    assert rc == 125
    out = json.loads(capsys.readouterr().out)
    assert out["selected_lane"] is None
    assert "nonexistent" in out["reason"]

    # --no-fallback with only local lane -> exit 125
    rc_nf = cli.main(["run", "--dry-run", "--no-fallback", "--", "pytest -q"])
    assert rc_nf == 125
    assert "NONE" in capsys.readouterr().out

    # Invalid timeout <= 0 -> exit 2 + stderr error
    for bad in ("0", "-10"):
        rc_bad = cli.main(["run", "--timeout", bad, "--", "echo", "hi"])
        assert rc_bad == 2
        captured = capsys.readouterr()
        assert "timeout" in captured.err.lower()


def test_explain_json_and_text_with_pause_warning(capsys):
    rc = cli.main(["explain", "--json", "--", "pytest", "-q"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["gate"]["action"] == "rewrite"
    assert data["gate"]["mode"] == "offload"
    assert data["gate"]["hooks_paused"] is False
    assert len(data["gate"]["steps"]) >= 1
    assert data["route"]["selected_lane"] == "local"
    assert data["route"]["provider"] == "local"

    # Global pause reflected in both JSON and text output
    config.update_settings({"auto_offload_hooks": False})
    rc_p = cli.main(["explain", "--json", "--", "pytest", "-q"])
    assert rc_p == 0
    data_p = json.loads(capsys.readouterr().out)
    assert data_p["gate"]["hooks_paused"] is True

    rc_txt = cli.main(["explain", "--", "pytest", "-q"])
    assert rc_txt == 0
    txt = capsys.readouterr().out
    assert "paused" in txt.lower()
    assert "Rewrite" in txt
    assert "Route" in txt

    # Targeted test pins route to local
    config.update_settings({"auto_offload_hooks": True})
    rc_t = cli.main(["explain", "--json", "--", "pytest", "tests/test_core.py"])
    assert rc_t == 0
    data_t = json.loads(capsys.readouterr().out)
    assert data_t["gate"]["mode"] == "test-slot"
    assert data_t["route"]["selected_lane"] == "local"

    # Invalid timeout rejected with exit 2
    assert cli.main(["explain", "--timeout", "0", "--", "pytest"]) == 2
    assert "timeout" in capsys.readouterr().err.lower()


def test_doctor_json_audits_tools_sdks_permissions_breakers_and_hooks(capsys):
    paths.ensure_dirs()

    # Create a world-readable credential file (0644) to trigger permission warning
    bad_cred = paths.credentials_dir() / "e2b-main.json"
    bad_cred.write_text(json.dumps({"api_key": "e2b_dummy1234567890"}), encoding="utf-8")
    os.chmod(bad_cred, 0o644)

    # Create a properly locked-down credential file (0600)
    good_cred = paths.credentials_dir() / "daytona-main.json"
    good_cred.write_text(json.dumps({"api_key": "dtn_dummy1234567890"}), encoding="utf-8")
    os.chmod(good_cred, 0o600)

    # Trip a circuit breaker
    health.record("e2b:e2b-main:sb-1", False, reason="sandbox timeout")

    # Create a corrupt Claude settings file to test JSON validity reporting
    claude_cfg = paths.home_dir() / ".claude" / "settings.json"
    claude_cfg.parent.mkdir(parents=True, exist_ok=True)
    claude_cfg.write_text("{corrupt json", encoding="utf-8")

    rc = cli.main(["doctor", "--json"])
    assert rc == 0
    rep = json.loads(capsys.readouterr().out)

    assert rep["ok"] is False
    # CLI tools & optional Python SDKs present
    for tool in ("ssh", "rsync", "git", "gh", "freestyle", "instabox", "modal"):
        assert tool in rep["cli_tools"]
        assert "available" in rep["cli_tools"][tool]
    for sdk in ("modal", "e2b", "daytona"):
        assert sdk in rep["python_sdks"]
        assert "installed" in rep["python_sdks"][sdk]

    # Permission audit flags 0o644 file and accepts 0o600 file
    assert rep["credentials"]["ok"] is False
    files_by_name = {f["name"]: f for f in rep["credentials"]["files"]}
    assert files_by_name["e2b-main.json"]["ok"] is False
    assert files_by_name["daytona-main.json"]["ok"] is True
    assert any("e2b-main.json" in w and "0o644" in w for w in rep["credentials"]["warnings"])
    assert any("e2b-main.json" in w for w in rep["warnings"])

    # Tripped circuit breaker reported with remaining cooldown and reset hint
    assert len(rep["tripped_breakers"]) == 1
    tb = rep["tripped_breakers"][0]
    assert tb["key"] == "e2b:e2b-main:sb-1"
    assert tb["remaining_sec"] > 0
    assert "sandbox timeout" in tb["reason"]
    assert "health.reset" in tb["reset_hint"]

    # Lanes summary present
    assert any(l["id"] == "local" for l in rep["lanes"])

    # Hook JSON validity flags corrupt Claude config
    hooks_by_id = {h["id"]: h for h in rep["hooks"]}
    assert hooks_by_id["claude"]["config_exists"] is True
    assert hooks_by_id["claude"]["json_valid"] is False
    assert hooks_by_id["codex"]["json_valid"] is True

    # Human-readable doctor also succeeds and prints warnings
    rc_txt = cli.main(["doctor"])
    assert rc_txt == 0
    txt = capsys.readouterr().out
    assert "CLI Tools:" in txt
    assert "Optional Python SDKs:" in txt
    assert "Circuit Breakers:" in txt
    assert "e2b:e2b-main:sb-1" in txt
    assert "0o644" in txt


def test_lanes_remove_deletes_saved_credentials(capsys):
    config.upsert_lane({
        "id": "e2b-ci",
        "provider": "e2b",
        "label": "E2B CI",
        "enabled": True,
    })
    cred_path = security.save_credentials("e2b-e2b-ci", {"api_key": "e2b_secret_1234567890"})
    assert cred_path.is_file()

    rc = cli.main(["lanes", "remove", "e2b-ci"])
    assert rc == 0
    assert "Removed `e2b-ci`" in capsys.readouterr().out
    assert config.get_lane("e2b-ci") is None
    assert not cred_path.exists()
    assert security.load_credentials("e2b-e2b-ci") == {}

    # Removing missing lane returns 1
    assert cli.main(["lanes", "remove", "does-not-exist"]) == 1


def test_hooks_install_and_uninstall_exit_codes(capsys):
    # Unknown harness -> exit 1
    assert cli.main(["hooks", "install", "unknown"]) == 1
    assert "[ERR]" in capsys.readouterr().out
    assert cli.main(["hooks", "uninstall", "unknown"]) == 1
    assert "[ERR]" in capsys.readouterr().out

    # Corrupt JSON -> exit 1
    claude_cfg = paths.home_dir() / ".claude" / "settings.json"
    claude_cfg.parent.mkdir(parents=True, exist_ok=True)
    claude_cfg.write_text("{bad json", encoding="utf-8")
    assert cli.main(["hooks", "install", "claude"]) == 1
    assert cli.main(["hooks", "uninstall", "claude"]) == 1
    capsys.readouterr()

    # Mixed valid + invalid harness -> exit 1
    claude_cfg.write_text("{}", encoding="utf-8")
    assert cli.main(["hooks", "install", "claude", "unknown"]) == 1
    out = capsys.readouterr().out
    assert "[OK]" in out and "[ERR]" in out

    # Valid uninstall -> exit 0
    assert cli.main(["hooks", "uninstall", "claude"]) == 0


def test_config_normalize_lane_clamps_bounds():
    low = config._normalize_lane(
        {"id": "low", "provider": "ssh", "max_timeout_sec": -5, "job_slots": 0, "browser_slots": -1},
        0,
    )
    assert low["max_timeout_sec"] == 5
    assert low["job_slots"] == 1
    assert low["browser_slots"] == 0

    high = config._normalize_lane(
        {"id": "high", "provider": "modal", "max_timeout_sec": 999999, "job_slots": 500, "browser_slots": 120},
        1,
    )
    assert high["max_timeout_sec"] == 86400
    assert high["job_slots"] == 64
    assert high["browser_slots"] == 64

    normal = config._normalize_lane(
        {"id": "ok", "provider": "e2b", "max_timeout_sec": 600, "job_slots": 4, "browser_slots": 2},
        2,
    )
    assert normal["max_timeout_sec"] == 600
    assert normal["job_slots"] == 4
    assert normal["browser_slots"] == 2


def test_security_redact_and_delete_credentials_flock(monkeypatch):
    # Bare sbx_, fs_, and ib_ tokens must be redacted
    samples = [
        "error authenticating sbx_AbCdEf1234567890_xyz failed",
        "token fs_0123456789abcdef_secret rejected",
        "key ib_fedcba9876543210_tok invalid",
    ]
    for sample in samples:
        red = security.redact(sample)
        assert "[redacted]" in red
        assert "sbx_" not in red and "fs_" not in red and "ib_" not in red

    # delete_credentials coordinates via .{path.name}.lock exclusive flock
    cred_path = security.save_credentials("simular-test", {"api_key": "sbx_AbCdEf1234567890"})
    lock_path = cred_path.with_name(f".{cred_path.name}.lock")
    assert cred_path.is_file()
    assert lock_path.is_file()

    flock_ops: list[int] = []
    real_flock = fcntl.flock

    def spy_flock(fd, op):
        flock_ops.append(op)
        return real_flock(fd, op)

    monkeypatch.setattr(security.fcntl, "flock", spy_flock)
    assert security.delete_credentials("simular-test") is True
    assert not cred_path.exists()
    assert fcntl.LOCK_EX in flock_ops
    assert fcntl.LOCK_UN in flock_ops
    assert security.delete_credentials("simular-test") is False
