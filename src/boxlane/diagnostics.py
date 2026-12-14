"""Shared system diagnostics engine powering both `boxlane doctor` and Control Plane `/api/doctor`."""
from __future__ import annotations

import importlib.util
import json
import pathlib
import shlex
import stat
import sys
from typing import Any

from boxlane import __version__, gate, health, paths, platform as bl_platform, router


def _parse_breaker_key(key: str) -> tuple[str, str, str]:
    """Split a circuit-breaker key (`provider:lane_id[:instance]`) into structured components."""
    parts = str(key or "").split(":", 2)
    if len(parts) == 1:
        return "", parts[0], ""
    if len(parts) == 2:
        return parts[0], parts[1], ""
    return parts[0], parts[1], parts[2]


def collect_diagnostics(*, snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
    """Collect structured host, tool, SDK, credential, breaker, lane, and hook diagnostics.

    Pure data collection with zero stdout side effects.
    """
    snap = snapshot if snapshot is not None else router.fleet_snapshot()
    cfg_path = paths.routing_config_path()
    creds_dir = paths.credentials_dir()
    warnings: list[str] = []

    path_info = {
        "config_file": str(cfg_path),
        "config_exists": cfg_path.is_file(),
        "credentials_dir": str(creds_dir),
        "credentials_dir_exists": creds_dir.is_dir(),
        "events_log": str(paths.events_log_path()),
        "lock_dir": str(paths.lock_dir()),
        "health_file": str(paths.health_file_path()),
    }

    cli_tools: dict[str, dict[str, Any]] = {}
    for tool in ("ssh", "rsync", "git", "gh", "freestyle", "instabox", "modal"):
        found = bl_platform.find_executable(tool)
        cli_tools[tool] = {"available": bool(found), "path": found}

    python_sdks: dict[str, dict[str, Any]] = {}
    for sdk in ("modal", "e2b", "daytona"):
        spec = importlib.util.find_spec(sdk)
        python_sdks[sdk] = {"installed": spec is not None, "origin": spec.origin if spec else None}

    cred_files: list[dict[str, Any]] = []
    cred_warnings: list[str] = []
    dir_mode: int | None = None
    dir_ok = True
    if creds_dir.is_dir():
        try:
            dir_mode = stat.S_IMODE(creds_dir.stat().st_mode)
            if dir_mode & 0o077 != 0:
                dir_ok = False
                msg = (
                    f"Credentials directory {creds_dir} has permissive mode 0o{dir_mode:03o} "
                    f"(expected 0o700; fix: chmod 700 {shlex.quote(str(creds_dir))})"
                )
                cred_warnings.append(msg)
                warnings.append(msg)
        except OSError:
            pass
        try:
            entries = sorted(creds_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            entries = []
        for entry in entries:
            if not entry.is_file() or entry.name.endswith((".lock", ".tmp")):
                continue
            try:
                fmode = stat.S_IMODE(entry.stat().st_mode)
            except OSError:
                continue
            file_ok = (fmode & 0o077) == 0
            cred_files.append({
                "name": entry.name,
                "path": str(entry),
                "mode": f"0o{fmode:03o}",
                "ok": file_ok,
            })
            if not file_ok:
                msg = (
                    f"Credential file {entry} has permissive mode 0o{fmode:03o} "
                    f"(expected 0o600; fix: chmod 600 {shlex.quote(str(entry))})"
                )
                cred_warnings.append(msg)
                warnings.append(msg)

    credentials_audit = {
        "dir": str(creds_dir),
        "exists": creds_dir.is_dir(),
        "dir_mode": f"0o{dir_mode:03o}" if dir_mode is not None else None,
        "dir_ok": dir_ok,
        "files": cred_files,
        "warnings": cred_warnings,
        "ok": len(cred_warnings) == 0,
    }

    tripped_breakers: list[dict[str, Any]] = []
    for bkey, bval in sorted(health.read_all().items()):
        if bval.get("tripped"):
            rem = bval.get("remaining_sec", 0.0)
            reason = bval.get("reason", "")
            fails = int(bval.get("fails", 0))
            provider, lane_id, instance = _parse_breaker_key(bkey)
            cli_hint = (
                f"boxlane lanes reset-health {shlex.quote(lane_id)}"
                if lane_id
                else "boxlane lanes reset-health"
            )
            py_hint = f"python3 -c \"from boxlane import health; health.reset({bkey!r})\""
            reset_hint = f"{cli_hint}  (or: {py_hint})"
            tripped_breakers.append({
                "key": bkey,
                "provider": provider,
                "lane_id": lane_id,
                "instance": instance,
                "remaining_sec": rem,
                "fails": fails,
                "failures": fails,
                "reason": reason,
                "reset_hint": reset_hint,
            })
            warnings.append(f"Circuit breaker tripped for {bkey}: {reason} (cooldown {rem}s)")

    lanes_summary = [
        {
            "stage": l["stage"],
            "id": l["id"],
            "provider": l["provider"],
            "enabled": l["enabled"],
            "state": l["state"],
            "ready_reason": l.get("ready_reason", ""),
            "config_reason": l.get("config_reason", ""),
        }
        for l in snap["lanes"]
    ]

    hooks_info: list[dict[str, Any]] = []
    for h in gate.detect_harnesses():
        cfg_p = pathlib.Path(h["config_path"])
        exists = cfg_p.is_file()
        json_valid = True
        json_error = ""
        if exists:
            try:
                loaded = json.loads(cfg_p.read_text(encoding="utf-8"))
                if not isinstance(loaded, dict):
                    json_valid = False
                    json_error = "root JSON value must be an object"
            except Exception as exc:
                json_valid = False
                json_error = str(exc)
        if not json_valid:
            warnings.append(f"Harness `{h['id']}` config at {cfg_p} has invalid JSON: {json_error}")
        hooks_info.append({
            **h,
            "config_exists": exists,
            "json_valid": json_valid,
            "json_error": json_error,
        })

    return {
        "version": __version__,
        "python": sys.version.split()[0],
        "ok": len(warnings) == 0,
        "paths": path_info,
        "host": snap["host"],
        "cli_tools": cli_tools,
        "python_sdks": python_sdks,
        "credentials": credentials_audit,
        "tripped_breakers": tripped_breakers,
        "lanes": lanes_summary,
        "hooks": hooks_info,
        "warnings": warnings,
    }
