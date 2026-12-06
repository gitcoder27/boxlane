"""Agent PreToolUse resource gate & one-command hook installer for Claude Code, Codex, Antigravity & OpenCode.

Automatically intercepts heavy builds, full test suites, and Playwright/E2E runs issued by AI
coding agents and routes them through `boxlane run` while keeping targeted single-file checks,
localhost/DB commands, and destructive ops untouched (or safely local-slot gated).
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shlex
import shutil
import sys
from typing import Any

from boxlane.paths import home_dir

ALREADY_ROUTED_RE = re.compile(
    r"\b(boxlane|instabox-run|ib-run|freestyle-run|fs-run|modal-run|md-run|daytona-run|dt-run|"
    r"altare-run|al-run|e2b-run|eb-run|codespaces-run|cs-run|box-run|bx-run)\b"
)
EXPLICIT_SLOT_RE = re.compile(
    r"^(?P<env>(?:[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|\"[^\"]*\"|\S+)\s+)*)"
    r"(?:\S*/)?(?P<slot>browser-slot|test-slot)\s+"
    r"(?P<rest>.+)$",
    re.DOTALL,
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

NO_OFFLOAD_INLINE_RE = re.compile(r"\b(?:BOXLANE_NO_OFFLOAD|VPS_RESOURCE_GATE_NO_OFFLOAD|BOXLANE_LOCAL_ONLY)=1\b")
LEADING_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|\"[^\"]*\"|\S+)\s+")
BROWSER_OFFLOAD_VERB_RE = re.compile(r"\b(?:playwright\s+test|test:e2e|test:browser|e2e)\b", re.IGNORECASE)
LOCAL_REDIRECT_RE = re.compile(r"(?:^|[^0-9])>>?\s*(?!/dev/null\b)(?!&\d)")


def boxlane_bin() -> str:
    return shutil.which("boxlane") or "boxlane"


def boxlane_gate_bin() -> str:
    return shutil.which("boxlane-gate") or f"{boxlane_bin()} gate"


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
    if os.environ.get("BOXLANE_NO_OFFLOAD") == "1" or NO_OFFLOAD_INLINE_RE.search(raw_cmd):
        return False
    if cd_target and cd_target.strip("'\"").startswith("/tmp"):
        return False
    if MUST_STAY_LOCAL_RE.search(body) or LOCAL_REDIRECT_RE.search(body):
        return False
    heavy = [s for s in segs if HEAVY_OFFLOAD_CMD_RE.match(s)]
    if not heavy:
        return False
    if len(segs) == 1 and TARGETED_TEST_RE.search(heavy[0]):
        return False
    return True


def _can_offload_browser(body: str, cd_target: str | None, segs: list[str], raw_cmd: str) -> bool:
    if os.environ.get("BOXLANE_NO_OFFLOAD") == "1" or NO_OFFLOAD_INLINE_RE.search(raw_cmd):
        return False
    if cd_target and cd_target.strip("'\"").startswith("/tmp"):
        return False
    if MUST_STAY_LOCAL_RE.search(body) or LOCAL_REDIRECT_RE.search(body):
        return False
    bsegs = [s for s in segs if BROWSER_CMD_RE.match(s)]
    return bool(bsegs) and all(BROWSER_OFFLOAD_VERB_RE.search(s) for s in bsegs)


def _format_wrapped(prefix: str, runner_cmd: str, body: str, sink: str) -> str:
    if not SHELL_META_RE.search(body) and not LEADING_ENV_ASSIGN_RE.match(body):
        return f"{prefix}{runner_cmd} -- {body}{sink}"
    return f"{prefix}{runner_cmd} -- bash -c {shlex.quote(body)}{sink}"


def rewrite_command(cmd: str) -> tuple[str, str] | None:
    """Return (mode, rewritten_cmd) where mode is 'offload', 'browser-slot', or 'test-slot'."""
    if ALREADY_ROUTED_RE.search(cmd) or SKIP_SAFETY_RE.search(cmd) or HEREDOC_RE.search(cmd):
        return None
    stripped = cmd.strip()
    prefix = ""
    cd_target = None
    body = stripped
    m = LEADING_CD_RE.match(stripped)
    if m:
        prefix = m.group(1)
        cd_target = m.group(2)
        body = m.group(3).strip()

    core, sink = _split_trailing_sink(body)
    bl = boxlane_bin()

    segs, matched_browser, matched_test = _analyze_segments(core)
    if matched_browser:
        if _can_offload_browser(core, cd_target, segs, cmd):
            return "offload", _format_wrapped(prefix, f"{bl} run --browser", core, sink)
        return "browser-slot", _format_wrapped(prefix, f"{bl} slot browser", core, sink)

    if matched_test:
        if _can_offload_test(core, cd_target, segs, cmd):
            return "offload", _format_wrapped(prefix, f"{bl} run", core, sink)
        return "test-slot", _format_wrapped(prefix, f"{bl} slot test", core, sink)

    return None


def _reason_for(mode: str) -> str:
    if mode == "offload":
        return "Auto-offloaded heavy build/test/Playwright suite via Boxlane (override with BOXLANE_NO_OFFLOAD=1)."
    return f"Auto-gated locally with Boxlane `{mode}` to protect host CPU/RAM."


def handle_payload(data: dict[str, Any], harness: str = "auto") -> dict[str, Any] | None:
    if harness == "auto":
        harness = "antigravity" if "toolCall" in data else "claude"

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


def install_hook(harness_id: str, base_home: pathlib.Path | None = None) -> tuple[bool, str]:
    target = next((t for t in _harness_targets(base_home) if t["id"] == harness_id), None)
    if target is None:
        return False, f"Unknown harness `{harness_id}`"
    cfg_path: pathlib.Path = target["config_path"]
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = f"{boxlane_gate_bin()} --harness {target['schema']}"

    data: dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            return False, f"Existing config at {cfg_path} is not valid JSON"

    if target["schema"] == "antigravity":
        hooks = data.setdefault("hooks", {})
        pre = hooks.setdefault("preToolUse", [])
        if not any("boxlane" in json.dumps(e) for e in pre):
            pre.append({"matcher": "run_command", "command": cmd})
    else:
        hooks = data.setdefault("hooks", {})
        pre = hooks.setdefault("PreToolUse", [])
        if not any("boxlane" in json.dumps(e) for e in pre):
            pre.append({"matcher": "Bash", "hooks": [{"type": "command", "command": cmd}]})

    tmp = cfg_path.with_name(f".{cfg_path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, cfg_path)
    return True, f"Installed Boxlane PreToolUse hook for {target['name']} at {cfg_path}"


def uninstall_hook(harness_id: str, base_home: pathlib.Path | None = None) -> tuple[bool, str]:
    target = next((t for t in _harness_targets(base_home) if t["id"] == harness_id), None)
    if target is None:
        return False, f"Unknown harness `{harness_id}`"
    cfg_path: pathlib.Path = target["config_path"]
    if not cfg_path.is_file():
        return True, f"No hook file found for {target['name']}"
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return False, f"Cannot parse {cfg_path}"
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for key in ("PreToolUse", "preToolUse"):
            if isinstance(hooks.get(key), list):
                hooks[key] = [e for e in hooks[key] if "boxlane" not in json.dumps(e)]
    tmp = cfg_path.with_name(f".{cfg_path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, cfg_path)
    return True, f"Removed Boxlane hook from {target['name']}"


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
