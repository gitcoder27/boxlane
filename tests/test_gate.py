"""Tests for Boxlane PreToolUse resource gate and multi-harness hook installer."""
from __future__ import annotations

import json
import pathlib

from boxlane import gate


def test_rewrite_auto_offloads_heavy_suites_and_preserves_trailing_log_sink():
    res = gate.rewrite_command("npx playwright test --workers=2")
    assert res is not None
    mode, rewritten = res
    assert mode == "offload"
    assert "run --browser -- npx playwright test --workers=2" in rewritten

    exp = gate.explain_rewrite("pytest -q > /tmp/run.log 2>&1")
    assert exp["action"] == "rewrite" and exp["mode"] == "offload"
    assert exp["rewritten"].endswith("> /tmp/run.log 2>&1")
    assert "-- pytest -q" in exp["rewritten"]
    assert len(exp["steps"]) >= 2

    res2 = gate.rewrite_command("pytest -q > /tmp/run.log 2>&1")
    assert res2 == ("offload", exp["rewritten"])


def test_rewrite_keeps_targeted_and_localhost_local():
    # Targeted single test file -> local test-slot, NOT remote offload
    res = gate.rewrite_command("pytest tests/test_core.py")
    assert res is not None
    assert res[0] == "test-slot"
    assert "slot test -- pytest tests/test_core.py" in res[1]

    # Localhost URL -> stays local
    res_local = gate.rewrite_command("npx playwright test http://127.0.0.1:3000")
    assert res_local is not None
    assert res_local[0] == "browser-slot"

    # Ordinary commands -> untouched
    assert gate.rewrite_command("git status") is None
    assert gate.rewrite_command("ls -la") is None
    assert gate.rewrite_command("boxlane run -- pytest") is None
    assert gate.rewrite_command("BOXLANE_NO_OFFLOAD=1 npm run build")[0] == "test-slot"


def test_harness_payload_schemas():
    # Claude Code
    out_c = gate.handle_payload({"tool_name": "Bash", "tool_input": {"command": "npm run build"}}, harness="claude")
    assert out_c is not None
    assert "run -- npm run build" in out_c["hookSpecificOutput"]["updatedInput"]["command"]

    # Codex CLI
    out_x = gate.handle_payload({"tool_name": "Bash", "tool_input": {"command": "cargo test"}}, harness="codex")
    assert out_x is not None
    assert out_x["hookSpecificOutput"]["permissionDecision"] == "allow"

    # Antigravity MUST always return {"decision": "allow"} even on passthrough
    out_ag_pass = gate.handle_payload({"toolCall": {"name": "run_command", "args": {"CommandLine": "git diff"}}}, harness="antigravity")
    assert out_ag_pass == {"decision": "allow"}

    out_ag_rw = gate.handle_payload({"toolCall": {"name": "run_command", "args": {"CommandLine": "npm test"}}}, harness="antigravity")
    assert out_ag_rw["decision"] == "allow"
    assert "run -- npm test" in out_ag_rw["overwrite"]["CommandLine"]


def test_hook_installer_install_and_uninstall(tmp_path: pathlib.Path):
    h = tmp_path / "fakehome"
    (h / ".claude").mkdir(parents=True)
    (h / ".codex").mkdir(parents=True)
    (h / ".gemini" / "config").mkdir(parents=True)

    for hid in ("claude", "codex", "antigravity", "opencode"):
        ok, msg = gate.install_hook(hid, base_home=h)
        assert ok, msg

    detected = {item["id"]: item for item in gate.detect_harnesses(base_home=h)}
    assert all(detected[k]["installed"] for k in ("claude", "codex", "antigravity", "opencode"))

    # Verify JSON structure is valid
    claude_cfg = json.loads((h / ".claude" / "settings.json").read_text())
    assert len(claude_cfg["hooks"]["PreToolUse"]) == 1

    ok_u, _ = gate.uninstall_hook("claude", base_home=h)
    assert ok_u
    assert gate.detect_harnesses(base_home=h)[0]["installed"] is False


def test_global_pause_custom_rules_and_diff_preview(tmp_path: pathlib.Path):
    from boxlane import config

    # Custom rules honored
    config.update_settings({"custom_offload_patterns": ["nx run-many"], "custom_local_patterns": ["prisma studio"]})
    assert gate.rewrite_command("nx run-many --target=test")[0] == "offload"
    assert gate.rewrite_command("prisma studio") is None

    # Global pause switch disables interception cleanly
    config.update_settings({"auto_offload_hooks": False})
    assert gate.handle_payload({"tool_name": "Bash", "tool_input": {"command": "npm run build"}}, harness="claude") is None
    assert gate.handle_payload({"toolCall": {"name": "run_command", "args": {"CommandLine": "npm test"}}}, harness="antigravity") == {"decision": "allow"}
    config.update_settings({"auto_offload_hooks": True})

    # Hook diff preview
    diff = gate.preview_hook_diff("claude", base_home=tmp_path)
    assert diff is not None and "PreToolUse" in diff["after_json"]


def test_dual_flag_docker_offload_and_custom_patterns_override_builtin(monkeypatch):
    from boxlane import config, platform as bl_platform

    # Dead EXPLICIT_SLOT_RE removed & find_executable used
    assert not hasattr(gate, "EXPLICIT_SLOT_RE")
    monkeypatch.setattr(bl_platform, "find_executable", lambda name: f"/custom/bin/{name}")
    assert gate.boxlane_bin() == "/custom/bin/boxlane"
    assert gate.boxlane_gate_bin() == "/custom/bin/boxlane-gate"

    # Combined Docker + test emits --docker
    exp_dt = gate.explain_rewrite("docker compose build && pytest -q")
    assert exp_dt["action"] == "rewrite" and exp_dt["mode"] == "offload"
    assert exp_dt["uses_docker"] is True and exp_dt["is_browser"] is False
    assert "run --docker -- " in exp_dt["rewritten"]

    # Combined Docker + browser emits both --browser and --docker
    exp_db = gate.explain_rewrite("docker compose up -d && npx playwright test")
    assert exp_db["action"] == "rewrite" and exp_db["mode"] == "offload"
    assert exp_db["uses_docker"] is True and exp_db["is_browser"] is True
    assert "run --browser --docker -- " in exp_db["rewritten"]

    # custom_offload_patterns overrides built-in TEST_BUILD_CMD_RE (mypy, tsc, eslint)
    config.update_settings({"custom_offload_patterns": ["mypy", "tsc", "eslint"]})
    for cmd, pat in (("mypy src/", "mypy"), ("tsc --noEmit", "tsc"), ("npx eslint src/", "eslint")):
        exp = gate.explain_rewrite(cmd)
        assert exp["action"] == "rewrite" and exp["mode"] == "offload"
        assert exp["matched_rule"] == f"custom_offload:{pat}"
        assert f"run -- {cmd}" in exp["rewritten"]

    # Custom offload attaches --docker when matched
    exp_cd = gate.explain_rewrite("docker compose build && mypy src/")
    assert exp_cd["mode"] == "offload" and exp_cd["uses_docker"] is True
    assert "run --docker -- " in exp_cd["rewritten"]

    # Still honors inline NO_OFFLOAD, env BOXLANE_NO_OFFLOAD=1, and custom_local precedence
    exp_inline_no = gate.explain_rewrite("BOXLANE_NO_OFFLOAD=1 mypy src/")
    assert exp_inline_no["mode"] == "test-slot"
    exp_local_wins = gate.explain_rewrite("mypy src/", custom_rules=(["mypy"], ["mypy"]))
    assert exp_local_wins["action"] == "passthrough" and exp_local_wins["matched_rule"] == "custom_local:mypy"
    monkeypatch.setenv("BOXLANE_NO_OFFLOAD", "1")
    exp_env_no = gate.explain_rewrite("mypy src/")
    assert exp_env_no["mode"] == "test-slot"


def test_hook_installer_guards_corrupt_json_shapes(tmp_path: pathlib.Path):
    h = tmp_path / "corrupt-home"
    claude_cfg = h / ".claude" / "settings.json"
    claude_cfg.parent.mkdir(parents=True)
    ag_cfg = h / ".gemini" / "config" / "hooks.json"
    ag_cfg.parent.mkdir(parents=True)

    # Non-dict root JSON
    claude_cfg.write_text(json.dumps(["not-an-object"]), encoding="utf-8")
    assert gate.install_hook("claude", base_home=h)[0] is False
    assert gate.uninstall_hook("claude", base_home=h)[0] is False
    assert json.loads(claude_cfg.read_text(encoding="utf-8")) == ["not-an-object"]

    # Non-dict "hooks" field (and preview_hook_diff does not crash)
    claude_cfg.write_text(json.dumps({"hooks": ["bad"]}), encoding="utf-8")
    ok_i, msg_i = gate.install_hook("claude", base_home=h)
    ok_u, msg_u = gate.uninstall_hook("claude", base_home=h)
    assert ok_i is False and "hooks" in msg_i
    assert ok_u is False and "hooks" in msg_u
    diff_bad = gate.preview_hook_diff("claude", base_home=h)
    assert diff_bad is not None and "PreToolUse" in diff_bad["after_json"]

    # Invalid syntax JSON rejected without clobbering existing file
    claude_cfg.write_text("{not valid json", encoding="utf-8")
    assert gate.install_hook("claude", base_home=h)[0] is False
    assert gate.uninstall_hook("claude", base_home=h)[0] is False
    assert claude_cfg.read_text(encoding="utf-8") == "{not valid json"

    # Non-list "PreToolUse" / "preToolUse" field
    claude_cfg.write_text(json.dumps({"hooks": {"PreToolUse": {"bad": 1}}}), encoding="utf-8")
    assert gate.install_hook("claude", base_home=h)[0] is False
    assert gate.uninstall_hook("claude", base_home=h)[0] is False

    ag_cfg.write_text(json.dumps({"hooks": {"preToolUse": "not-a-list"}}), encoding="utf-8")
    assert gate.install_hook("antigravity", base_home=h)[0] is False
    assert gate.uninstall_hook("antigravity", base_home=h)[0] is False


def test_hook_installer_preserves_unrelated_boxlane_path_hooks_and_cleans_tmp(tmp_path: pathlib.Path, monkeypatch):
    h = tmp_path / "unrelated-hook-home"
    claude_cfg = h / ".claude" / "settings.json"
    claude_cfg.parent.mkdir(parents=True)
    unrelated_entry = {
        "matcher": "Bash",
        "hooks": [{"type": "command", "command": "/home/user/projects/boxlane/scripts/audit-hook.sh"}],
    }
    claude_cfg.write_text(json.dumps({"hooks": {"PreToolUse": [unrelated_entry]}}), encoding="utf-8")

    # _is_boxlane_hook_entry must NOT match arbitrary paths containing "boxlane"
    assert gate._is_boxlane_hook_entry(unrelated_entry) is False
    assert gate._is_boxlane_hook_entry({"matcher": "Bash", "command": "/usr/bin/boxlane-gate --harness claude"}) is True
    assert gate._is_boxlane_hook_entry({"matcher": "Bash", "command": "boxlane gate --harness claude"}) is True

    # preview_hook_diff and install_hook must add Boxlane hook alongside unrelated hook
    diff = gate.preview_hook_diff("claude", base_home=h)
    assert diff is not None
    after = json.loads(diff["after_json"])
    assert len(after["hooks"]["PreToolUse"]) == 2
    assert unrelated_entry in after["hooks"]["PreToolUse"]

    ok_i, msg_i = gate.install_hook("claude", base_home=h)
    assert ok_i, msg_i
    installed = json.loads(claude_cfg.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert len(installed) == 2
    assert unrelated_entry in installed

    # uninstall_hook must remove ONLY Boxlane's entry and preserve unrelated_entry
    ok_u, msg_u = gate.uninstall_hook("claude", base_home=h)
    assert ok_u, msg_u
    remaining = json.loads(claude_cfg.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert remaining == [unrelated_entry]

    # Temp file cleanup on os.replace failure
    def boom_replace(_src, _dst):
        raise OSError("disk full")

    monkeypatch.setattr(gate.os, "replace", boom_replace)
    try:
        gate.install_hook("claude", base_home=h)
        assert False, "expected OSError"
    except OSError:
        pass
    leftover_tmps = [p for p in claude_cfg.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftover_tmps == []


def test_strip_quoted_prevents_false_local_redirect_on_quoted_comparisons():
    # Quoted '>' inside arguments must not trigger LOCAL_REDIRECT_RE
    assert gate.LOCAL_REDIRECT_RE.search(gate._strip_quoted('pytest -k "x > 1"')) is None
    assert gate.LOCAL_REDIRECT_RE.search(gate._strip_quoted("pytest -m 'a > b'")) is None
    assert gate.LOCAL_REDIRECT_RE.search(gate._strip_quoted('npx playwright test --grep "a > b"')) is None
    assert gate.LOCAL_REDIRECT_RE.search(gate._strip_quoted("pytest -q > out.log && echo done")) is not None

    # Browser and test commands with quoted '>' offload cleanly
    exp_pw = gate.explain_rewrite('npx playwright test --grep "x > 1"')
    assert exp_pw["action"] == "rewrite" and exp_pw["mode"] == "offload"
    assert exp_pw["is_browser"] is True

    exp_py_m = gate.explain_rewrite('pytest -m "x > 1"')
    assert exp_py_m["action"] == "rewrite" and exp_py_m["mode"] == "offload"

    exp_multi = gate.explain_rewrite('npm run build && pytest -k "x > 1"')
    assert exp_multi["action"] == "rewrite" and exp_multi["mode"] == "offload"

    # Trailing log sink is preserved outside remote wrap
    exp_sink = gate.explain_rewrite("pytest -q > out.log")
    assert exp_sink["action"] == "rewrite" and exp_sink["mode"] == "offload"
    assert exp_sink["rewritten"].endswith("> out.log")

    # Non-trailing unquoted redirect still stays local
    exp_mid_redir = gate.explain_rewrite("pytest -q > out.log && echo done")
    assert exp_mid_redir["action"] == "rewrite" and exp_mid_redir["mode"] == "test-slot"

    exp_pw_redir = gate.explain_rewrite("npx playwright test > out.log && echo done")
    assert exp_pw_redir["action"] == "rewrite" and exp_pw_redir["mode"] == "browser-slot"


def test_explain_rewrite_reports_hooks_paused_and_isolates_custom_rules(monkeypatch):
    from boxlane import config

    config.update_settings({"auto_offload_hooks": False})
    exp_paused = gate.explain_rewrite("pytest -q")
    assert exp_paused["action"] == "rewrite" and exp_paused["mode"] == "offload"
    assert exp_paused["hooks_paused"] is True

    # Also reported on early-return passthrough paths
    assert gate.explain_rewrite("")["hooks_paused"] is True
    assert gate.explain_rewrite("git status")["hooks_paused"] is True
    assert gate.explain_rewrite("sudo ls")["hooks_paused"] is True
    assert gate.explain_rewrite("boxlane run -- pytest")["hooks_paused"] is True

    # Explicit hooks_enabled overrides config
    assert gate.explain_rewrite("pytest -q", hooks_enabled=True)["hooks_paused"] is False
    config.update_settings({"auto_offload_hooks": True})
    assert gate.explain_rewrite("pytest -q")["hooks_paused"] is False
    assert gate.explain_rewrite("pytest -q", hooks_enabled=False)["hooks_paused"] is True

    # Passing custom_rules never touches host routing.json
    def fail_load():
        raise AssertionError("explain_rewrite must not read host config when custom_rules is passed")

    monkeypatch.setattr(config, "load_config", fail_load)
    exp_demo = gate.explain_rewrite("pytest -q", custom_rules=([], []))
    assert exp_demo["mode"] == "offload"
    assert exp_demo["hooks_paused"] is False
    exp_demo_paused = gate.explain_rewrite("pytest -q", custom_rules=([], []), hooks_enabled=False)
    assert exp_demo_paused["hooks_paused"] is True


