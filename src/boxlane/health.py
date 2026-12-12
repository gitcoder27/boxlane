"""Unified exponential-backoff circuit breaker for provider lanes and instances."""
from __future__ import annotations

import fcntl
import json
import os
import pathlib
import threading
import time
from typing import Any

from boxlane.paths import ensure_dirs, health_file_path, health_lock_path

# Standardized runner exit codes used by the router for failover decisions:
EXIT_INFRA_UNAVAILABLE = 75  # Infra/wake/sync/cap error -> trip circuit breaker & cascade
EXIT_SLOT_BUSY = 76          # Lost slot race -> cascade without tripping breaker


def _load_unlocked() -> dict[str, Any]:
    path = health_file_path()
    try:
        raw = path.read_text(encoding="utf-8").strip()
        data = json.loads(raw) if raw else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def read_all(now: float | None = None) -> dict[str, dict[str, Any]]:
    now_t = time.time() if now is None else now
    data = _load_unlocked()
    out: dict[str, dict[str, Any]] = {}
    for k, v in data.items():
        if not isinstance(v, dict):
            continue
        ok = bool(v.get("ok", True))
        until = float(v.get("until") or 0.0)
        tripped = (not ok) and until > now_t
        out[k] = {
            "ok": not tripped,
            "tripped": tripped,
            "ts": float(v.get("ts") or 0.0),
            "until": until if tripped else 0.0,
            "remaining_sec": round(max(0.0, until - now_t), 1) if tripped else 0.0,
            "fails": int(v.get("fails") or 0),
            "reason": str(v.get("reason") or "")[:140] if tripped else "",
        }
    return out


def check(key: str, now: float | None = None) -> tuple[bool, str]:
    now_t = time.time() if now is None else now
    entry = _load_unlocked().get(key)
    if not isinstance(entry, dict) or bool(entry.get("ok", True)):
        return True, ""
    until = float(entry.get("until") or 0.0)
    if until > now_t:
        rem = max(1, int(until - now_t))
        reason = str(entry.get("reason") or "unhealthy").strip()
        return False, f"{reason} (cooldown {rem}s)"
    return True, ""


def _atomic_write_unlocked(hpath: pathlib.Path, data: dict[str, Any]) -> None:
    tmp = hpath.with_name(f".{hpath.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")
        os.replace(tmp, hpath)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def record(
    key: str,
    ok: bool,
    reason: str = "",
    fail_ttl: float = 180.0,
    max_fail_ttl: float = 600.0,
) -> None:
    """Atomically record healthy or tripped status with exponential backoff on repeated failures."""
    ensure_dirs()
    hpath = health_file_path()
    lpath = health_lock_path()
    try:
        lfd = os.open(str(lpath), os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(lfd, fcntl.LOCK_EX)
            data = _load_unlocked()
            now = time.time()
            prev = data.get(key) if isinstance(data.get(key), dict) else {}
            if ok:
                data[key] = {"ok": True, "ts": round(now, 1), "until": 0.0, "fails": 0, "reason": ""}
            else:
                prev_fails = int(prev.get("fails") or 0) if (not prev.get("ok", True)) else 0
                fails = min(10, prev_fails + 1)
                backoff = min(max_fail_ttl, fail_ttl * (2 ** min(fails - 1, 2)))
                data[key] = {
                    "ok": False,
                    "ts": round(now, 1),
                    "until": round(now + backoff, 1),
                    "fails": fails,
                    "reason": str(reason or "infra error")[:140],
                }
            _atomic_write_unlocked(hpath, data)
        finally:
            try:
                fcntl.flock(lfd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lfd)
    except Exception:
        pass


def reset(key: str | None = None) -> None:
    """Clear circuit-breaker state for one key or all keys."""
    ensure_dirs()
    hpath = health_file_path()
    lpath = health_lock_path()
    try:
        lfd = os.open(str(lpath), os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(lfd, fcntl.LOCK_EX)
            data = _load_unlocked()
            if key is None:
                data = {}
            else:
                data.pop(key, None)
            _atomic_write_unlocked(hpath, data)
        finally:
            try:
                fcntl.flock(lfd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lfd)
    except Exception:
        pass


def reset_prefix(prefix: str) -> int:
    """Atomically remove all circuit-breaker keys equal to `prefix.rstrip(':')` or starting with `prefix`."""
    exact = (prefix or "").rstrip(":")
    if not exact:
        return 0
    ensure_dirs()
    hpath = health_file_path()
    lpath = health_lock_path()
    try:
        lfd = os.open(str(lpath), os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(lfd, fcntl.LOCK_EX)
            data = _load_unlocked()
            to_remove = [k for k in data if k == exact or k.startswith(prefix)]
            if not to_remove:
                return 0
            for k in to_remove:
                del data[k]
            _atomic_write_unlocked(hpath, data)
            return len(to_remove)
        finally:
            try:
                fcntl.flock(lfd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lfd)
    except Exception:
        return 0
