"""Agent PreToolUse resource gate & one-command hook installer for Claude Code, Codex, Antigravity & OpenCode.

Automatically intercepts heavy builds, full test suites, and Playwright/E2E runs issued by AI
coding agents and routes them through `boxlane run` while keeping targeted single-file checks,
localhost/DB commands, and destructive ops untouched (or safely local-slot gated).
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import pathlib
import re
import shlex
import sys
import threading
from typing import Any, Iterator

from boxlane import config, ledger, platform as bl_platform
from boxlane.paths import ensure_dirs, home_dir, lock_dir
from boxlane.security import safe_key

ALREADY_ROUTED_RE = re.compile(
    r"\b(boxlane|instabox-run|ib-run|freestyle-run|fs-run|modal-run|md-run|daytona-run|dt-run|"
    r"altare-run|al-run|e2b-run|eb-run|codespaces-run|cs-run|box-run|bx-run)\b"
)
SKIP_SAFETY_RE = re.compile(
    r"\b(sudo|git\s+push|rm\s+-rf|chmod|chown|mkfs|dd\s+if=|systemctl|dev\s+(start|stop|restart|logs|status|ls|doctor|takeover))\b"
)
HEREDOC_RE = re.compile(r"<<-?\s*['\"]?\w+['\"]?")
VERSION_HELP_ONLY_RE = re.compile(r"^\s*\S+\s+(--version|-v|-V|--help|-h|install)\s*$")
LEADING_CD_RE = re.compile(r"^(\s*cd\s+((?:'[^']*'|\"[^\"]*\"|\S+))\s*&&\s*)(.+)$", re.DOTALL)
SHELL_META_RE = re.compile(r"[;&|><`$()\n\r]")

TRAILING_SINK_RE = re.compile(
    r"(?:"
    r"\s+(?:2>&1\s*\|\s*(?:tee(?:\s+-a)?\s+(?:'[^']*'|\"[^\"]*\"|\S+)|tail(?:\s+-\S+(?:\s+\d+)?)*|head(?:\s+-\S+(?:\s+\d+)?)*))"
    r"|\s+(?:\|\s*(?:tee(?:\s+-a)?\s+(?:'[^']*'|\"[^\"]*\"|\S+)|tail(?:\s+-\S+(?:\s+\d+)?)*|head(?:\s+-\S+(?:\s+\d+)?)*))"
    r"|\s+(?:(?:1|2|&)?>>?\s*(?:'[^']*'|\"[^\"]*\"|\S+)(?:\s+2>&1)?)"
    r"|\s+(?:2>&1)"
    r")+\s*$"
)

LEAD_PREFIX_RE = re.compile(
    r"^(?:"
    r"(?:[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|\"[^\"]*\"|\S+)\s+)"
    r"|(?:env\s+)|(?:time\s+)|(?:timeout\s+(?:-\S+\s+)*\S+\s+)"
    r"|(?:nice\s+(?:-n\s*\S+\s+|-\d+\s+)?)|(?:ionice\s+(?:-\S+\s+\S+\s+|-\S+\s+)*)"
    r")+"
)

BROWSER_CMD_RE = re.compile(
    r"^(?:"
    r"(?:\S*/)?playwright\s+(?:test|codegen|screenshot|pdf|open|cr|wk|ff)\b"
    r"|(?:npx|pnpm\s+exec|pnpm|yarn|bunx|bun)\s+(?:--yes\s+)?playwright\s+(?:test|codegen|screenshot|pdf)\b"
    r"|(?:npm|pnpm|yarn|bun)\s+(?:(?:-s|--silent)\s+)?(?:run\s+)?(?:test:e2e|e2e|test:browser|test:visual|verify:visual|visual:test|visual:verify|visual-verify|visual-test|screenshot|capture|craft-shots|ui-capture)\b"
    r"|(?:\S*/)?(?:chromium|chrome-headless-shell|google-chrome)(?:\s|$)"
    r"|(?:\S*/)?node\s+\S*(?:capture|screenshot|playwright|puppeteer|e2e|visual|browser)\S*\.(?:m?js|cjs|ts)\b"
    r"|(?:\S*/)?python3?(?:\.\d+)?\s+\S*(?:capture|screenshot|playwright|e2e|visual|browser)\S*\.py\b"
    r"|(?:(?:\S*/)?python3?(?:\.\d+)?\s+-m\s+|uv\s+run\s+|(?:\S*/)?)(?:pytest|py\.test)\b.*\b(?:e2e|playwright|browser)\b"
    r")",
    re.IGNORECASE,
)

TEST_BUILD_CMD_RE = re.compile(
    r"^(?:"
    r"(?:(?:\S*/)?node\s+|(?:\S*/)?npx\s+|pnpm\s+exec\s+|bunx\s+|(?:\S*/)?)?(?:vitest|jest|mocha|ava)\b"
    r"|(?:(?:\S*/)?python3?(?:\.\d+)?\s+-m\s+|uv\s+run\s+|(?:\S*/)?)(?:pytest|py\.test|mypy|pyright)\b"
    r"|(?:\S*/)?bun\s+test\b"
    r"|(?:npm|pnpm|yarn|bun)\s+(?:(?:-s|--silent|--prefix\s+\S+)\s+)*(?:run\s+)?(?:test|test:unit|test:integration|build|typecheck|type-check|check|lint|verify)\b"
    r"|(?:npx|pnpm\s+exec|bunx)\s+(?:tsc|vite|next|prisma|eslint|svelte-check|astro)\b"
    r"|(?:\S*/)?tsc(?:\s|$)"
    r"|(?:\S*/)?prisma\s+generate\b"
    r"|(?:\S*/)?(?:vite|next|webpack|esbuild|turbo|rollup)\s+build\b"
    r"|(?:\S*/)?cargo\s+(?:test|build|check|clippy)\b"
    r"|(?:\S*/)?go\s+(?:test|build)\b"
    r"|(?:\S*/)?make(?:\s+-\S+)*\s+(?:[A-Za-z0-9_:-]+\s+)*(?:test|check|build|verify|lint|typecheck)\b"
    r")",
    re.IGNORECASE,
)

HEAVY_OFFLOAD_CMD_RE = re.compile(
    r"^(?:"
    r"(?:npm|pnpm|yarn|bun)\s+(?:(?:-s|--silent|--prefix\s+\S+)\s+)*(?:run\s+)?(?:test|test:unit|test:integration|build|verify)\b"
    r"|(?:(?:\S*/)?node\s+|(?:\S*/)?npx\s+|pnpm\s+exec\s+|bunx\s+|(?:\S*/)?)?(?:vitest|jest|mocha|ava)\b"
    r"|(?:(?:\S*/)?python3?(?:\.\d+)?\s+-m\s+|uv\s+run\s+|(?:\S*/)?)(?:pytest|py\.test)\b"
    r"|(?:\S*/)?bun\s+test\b"
    r"|(?:\S*/)?(?:vite|next|webpack|esbuild|turbo|rollup)\s+build\b"
    r"|(?:npx|pnpm\s+exec|bunx)\s+(?:vite|next)\s+build\b"
    r"|(?:\S*/)?cargo\s+(?:test|build)\b"
    r"|(?:\S*/)?go\s+(?:test|build)\b"
    r"|(?:\S*/)?make(?:\s+-\S+)*\s+(?:[A-Za-z0-9_:-]+\s+)*(?:test|build|verify)\b"
    r")",
    re.IGNORECASE,
)

TARGETED_TEST_RE = re.compile(
    r"(?:\.(?:test|spec)\.[mc]?[jt]sx?\b|\btests?/\S+\.py\b|\s(?:-k|-t|-g|--grep|--testNamePattern)\s+\S+)",
    re.IGNORECASE,
)

MUST_STAY_LOCAL_RE = re.compile(
    r"(?:"
    r"\b(?:127\.0\.0\.1|localhost|::1)\b|\.ts\.net\b|https?://"
    r"|\b(?:DATABASE_URL|REDIS_URL|PGHOST|PGPORT|MYSQL_HOST|SQLITE_PATH)\b"
    r"|\b(?:psql|redis-cli|sqlite3)\b"
    r"|\bdocker\s+(?:exec|ps|logs|inspect)\b"
    r"|\b(?:sed|awk|tee|git|mv|cp|rm|patch|curl|wget)\b"
    r"|(?:^|\s)(?:-u|--update|--updateSnapshot|--write|--fix|--basetemp)(?:=|\s|$)"
    r"|\b(?:SHOTS|OUT|OUTPUT_DIR)="
    r"|(?<![A-Za-z0-9_])(?:/tmp/|/home/|/Users/|/var/|/etc/|/run/)"
    r")",
    re.IGNORECASE,
)

NO_OFFLOAD_ENV_VARS = ("BOXLANE_NO_OFFLOAD", "VPS_RESOURCE_GATE_NO_OFFLOAD", "BOXLANE_LOCAL_ONLY")
NO_OFFLOAD_INLINE_RE = re.compile(r"\b(?:BOXLANE_NO_OFFLOAD|VPS_RESOURCE_GATE_NO_OFFLOAD|BOXLANE_LOCAL_ONLY)=1\b")


def _env_no_offload() -> str | None:
    for var in NO_OFFLOAD_ENV_VARS:
        if os.environ.get(var) == "1":
            return var
    return None
LEADING_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|\"[^\"]*\"|\S+)\s+")
BROWSER_OFFLOAD_VERB_RE = re.compile(r"\b(?:playwright\s+test|test:e2e|test:browser|e2e)\b", re.IGNORECASE)
LOCAL_REDIRECT_RE = re.compile(r"(?:^|[^0-9])>>?\s*(?!/dev/null\b)(?!&\d)")


def boxlane_bin() -> str:
    return bl_platform.find_executable("boxlane") or "boxlane"


def boxlane_gate_bin() -> str:
    return bl_platform.find_executable("boxlane-gate") or f"{boxlane_bin()} gate"


def split_shell_segments(cmd: str) -> list[str]:
    segs: list[str] = []
    buf: list[str] = []
    in_sq = in_dq = esc = False
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if esc:
            buf.append(ch)
            esc = False
            i += 1
            continue
        if ch == "\\" and not in_sq:
            buf.append(ch)
            esc = True
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            buf.append(ch)
            i += 1
            continue
        if not in_sq and not in_dq:
            if ch in (";", "\n"):
                seg = "".join(buf).strip()
                if seg:
                    segs.append(seg)
                buf = []
                i += 1
                continue
            if cmd[i : i + 2] in ("&&", "||"):
                seg = "".join(buf).strip()
                if seg:
                    segs.append(seg)
                buf = []
                i += 2
                continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        segs.append(tail)
    return segs


def _quotes_balanced(text: str) -> bool:
    in_sq = in_dq = esc = False
    for ch in text:
        if esc:
            esc = False
            continue
        if ch == "\\" and not in_sq:
            esc = True
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
    return not in_sq and not in_dq and not esc


def _strip_quoted(text: str) -> str:
    """Replace single- and double-quoted segments with spaces so quoted `>` isn't treated as a shell redirect."""
    out: list[str] = []
    in_sq = in_dq = esc = False
    for ch in text:
        if esc:
            if not in_dq:
                out.append(" ")
            esc = False
            continue
        if ch == "\\" and not in_sq:
            esc = True
            if not in_dq:
                out.append(" ")
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            out.append(" ")
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            out.append(" ")
            continue
        if not in_sq and not in_dq:
            out.append(ch)
        else:
            out.append(" ")
    return "".join(out)


def _split_trailing_sink(body: str) -> tuple[str, str]:
    m = TRAILING_SINK_RE.search(body)
    if not m:
        return body, ""
    core = body[: m.start()].rstrip()
    sink = body[m.start() :]
    if not core or not _quotes_balanced(core):
        return body, ""
    return core, sink


def _analyze_segments(body: str) -> tuple[list[str], bool, bool]:
    clean: list[str] = []
    is_browser = is_test = False
    for raw_seg in split_shell_segments(body):
        seg = LEAD_PREFIX_RE.sub("", raw_seg).strip()
        if not seg or VERSION_HELP_ONLY_RE.match(seg):
            continue
        clean.append(seg)
        if BROWSER_CMD_RE.match(seg):
            is_browser = True
        elif TEST_BUILD_CMD_RE.match(seg):
            is_test = True
    return clean, is_browser, is_test


def _can_offload_test(body: str, cd_target: str | None, segs: list[str], raw_cmd: str) -> bool:
    if _env_no_offload() or NO_OFFLOAD_INLINE_RE.search(raw_cmd):
        return False
    if cd_target and cd_target.strip("'\"").startswith("/tmp"):
        return False
    if MUST_STAY_LOCAL_RE.search(body) or LOCAL_REDIRECT_RE.search(_strip_quoted(body)):
        return False
    heavy = [s for s in segs if HEAVY_OFFLOAD_CMD_RE.match(s)]
    if not heavy:
        return False
    if len(segs) == 1 and TARGETED_TEST_RE.search(heavy[0]):
        return False
    return True


def _can_offload_browser(body: str, cd_target: str | None, segs: list[str], raw_cmd: str) -> bool:
    if _env_no_offload() or NO_OFFLOAD_INLINE_RE.search(raw_cmd):
        return False
    if cd_target and cd_target.strip("'\"").startswith("/tmp"):
        return False
    if MUST_STAY_LOCAL_RE.search(body) or LOCAL_REDIRECT_RE.search(_strip_quoted(body)):
        return False
    bsegs = [s for s in segs if BROWSER_CMD_RE.match(s)]
    return bool(bsegs) and all(BROWSER_OFFLOAD_VERB_RE.search(s) for s in bsegs)


def _format_wrapped(prefix: str, runner_cmd: str, body: str, sink: str) -> str:
    if not SHELL_META_RE.search(body) and not LEADING_ENV_ASSIGN_RE.match(body):
        return f"{prefix}{runner_cmd} -- {body}{sink}"
    return f"{prefix}{runner_cmd} -- bash -c {shlex.quote(body)}{sink}"


def _custom_rule_lists() -> tuple[list[str], list[str]]:
    try:
        settings = config.load_config().get("settings") or {}
    except Exception:
        return [], []
    offload = [str(p).strip() for p in (settings.get("custom_offload_patterns") or []) if str(p).strip()]
    local = [str(p).strip() for p in (settings.get("custom_local_patterns") or []) if str(p).strip()]
    return offload, local


def _matches_any_pattern(text: str, patterns: list[str]) -> str | None:
    for pat in patterns:
        try:
            if re.search(pat, text, re.IGNORECASE):
                return pat
        except re.error:
            if pat.lower() in text.lower():
                return pat
    return None


def explain_rewrite(
    cmd: str,
    *,
    custom_rules: tuple[list[str], list[str]] | dict[str, Any] | None = None,
    boxlane_cmd: str | None = None,
    hooks_enabled: bool | None = None,
) -> dict[str, Any]:
    """Analyze a shell command and return decision, rewritten command, and step-by-step rule trace."""
    loaded_settings: dict[str, Any] | None = None
    if hooks_enabled is not None:
        effective_hooks_enabled = bool(hooks_enabled)
    elif custom_rules is None:
        try:
            loaded_settings = config.load_config().get("settings") or {}
        except Exception:
            loaded_settings = {}
        effective_hooks_enabled = bool(loaded_settings.get("auto_offload_hooks", True))
    else:
        effective_hooks_enabled = True
    hooks_paused = not effective_hooks_enabled

    stripped = (cmd or "").strip()
    steps: list[str] = []
    if not stripped:
        return {
            "action": "passthrough",
            "mode": None,
            "rewritten": stripped,
            "matched_rule": "empty",
            "reason": "Empty command",
            "steps": ["No command provided"],
            "trailing_sink": "",
            "is_browser": False,
            "uses_docker": False,
            "hooks_paused": hooks_paused,
        }

    if ALREADY_ROUTED_RE.search(stripped):
        return {
            "action": "passthrough",
            "mode": None,
            "rewritten": stripped,
            "matched_rule": "already_routed",
            "reason": "Command already invokes Boxlane or an offload wrapper",
            "steps": ["Detected existing offload wrapper; passing through untouched"],
            "trailing_sink": "",
            "is_browser": False,
            "uses_docker": False,
            "hooks_paused": hooks_paused,
        }
    if SKIP_SAFETY_RE.search(stripped):
        return {
            "action": "passthrough",
            "mode": None,
            "rewritten": stripped,
            "matched_rule": "safety_skip",
            "reason": "System or destructive command always stays untouched",
            "steps": ["Matched safety guard (sudo, git push, systemctl, dev CLI); untouched"],
            "trailing_sink": "",
            "is_browser": False,
            "uses_docker": False,
            "hooks_paused": hooks_paused,
        }
    if HEREDOC_RE.search(stripped):
        return {
            "action": "passthrough",
            "mode": None,
            "rewritten": stripped,
            "matched_rule": "heredoc",
            "reason": "Heredoc scripts stay local without rewriting",
            "steps": ["Detected shell heredoc; untouched"],
            "trailing_sink": "",
            "is_browser": False,
            "uses_docker": False,
            "hooks_paused": hooks_paused,
        }

    prefix = ""
    cd_target = None
    body = stripped
    m = LEADING_CD_RE.match(stripped)
    if m:
        prefix = m.group(1)
        cd_target = m.group(2)
        body = m.group(3).strip()
        steps.append(f"Preserved leading directory change: cd {cd_target}")

    core, sink = _split_trailing_sink(body)
    if sink:
        steps.append(f"Preserved trailing log sink outside remote wrap: {sink.strip()}")

    if custom_rules is None:
        if loaded_settings is not None:
            custom_offload = [str(p).strip() for p in (loaded_settings.get("custom_offload_patterns") or []) if str(p).strip()]
            custom_local = [str(p).strip() for p in (loaded_settings.get("custom_local_patterns") or []) if str(p).strip()]
        else:
            custom_offload, custom_local = _custom_rule_lists()
    elif isinstance(custom_rules, dict):
        custom_offload = [str(p).strip() for p in (custom_rules.get("custom_offload_patterns") or []) if str(p).strip()]
        custom_local = [str(p).strip() for p in (custom_rules.get("custom_local_patterns") or []) if str(p).strip()]
    else:
        raw_offload, raw_local = custom_rules
        custom_offload = [str(p).strip() for p in (raw_offload or []) if str(p).strip()]
        custom_local = [str(p).strip() for p in (raw_local or []) if str(p).strip()]
    bl = boxlane_cmd.strip() if isinstance(boxlane_cmd, str) and boxlane_cmd.strip() else boxlane_bin()
    segs, matched_browser, matched_test = _analyze_segments(core)
    uses_docker = ledger.detect_workload_flags(core)[1] or any(ledger.DOCKER_EXEC_RE.search(s) for s in segs)

    local_pat = _matches_any_pattern(core, custom_local)
    if local_pat:
        steps.append(f"Matched custom always-local rule: {local_pat}")
        return {
            "action": "passthrough",
            "mode": None,
            "rewritten": stripped,
            "matched_rule": f"custom_local:{local_pat}",
            "reason": f"Kept local by custom rule ({local_pat})",
            "steps": steps,
            "trailing_sink": sink.strip(),
            "is_browser": False,
            "uses_docker": uses_docker,
            "hooks_paused": hooks_paused,
        }

    offload_pat = _matches_any_pattern(core, custom_offload)
    no_offload = bool(_env_no_offload()) or bool(NO_OFFLOAD_INLINE_RE.search(stripped))
    if offload_pat and not no_offload:
        steps.append(f"Matched custom always-offload rule: {offload_pat}")
        flags = (" --browser" if matched_browser else "") + (" --docker" if uses_docker else "")
        rewritten = _format_wrapped(prefix, f"{bl} run{flags}", core, sink)
        return {
            "action": "rewrite",
            "mode": "offload",
            "rewritten": rewritten,
            "matched_rule": f"custom_offload:{offload_pat}",
            "reason": f"Auto-offloaded via custom rule ({offload_pat})",
            "steps": steps,
            "trailing_sink": sink.strip(),
            "is_browser": matched_browser,
            "uses_docker": uses_docker,
            "hooks_paused": hooks_paused,
        }

    if matched_browser:
        steps.append("Classified as browser / Playwright workload")
        if _can_offload_browser(core, cd_target, segs, stripped):
            steps.append("No localhost, DB, or host-path dependency detected; eligible for remote offload")
            docker_flag = " --docker" if uses_docker else ""
            rewritten = _format_wrapped(prefix, f"{bl} run --browser{docker_flag}", core, sink)
            return {
                "action": "rewrite",
                "mode": "offload",
                "rewritten": rewritten,
                "matched_rule": "browser_offload",
                "reason": "Self-contained Playwright/browser suite routed to remote fleet",
                "steps": steps,
                "trailing_sink": sink.strip(),
                "is_browser": True,
                "uses_docker": uses_docker,
                "hooks_paused": hooks_paused,
            }
        steps.append("Requires local host access or explicit no-offload; bounded to local browser slot")
        rewritten = _format_wrapped(prefix, f"{bl} slot browser", core, sink)
        return {
            "action": "rewrite",
            "mode": "browser-slot",
            "rewritten": rewritten,
            "matched_rule": "browser_local_slot",
            "reason": "Bounded to local browser concurrency slot to protect host resources",
            "steps": steps,
            "trailing_sink": sink.strip(),
            "is_browser": True,
            "uses_docker": uses_docker,
            "hooks_paused": hooks_paused,
        }

    if matched_test:
        steps.append("Classified as test, build, or typecheck workload")
        if _can_offload_test(core, cd_target, segs, stripped):
            steps.append("Full suite or heavy build with no localhost/DB dependency; eligible for remote offload")
            docker_flag = " --docker" if uses_docker else ""
            rewritten = _format_wrapped(prefix, f"{bl} run{docker_flag}", core, sink)
            return {
                "action": "rewrite",
                "mode": "offload",
                "rewritten": rewritten,
                "matched_rule": "heavy_test_build_offload",
                "reason": "Heavy test or build suite routed automatically across Boxlane fleet",
                "steps": steps,
                "trailing_sink": sink.strip(),
                "is_browser": False,
                "uses_docker": uses_docker,
                "hooks_paused": hooks_paused,
            }
        if len(segs) == 1 and TARGETED_TEST_RE.search(segs[0]):
            steps.append("Single targeted test file or filter detected; kept fast in local test slot")
        else:
            steps.append("Localhost, DB, snapshot update, or no-offload detected; bounded to local test slot")
        rewritten = _format_wrapped(prefix, f"{bl} slot test", core, sink)
        return {
            "action": "rewrite",
            "mode": "test-slot",
            "rewritten": rewritten,
            "matched_rule": "test_local_slot",
            "reason": "Fast targeted check or local-dependency command gated inside local test slot",
            "steps": steps,
            "trailing_sink": sink.strip(),
            "is_browser": False,
            "uses_docker": uses_docker,
            "hooks_paused": hooks_paused,
        }

    steps.append("Ordinary shell command (not a heavy build, test, or browser runner)")
    return {
        "action": "passthrough",
        "mode": None,
        "rewritten": stripped,
        "matched_rule": "passthrough",
        "reason": "Runs directly on local host without interception",
        "steps": steps,
        "trailing_sink": sink.strip(),
        "is_browser": False,
        "uses_docker": uses_docker,
        "hooks_paused": hooks_paused,
    }


def rewrite_command(cmd: str) -> tuple[str, str] | None:
    """Return (mode, rewritten_cmd) where mode is 'offload', 'browser-slot', or 'test-slot'."""
    info = explain_rewrite(cmd)
    if info["action"] != "rewrite" or not info["mode"]:
        return None
    return str(info["mode"]), str(info["rewritten"])


def _reason_for(mode: str) -> str:
    if mode == "offload":
        return "Auto-offloaded heavy build/test/Playwright suite via Boxlane (override with BOXLANE_NO_OFFLOAD=1)."
    return f"Auto-gated locally with Boxlane `{mode}` to protect host CPU/RAM."


def handle_payload(data: dict[str, Any], harness: str = "auto") -> dict[str, Any] | None:
    if harness == "auto":
        harness = "antigravity" if "toolCall" in data else "claude"

    # Respect global pause switch in routing.json settings
    try:
        hooks_enabled = bool(config.load_config().get("settings", {}).get("auto_offload_hooks", True))
    except Exception:
        hooks_enabled = True
    if not hooks_enabled:
        return {"decision": "allow"} if harness == "antigravity" else None

    if harness == "antigravity":
        tc = data.get("toolCall")
        if not isinstance(tc, dict) or tc.get("name") != "run_command":
            return {"decision": "allow"}
        args = tc.get("args")
        cmd = args.get("CommandLine") if isinstance(args, dict) else None
        if not isinstance(cmd, str) or not cmd.strip():
            return {"decision": "allow"}
        res = rewrite_command(cmd)
        if not res:
            return {"decision": "allow"}
        mode, rewritten = res
        return {"decision": "allow", "reason": _reason_for(mode), "overwrite": {"CommandLine": rewritten}}

    if data.get("tool_name") != "Bash":
        return None
    tinput = data.get("tool_input")
    cmd = tinput.get("command") if isinstance(tinput, dict) else None
    if not isinstance(cmd, str) or not cmd.strip():
        return None
    res = rewrite_command(cmd)
    if not res:
        return None
    mode, rewritten = res
    updated = dict(tinput)
    updated["command"] = rewritten

    if harness == "codex":
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "permissionDecisionReason": _reason_for(mode),
                "updatedInput": updated,
            }
        }
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": updated}}


# ---------- Hook detection & installer for AI agent harnesses ----------

def _harness_targets(base_home: pathlib.Path | None = None) -> list[dict[str, Any]]:
    h = base_home or home_dir()
    return [
        {
            "id": "claude",
            "name": "Claude Code",
            "config_path": h / ".claude" / "settings.json",
            "detect_dir": h / ".claude",
            "schema": "claude",
        },
        {
            "id": "codex",
            "name": "Codex CLI",
            "config_path": h / ".codex" / "hooks.json",
            "detect_dir": h / ".codex",
            "schema": "codex",
        },
        {
            "id": "antigravity",
            "name": "Antigravity",
            "config_path": h / ".gemini" / "config" / "hooks.json",
            "detect_dir": h / ".gemini",
            "schema": "antigravity",
        },
        {
            "id": "opencode",
            "name": "OpenCode",
            "config_path": h / ".config" / "opencode" / "boxlane-hook.json",
            "detect_dir": h / ".config" / "opencode",
            "schema": "claude",
        },
    ]


def _is_boxlane_hook_entry(entry: Any) -> bool:
    try:
        text = json.dumps(entry)
    except Exception:
        text = str(entry)
    return "boxlane-gate" in text or "boxlane gate" in text


def _hook_installed_in_file(path: pathlib.Path) -> bool:
    if not path.is_file():
        return False
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        return "boxlane-gate" in text or "boxlane gate" in text
    except OSError:
        return False


def detect_harnesses(base_home: pathlib.Path | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in _harness_targets(base_home):
        out.append({
            "id": item["id"],
            "name": item["name"],
            "detected": item["detect_dir"].exists(),
            "installed": _hook_installed_in_file(item["config_path"]),
            "config_path": str(item["config_path"]),
        })
    return out


@contextlib.contextmanager
def _hook_lock(cfg_path: pathlib.Path) -> Iterator[None]:
    """Exclusive flock serializing read-modify-write on an agent harness hook config file."""
    ensure_dirs()
    ld = lock_dir()
    ld.mkdir(parents=True, exist_ok=True)
    resolved = str(cfg_path.resolve())
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:12]
    key_part = safe_key(resolved)
    if len(key_part) > 80:
        key_part = key_part[-80:]
    lpath = ld / f"hook-{key_part}-{digest}.lock"
    fd = os.open(str(lpath), os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


def install_hook(harness_id: str, base_home: pathlib.Path | None = None) -> tuple[bool, str]:
    target = next((t for t in _harness_targets(base_home) if t["id"] == harness_id), None)
    if target is None:
        return False, f"Unknown harness `{harness_id}`"
    cfg_path: pathlib.Path = target["config_path"]
    cmd = f"{boxlane_gate_bin()} --harness {target['schema']}"

    with _hook_lock(cfg_path):
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        data: dict[str, Any] = {}
        if cfg_path.is_file():
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            except Exception:
                return False, f"Existing config at {cfg_path} is not valid JSON"
            if not isinstance(loaded, dict):
                return False, f"Existing config at {cfg_path} must be a JSON object"
            data = loaded

        if "hooks" not in data:
            data["hooks"] = {}
        hooks = data["hooks"]
        if not isinstance(hooks, dict):
            return False, f"Existing config at {cfg_path} has non-object `hooks` field"

        hook_key = "preToolUse" if target["schema"] == "antigravity" else "PreToolUse"
        if hook_key not in hooks:
            hooks[hook_key] = []
        pre = hooks[hook_key]
        if not isinstance(pre, list):
            return False, f"Existing config at {cfg_path} has non-list `hooks.{hook_key}` field"

        if not any(_is_boxlane_hook_entry(e) for e in pre):
            if target["schema"] == "antigravity":
                pre.append({"matcher": "run_command", "command": cmd})
            else:
                pre.append({"matcher": "Bash", "hooks": [{"type": "command", "command": cmd}]})

        tmp = cfg_path.with_name(f".{cfg_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, cfg_path)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    return True, f"Installed Boxlane PreToolUse hook for {target['name']} at {cfg_path}"


def uninstall_hook(harness_id: str, base_home: pathlib.Path | None = None) -> tuple[bool, str]:
    target = next((t for t in _harness_targets(base_home) if t["id"] == harness_id), None)
    if target is None:
        return False, f"Unknown harness `{harness_id}`"
    cfg_path: pathlib.Path = target["config_path"]

    with _hook_lock(cfg_path):
        if not cfg_path.is_file():
            return True, f"No hook file found for {target['name']}"
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            return False, f"Cannot parse {cfg_path}"
        if not isinstance(data, dict):
            return False, f"Existing config at {cfg_path} must be a JSON object"
        if "hooks" in data:
            hooks = data["hooks"]
            if not isinstance(hooks, dict):
                return False, f"Existing config at {cfg_path} has non-object `hooks` field"
            for key in ("PreToolUse", "preToolUse"):
                if key in hooks:
                    if not isinstance(hooks[key], list):
                        return False, f"Existing config at {cfg_path} has non-list `hooks.{key}` field"
                    hooks[key] = [e for e in hooks[key] if not _is_boxlane_hook_entry(e)]
        tmp = cfg_path.with_name(f".{cfg_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, cfg_path)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    return True, f"Removed Boxlane hook from {target['name']}"


def preview_hook_diff(harness_id: str, base_home: pathlib.Path | None = None) -> dict[str, Any] | None:
    """Preview the exact JSON configuration Boxlane will write for a harness before installing."""
    target = next((t for t in _harness_targets(base_home) if t["id"] == harness_id), None)
    if target is None:
        return None
    cfg_path: pathlib.Path = target["config_path"]
    cmd = f"{boxlane_gate_bin()} --harness {target['schema']}"
    before: dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                before = loaded
        except Exception:
            before = {}
    after = json.loads(json.dumps(before))
    hook_key = "preToolUse" if target["schema"] == "antigravity" else "PreToolUse"
    entry = (
        {"matcher": "run_command", "command": cmd}
        if target["schema"] == "antigravity"
        else {"matcher": "Bash", "hooks": [{"type": "command", "command": cmd}]}
    )
    hooks = after.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
        after["hooks"] = hooks
    pre = hooks.get(hook_key)
    if not isinstance(pre, list):
        pre = []
        hooks[hook_key] = pre
    if not any(_is_boxlane_hook_entry(e) for e in pre):
        pre.append(entry)
    return {
        "id": target["id"],
        "name": target["name"],
        "config_path": str(cfg_path),
        "installed": _hook_installed_in_file(cfg_path),
        "entry": entry,
        "before_json": json.dumps(before, indent=2),
        "after_json": json.dumps(after, indent=2),
    }


def ecosystem_guides(boxlane_cmd: str | None = None) -> list[dict[str, str]]:
    """Manual integration snippets for additional AI coding editors and shells."""
    bl = boxlane_cmd.strip() if isinstance(boxlane_cmd, str) and boxlane_cmd.strip() else boxlane_bin()
    return [
        {
            "id": "cursor",
            "name": "Cursor",
            "summary": "Add a project rule in .cursor/rules/boxlane.mdc so agent terminal commands use Boxlane.",
            "snippet": f"For full test suites, builds, and Playwright E2E runs, wrap shell commands with `{bl} run -- <cmd>` (add `--browser` for Playwright and `--docker` for Docker).",
        },
        {
            "id": "windsurf",
            "name": "Windsurf",
            "summary": "Add a workspace rule in .windsurfrules to route heavy builds and E2E suites off local CPU.",
            "snippet": f"Offload full builds/tests via `{bl} run -- <cmd>` and Playwright suites via `{bl} run --browser -- <cmd>`.",
        },
        {
            "id": "gemini-cli",
            "name": "Gemini CLI",
            "summary": "Include Boxlane routing guidance in GEMINI.md or wrap shell calls directly.",
            "snippet": f"Run full suites via `{bl} run -- <cmd>`; keep single-file checks local.",
        },
        {
            "id": "cline",
            "name": "Cline / Roo Code",
            "summary": "Add a custom instruction so autonomous test loops never saturate your laptop.",
            "snippet": f"Use `{bl} run -- pytest -q` or `{bl} run --browser -- npx playwright test` for full verification runs.",
        },
        {
            "id": "shell",
            "name": "Any Shell / CI",
            "summary": "Drop-in shell aliases for manual terminal use or CI job offloading.",
            "snippet": f"alias br='{bl} run --'\nalias brb='{bl} run --browser --'\nalias brd='{bl} run --docker --'",
        },
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="boxlane-gate")
    parser.add_argument("--harness", choices=["auto", "claude", "codex", "antigravity"], default="auto")
    args = parser.parse_args(argv)
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0
    if not isinstance(data, dict):
        return 0
    out = handle_payload(data, harness=args.harness)
    if out is not None:
        sys.stdout.write(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
