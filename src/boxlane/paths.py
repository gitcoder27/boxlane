"""XDG-compliant path resolution for Boxlane configuration, state, credentials, and locks.

Zero hardcoded usernames or OS-specific directories. Every location can be overridden via
`BOXLANE_*` environment variables (making isolated tests and multi-tenant profiles trivial).
"""
from __future__ import annotations

import os
import pathlib
import tempfile


def home_dir() -> pathlib.Path:
    return pathlib.Path(os.path.expanduser("~"))


def config_dir() -> pathlib.Path:
    override = os.environ.get("BOXLANE_CONFIG_DIR")
    if override:
        return pathlib.Path(os.path.expanduser(override))
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = pathlib.Path(os.path.expanduser(xdg)) if xdg else home_dir() / ".config"
    return base / "boxlane"


def state_dir() -> pathlib.Path:
    override = os.environ.get("BOXLANE_STATE_DIR")
    if override:
        return pathlib.Path(os.path.expanduser(override))
    xdg = os.environ.get("XDG_STATE_HOME")
    base = pathlib.Path(os.path.expanduser(xdg)) if xdg else home_dir() / ".local" / "state"
    return base / "boxlane"


def lock_dir() -> pathlib.Path:
    override = os.environ.get("BOXLANE_LOCK_DIR")
    if override:
        return pathlib.Path(os.path.expanduser(override))
    return pathlib.Path(tempfile.gettempdir()) / f"boxlane-locks-{os.getuid()}"


def routing_config_path() -> pathlib.Path:
    override = os.environ.get("BOXLANE_ROUTING_CONFIG")
    if override:
        return pathlib.Path(os.path.expanduser(override))
    return config_dir() / "routing.json"


def credentials_dir() -> pathlib.Path:
    return config_dir() / "credentials"


def events_log_path() -> pathlib.Path:
    override = os.environ.get("BOXLANE_EVENTS_LOG")
    if override:
        return pathlib.Path(os.path.expanduser(override))
    return state_dir() / "events.jsonl"


def health_file_path() -> pathlib.Path:
    override = os.environ.get("BOXLANE_HEALTH_FILE")
    if override:
        return pathlib.Path(os.path.expanduser(override))
    return lock_dir() / "health.json"


def health_lock_path() -> pathlib.Path:
    override = os.environ.get("BOXLANE_HEALTH_LOCK")
    if override:
        return pathlib.Path(os.path.expanduser(override))
    return lock_dir() / "health.lock"


def usage_log_path(provider: str) -> pathlib.Path:
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in provider)
    return state_dir() / "usage" / f"{safe}.jsonl"


def provider_state_file(provider: str, filename: str) -> pathlib.Path:
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in provider)
    return state_dir() / "providers" / safe / filename


def ensure_dirs() -> None:
    """Create standard Boxlane directories with restrictive permissions where appropriate."""
    config_dir().mkdir(parents=True, exist_ok=True)
    creds = credentials_dir()
    creds.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(creds, 0o700)
    except OSError:
        pass
    state_dir().mkdir(parents=True, exist_ok=True)
    (state_dir() / "usage").mkdir(parents=True, exist_ok=True)
    ld = lock_dir()
    ld.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(ld, 0o700)
    except OSError:
        pass


def tilde(path: str | pathlib.Path | None) -> str:
    if not path:
        return ""
    s = str(path)
    h = str(home_dir())
    if s == h:
        return "~"
    if s.startswith(h + os.sep):
        return "~" + s[len(h) :]
    return s
