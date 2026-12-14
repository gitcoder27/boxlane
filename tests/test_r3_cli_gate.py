"""Round-3 unit tests for diagnostics, CLI commands/validation, gate env/locking, config export & security redaction."""
from __future__ import annotations

import concurrent.futures
import fcntl
import json
import os
import pathlib
import sys
import time

from boxlane import cli, config, diagnostics, gate, health, ledger, paths, providers, router, security


def test_collect_diagnostics_clean_and_degraded_without_stdout(capsys):
    paths.ensure_dirs()
    clean = diagnostics.collect_diagnostics()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""

    assert clean["ok"] is True
    assert clean["python"] == sys.version.split()[0]
    assert clean["warnings"] == []
    assert clean["tripped_breakers"] == []
    assert clean["credentials"]["ok"] is True
    assert "config_file" in clean["paths"]
    assert any(l["id"] == "local" for l in clean["lanes"])

    # Now introduce a permissive credential file, tripped instance breaker, and bad hook JSON
    bad_cred = paths.credentials_dir() / "modal-prod.json"
    bad_cred.write_text(json.dumps({"token_id": "ak-dummy1234567890"}), encoding="utf-8")
    os.chmod(bad_cred, 0o644)

    health.record("modal:modal-prod:work", False, reason="quota exhausted")
    health.record("ssh:hetzner-1", False, reason="connection refused")

    codex_cfg = paths.home_dir() / ".codex" / "hooks.json"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.write_text('["not-an-object"]', encoding="utf-8")

    degraded = diagnostics.collect_diagnostics()
    assert capsys.readouterr().out == ""
    assert degraded["ok"] is False
    assert degraded["credentials"]["ok"] is False
    assert len(degraded["tripped_breakers"]) == 2

    by_key = {b["key"]: b for b in degraded["tripped_breakers"]}
    mb = by_key["modal:modal-prod:work"]
    assert mb["provider"] == "modal"
    assert mb["lane_id"] == "modal-prod"
    assert mb["instance"] == "work"
    assert mb["remaining_sec"] > 0
    assert mb["failures"] >= 1
    assert mb["fails"] == mb["failures"]
    assert "quota exhausted" in mb["reason"]
    assert "boxlane lanes reset-health modal-prod" in mb["reset_hint"]
    assert "health.reset" in mb["reset_hint"]

    sb = by_key["ssh:hetzner-1"]
    assert sb["provider"] == "ssh"
    assert sb["lane_id"] == "hetzner-1"
    assert sb["instance"] == ""
    assert "boxlane lanes reset-health hetzner-1" in sb["reset_hint"]
    assert "health.reset" in sb["reset_hint"]

    hooks_by_id = {h["id"]: h for h in degraded["hooks"]}
    assert hooks_by_id["codex"]["json_valid"] is False
    assert any("codex" in w for w in degraded["warnings"])


def test_doctor_strict_exit_codes_and_default_stays_zero(capsys):
    paths.ensure_dirs()

    # Clean environment: both normal and --strict return 0
    assert cli.main(["doctor", "--strict"]) == 0
    capsys.readouterr()
    assert cli.main(["doctor", "--json", "--strict"]) == 0
    rep_ok = json.loads(capsys.readouterr().out)
    assert rep_ok["ok"] is True

    # Introduce a tripped breaker -> default returns 0, --strict returns 1
    health.record("e2b:e2b-main:sb-1", False, reason="timeout")

    assert cli.main(["doctor"]) == 0
    txt = capsys.readouterr().out
    assert "boxlane lanes reset-health e2b-main" in txt

    assert cli.main(["doctor", "--json"]) == 0
    rep_warn = json.loads(capsys.readouterr().out)
    assert rep_warn["ok"] is False

    assert cli.main(["doctor", "--strict"]) == 1
    capsys.readouterr()

    assert cli.main(["doctor", "--json", "--strict"]) == 1
    rep_strict = json.loads(capsys.readouterr().out)
    assert rep_strict["ok"] is False
    assert len(rep_strict["tripped_breakers"]) == 1


def test_lanes_reset_health_and_remove_clears_breakers(capsys):
    config.upsert_lane({"id": "e2b-main", "provider": "e2b", "label": "E2B Main", "enabled": True})
    config.upsert_lane({"id": "modal-1", "provider": "modal", "label": "Modal 1", "enabled": True})
    config.upsert_lane({"id": "ssh-2", "provider": "ssh", "label": "SSH 2", "enabled": True})

    health.record("e2b:e2b-main", False, reason="lane err")
    health.record("e2b:e2b-main:sb-1", False, reason="sb1 err")
    health.record("e2b:e2b-main:sb-2", False, reason="sb2 err")
    health.record("modal:modal-1:work", False, reason="modal err")
    health.record("ssh:ssh-2", False, reason="ssh err")

    # Unknown lane returns 1
    assert cli.main(["lanes", "reset-health", "ghost-lane"]) == 1
    assert "not found" in capsys.readouterr().out

    # Reset single lane clears both lane-level and instance-level breakers only for that lane
    assert cli.main(["lanes", "reset-health", "e2b-main"]) == 0
    out = capsys.readouterr().out
    assert "e2b-main" in out
    remaining = {k for k, v in health.read_all().items() if v.get("tripped")}
    assert remaining == {"modal:modal-1:work", "ssh:ssh-2"}

    # Reset all clears everything
    assert cli.main(["lanes", "reset-health"]) == 0
    capsys.readouterr()
    assert {k for k, v in health.read_all().items() if v.get("tripped")} == set()

    # lanes remove clears stale breakers for that lane
    health.record("modal:modal-1", False, reason="lane err")
    health.record("modal:modal-1:work", False, reason="prof err")
    health.record("ssh:ssh-2", False, reason="keep ssh")
    assert cli.main(["lanes", "remove", "modal-1"]) == 0
    capsys.readouterr()
    rem_after_lanes_rm = {k for k, v in health.read_all().items() if v.get("tripped")}
    assert rem_after_lanes_rm == {"ssh:ssh-2"}

    # provider remove also clears stale breakers
    health.record("ssh:ssh-2:host1", False, reason="host err")
    assert cli.main(["provider", "remove", "ssh-2"]) == 0
    capsys.readouterr()
    assert {k for k, v in health.read_all().items() if v.get("tripped")} == set()


def test_explain_passthrough_does_not_report_fake_cloud_route(capsys, monkeypatch):
    # Configure an enabled cloud lane to prove explain won't report it for passthrough commands
    config.upsert_lane({
        "id": "ssh-cloud",
        "provider": "ssh",
        "label": "SSH Cloud",
        "host": "build.example.com",
        "user": "ubuntu",
        "enabled": True,
    })

    def fail_simulate(*_args, **_kwargs):
        raise AssertionError("explain must not simulate a router lane for passthrough commands")

    monkeypatch.setattr(router, "simulate_route", fail_simulate)

    rc = cli.main(["explain", "--json", "--", "git", "status"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["gate"]["action"] == "passthrough"
    assert data["route"] is None

    rc_txt = cli.main(["explain", "--", "git", "status"])
    assert rc_txt == 0
    txt = capsys.readouterr().out
    assert "LOCAL DIRECT (passthrough" in txt
    assert "ssh-cloud" not in txt

    # Custom always-local rule also returns route=None
    config.update_settings({"custom_local_patterns": ["prisma studio"]})
    rc_custom = cli.main(["explain", "--json", "--", "prisma", "studio"])
    assert rc_custom == 0
    data_custom = json.loads(capsys.readouterr().out)
    assert data_custom["gate"]["action"] == "passthrough"
    assert data_custom["route"] is None


def test_provider_add_normalizes_id_before_saving_credentials(capsys, monkeypatch):
    drv = providers.get_driver("ssh")
    assert drv is not None
    monkeypatch.setattr(drv, "test_connection", lambda _lane: (True, "mock ok"))

    rc = cli.main([
        "provider",
        "add",
        "ssh",
        "--id",
        "---my-ssh---",
        "--host",
        "h.example",
        "--user",
        "u",
        "--cred",
        "key=val",
    ])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Added lane `my-ssh`" in out

    saved_lane = config.get_lane("my-ssh")
    assert saved_lane is not None
    assert saved_lane["id"] == "my-ssh"
    assert saved_lane["host"] == "h.example"
    assert saved_lane["user"] == "u"

    cred_file = paths.credentials_dir() / "ssh-my-ssh.json"
    assert cred_file.is_file()
    creds = security.load_credentials("ssh-my-ssh")
    assert creds["host"] == "h.example"
    assert creds["user"] == "u"
    assert creds["key"] == "val"

    # Bad --cred or --port exits 2
    assert cli.main(["provider", "add", "ssh", "--cred", "no-equals-sign"]) == 2
    assert "KEY=VAL" in capsys.readouterr().err
    assert cli.main(["provider", "add", "ssh", "--port", "99999"]) == 2
    assert "port" in capsys.readouterr().err.lower()


def test_slot_and_history_validation_and_filters(capsys, monkeypatch):
    def fail_dispatch(*_args, **_kwargs):
        raise AssertionError("invalid slot timeout must not dispatch")

    monkeypatch.setattr(router, "dispatch", fail_dispatch)

    for bad_t in ("0", "-5"):
        assert cli.main(["slot", "test", "--timeout", bad_t, "--", "echo", "hi"]) == 2
        assert "timeout" in capsys.readouterr().err.lower()
        assert cli.main(["slot", "--timeout", bad_t, "test", "--", "echo", "hi"]) == 2
        assert "timeout" in capsys.readouterr().err.lower()

    # Valid --timeout placed after `kind` is parsed cleanly and not swallowed into command
    seen_reqs = []

    def capture_dispatch(req, **_kwargs):
        seen_reqs.append(req)
        return type("Res", (), {"rc": 0, "stderr": ""})()

    monkeypatch.setattr(router, "dispatch", capture_dispatch)
    assert cli.main(["slot", "test", "--timeout", "45", "--", "echo", "hi"]) == 0
    assert len(seen_reqs) == 1
    assert seen_reqs[0].timeout_sec == 45
    assert seen_reqs[0].cmd == "echo hi"

    # Invalid history --hours and --limit -> exit 2
    for bad_args in (
        ["history", "--hours", "0"],
        ["history", "--hours", "-2"],
        ["history", "--hours", "nan"],
        ["history", "--limit", "0"],
        ["history", "--limit", "-1"],
    ):
        assert cli.main(bad_args) == 2
        assert capsys.readouterr().err.strip() != ""

    # Seed diverse history events
    now = time.time()
    ledger.record_event(
        lane_id="e2b-main",
        provider="e2b",
        instance="sb-1",
        cmd="npx playwright test tests/checkout.spec.ts",
        cwd="/repo/app",
        rc=1,
        started_epoch=now - 20,
        ended_epoch=now - 5,
        is_browser=True,
    )
    ledger.record_event(
        lane_id="e2b-main",
        provider="e2b",
        instance="sb-1",
        cmd="npx playwright test tests/login.spec.ts",
        cwd="/repo/app",
        rc=0,
        started_epoch=now - 30,
        ended_epoch=now - 22,
        is_browser=True,
    )
    ledger.record_event(
        lane_id="modal-1",
        provider="modal",
        instance="work",
        cmd="pytest -q tests/checkout_unit.py",
        cwd="/repo/app",
        rc=1,
        started_epoch=now - 40,
        ended_epoch=now - 35,
        is_browser=False,
    )

    rc = cli.main([
        "history",
        "--json",
        "--lane",
        "e2b-main",
        "--provider",
        "e2b",
        "--status",
        "failed",
        "--workload",
        "browser",
        "-q",
        "checkout",
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["total"] == 1
    assert len(payload["events"]) == 1
    ev = payload["events"][0]
    assert ev["lane_id"] == "e2b-main"
    assert ev["provider"] == "e2b"
    assert ev["ok"] is False
    assert ev["workload"] == "browser"
    assert "checkout" in ev["cmd"]

    # Text mode with --provider filter
    rc_txt = cli.main(["history", "--provider", "modal", "--status", "failed"])
    assert rc_txt == 0
    txt = capsys.readouterr().out
    assert "modal-1" in txt
    assert "e2b-main" not in txt


def test_gate_respects_all_no_offload_env_vars(monkeypatch):
    assert gate._env_no_offload() is None

    for var in ("VPS_RESOURCE_GATE_NO_OFFLOAD", "BOXLANE_LOCAL_ONLY", "BOXLANE_NO_OFFLOAD"):
        monkeypatch.setenv(var, "1")
        assert gate._env_no_offload() == var

        # Unit test stays in local test-slot instead of remote offload
        exp_t = gate.explain_rewrite("pytest -q")
        assert exp_t["action"] == "rewrite"
        assert exp_t["mode"] == "test-slot"

        # Playwright stays in local browser-slot instead of remote offload
        exp_b = gate.explain_rewrite("npx playwright test --workers=2")
        assert exp_b["action"] == "rewrite"
        assert exp_b["mode"] == "browser-slot"

        # Custom offload pattern does not offload when no-offload env var is set
        exp_c = gate.explain_rewrite("mypy src/", custom_rules=(["mypy"], []))
        assert exp_c["mode"] == "test-slot"

        # Claude PreToolUse handler routes to local slot, never `boxlane run`
        payload = gate.handle_payload({"tool_name": "Bash", "tool_input": {"command": "npm run build"}}, harness="claude")
        assert payload is not None
        cmd_out = payload["hookSpecificOutput"]["updatedInput"]["command"]
        assert "slot test -- npm run build" in cmd_out
        assert " run -- " not in cmd_out

        monkeypatch.delenv(var, raising=False)

    assert gate._env_no_offload() is None


def test_gate_hook_install_uninstall_uses_flock_and_is_concurrency_safe(tmp_path: pathlib.Path, monkeypatch):
    h = tmp_path / "hook-home"
    claude_cfg = h / ".claude" / "settings.json"
    claude_cfg.parent.mkdir(parents=True)
    unrelated = {"matcher": "Bash", "hooks": [{"type": "command", "command": "/usr/local/bin/audit.sh"}]}
    claude_cfg.write_text(json.dumps({"hooks": {"PreToolUse": [unrelated]}}), encoding="utf-8")

    flock_ops: list[int] = []
    real_flock = fcntl.flock

    def spy_flock(fd, op):
        flock_ops.append(op)
        return real_flock(fd, op)

    monkeypatch.setattr(gate.fcntl, "flock", spy_flock)
    ok_i, _ = gate.install_hook("claude", base_home=h)
    assert ok_i is True
    assert fcntl.LOCK_EX in flock_ops
    assert fcntl.LOCK_UN in flock_ops

    flock_ops.clear()
    ok_u, _ = gate.uninstall_hook("claude", base_home=h)
    assert ok_u is True
    assert fcntl.LOCK_EX in flock_ops
    assert fcntl.LOCK_UN in flock_ops

    # Lock file lives under lock_dir(), not inside .claude/
    assert not any(p.name.endswith(".lock") for p in claude_cfg.parent.iterdir())
    assert any(p.name.startswith("hook-") and p.name.endswith(".lock") for p in paths.lock_dir().iterdir())

    # Restore real flock and stress concurrent install/uninstall calls
    monkeypatch.setattr(gate.fcntl, "flock", real_flock)

    def worker(idx: int) -> tuple[bool, str]:
        if idx % 2 == 0:
            return gate.install_hook("claude", base_home=h)
        return gate.uninstall_hook("claude", base_home=h)

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(worker, range(24)))
    assert all(ok for ok, _ in results)

    # Resulting JSON is valid and preserves unrelated hook entry
    final = json.loads(claude_cfg.read_text(encoding="utf-8"))
    assert unrelated in final["hooks"]["PreToolUse"]
    assert sum(1 for e in final["hooks"]["PreToolUse"] if gate._is_boxlane_hook_entry(e)) <= 1


def test_config_sanitized_export_scrubs_compound_and_nested_secret_keys():
    config.save_config({
        "version": 1,
        "settings": {
            "auto_offload_hooks": True,
            "default_timeout_sec": 600,
            "custom_offload_patterns": [],
            "custom_local_patterns": [],
            "webhook_auth_secret": "shh-dont-export",
        },
        "lanes": [
            {
                "id": "modal-prod",
                "provider": "modal",
                "label": "Modal Prod",
                "enabled": True,
                "modal_token_id": "ak-1234567890abcdef",
                "modal_token_secret": "as-1234567890abcdef",
                "e2b_api_key": "e2b_1234567890abcdef",
                "ssh_passphrase": "my-passphrase",
                "gcp_credential_json": "{\"private\": true}",
                "has_credentials": True,
                "auth_fields": ["token_id"],
                "nested": {
                    "keep_me": "ok",
                    "service_token": "ghs_1234567890abcdef1234",
                    "items": [{"db_password": "pw", "region": "us-east"}],
                },
            },
            dict(config.DEFAULT_CONFIG["lanes"][0]),
        ],
    })

    exported = config.sanitized_export()
    assert "webhook_auth_secret" not in exported["settings"]
    assert exported["settings"]["default_timeout_sec"] == 600

    lane = next(l for l in exported["lanes"] if l["id"] == "modal-prod")
    for forbidden in (
        "modal_token_id",
        "modal_token_secret",
        "e2b_api_key",
        "ssh_passphrase",
        "gcp_credential_json",
    ):
        assert forbidden not in lane
    assert lane["has_credentials"] is True
    assert lane["auth_fields"] == ["token_id"]
    assert lane["nested"]["keep_me"] == "ok"
    assert "service_token" not in lane["nested"]
    assert lane["nested"]["items"] == [{"region": "us-east"}]


def test_security_redact_covers_modern_ci_and_cloud_token_prefixes():
    tokens = [
        "ghs_1234567890abcdef1234",
        "ghu_ABCDEF1234567890abcd",
        "ghr_9876543210fedcba9876",
        "glpat-AbCdEf1234567890_xy",
        "npm_0123456789abcdefABCD",
        "pypi-AgEIcHlwaS5vcmcCJDEyMzQ1Njc4",
        "AKIAIOSFODNN7EXAMPLE",
    ]
    for tok in tokens:
        red = security.redact(f"auth failed with {tok} on runner")
        assert tok not in red, f"token was not redacted: {tok}"
        assert "[redacted]" in red

    # Normal text without secrets remains untouched
    plain = "pytest passed 42 tests in 3.1s on runner"
    assert security.redact(plain) == plain
