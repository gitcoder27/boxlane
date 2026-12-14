"""Declarative `routing.json` lane configuration manager with atomic updates & legacy import."""
from __future__ import annotations

import contextlib
import copy
import fcntl
import json
import os
import pathlib
import threading
from typing import Any, Iterator

from boxlane.paths import ensure_dirs, routing_config_path
from boxlane.security import safe_key

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "settings": {
        "auto_offload_hooks": True,
        "default_timeout_sec": 600,
        "custom_offload_patterns": [],
        "custom_local_patterns": [],
    },
    "lanes": [
        {
            "id": "local",
            "provider": "local",
            "label": "Local Host",
            "enabled": True,
            "max_timeout_sec": 900,
            "supports_docker": True,
            "supports_browser": True,
            "browser_slots": 1,
            "job_slots": 2,
            "spillover_max_load": 3.0,
            "min_free_ram_gib": 1.5,
        }
    ],
}


def _normalize_lane(raw: dict[str, Any], index: int) -> dict[str, Any]:
    lane = dict(raw)
    provider = str(lane.get("provider") or lane.get("kind") or "local").strip().lower()
    lane["provider"] = provider
    lane.pop("kind", None)
    lid = str(lane.get("id") or f"{provider}-{index + 1}").strip()
    lane["id"] = safe_key(lid)
    lane.setdefault("label", provider.replace("-", " ").title())
    lane["enabled"] = bool(lane.get("enabled", True))
    raw_max_t = lane.get("max_timeout_sec")
    lane["max_timeout_sec"] = max(5, min(86400, int(600 if raw_max_t is None else raw_max_t)))
    lane["supports_docker"] = bool(lane.get("supports_docker", False))
    lane["supports_browser"] = bool(lane.get("supports_browser", True))
    default_browser_slots = 1 if lane["supports_browser"] else 0
    raw_browser_slots = lane.get("browser_slots")
    lane["browser_slots"] = max(0, min(64, int(default_browser_slots if raw_browser_slots is None else raw_browser_slots)))
    raw_job_slots = lane.get("job_slots")
    lane["job_slots"] = max(1, min(64, int(2 if raw_job_slots is None else raw_job_slots)))
    return lane


@contextlib.contextmanager
def _config_lock(cfg_path: pathlib.Path | None = None) -> Iterator[None]:
    """Exclusive flock serializing config read-modify-write and atomic writes."""
    ensure_dirs()
    target = cfg_path or routing_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    lpath = target.parent / "config.lock"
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


def _load_config_unlocked(cfg_path: pathlib.Path) -> dict[str, Any]:
    if not cfg_path.is_file():
        return copy.deepcopy(DEFAULT_CONFIG)
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return copy.deepcopy(DEFAULT_CONFIG)
    except Exception:
        return copy.deepcopy(DEFAULT_CONFIG)

    raw_lanes = data.get("lanes")
    if raw_lanes is None:
        raw_lanes = data.get("stages")
    if not isinstance(raw_lanes, list) or not raw_lanes:
        lanes = copy.deepcopy(DEFAULT_CONFIG["lanes"])
    else:
        lanes = [_normalize_lane(item, idx) for idx, item in enumerate(raw_lanes) if isinstance(item, dict)]

    settings = copy.deepcopy(DEFAULT_CONFIG["settings"])
    if isinstance(data.get("settings"), dict):
        settings.update(copy.deepcopy(data["settings"]))

    return {
        "version": int(data.get("version", 1)),
        "settings": settings,
        "lanes": lanes,
    }


def _save_config_unlocked(cfg: dict[str, Any], cfg_path: pathlib.Path) -> pathlib.Path:
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    normalized = {
        "version": int(cfg.get("version", 1)),
        "settings": copy.deepcopy(cfg.get("settings") or DEFAULT_CONFIG["settings"]),
        "lanes": [_normalize_lane(l, i) for i, l in enumerate(cfg.get("lanes") or []) if isinstance(l, dict)],
    }
    tmp = cfg_path.with_name(f".{cfg_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(normalized, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, cfg_path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return cfg_path


def load_config(path: pathlib.Path | None = None) -> dict[str, Any]:
    cfg_path = path or routing_config_path()
    return _load_config_unlocked(cfg_path)


def save_config(cfg: dict[str, Any], path: pathlib.Path | None = None) -> pathlib.Path:
    cfg_path = path or routing_config_path()
    with _config_lock(cfg_path):
        return _save_config_unlocked(cfg, cfg_path)


def upsert_lane(lane: dict[str, Any], *, position: int | None = None) -> dict[str, Any]:
    """Insert or update a lane by id. New remote lanes are placed before `local` by default."""
    cfg_path = routing_config_path()
    with _config_lock(cfg_path):
        cfg = _load_config_unlocked(cfg_path)
        lanes = cfg["lanes"]
        norm = _normalize_lane(lane, len(lanes))

        for idx, existing in enumerate(lanes):
            if existing["id"] == norm["id"]:
                lanes[idx] = norm
                _save_config_unlocked(cfg, cfg_path)
                return norm

        if position is not None:
            pos = max(0, min(len(lanes), int(position)))
            lanes.insert(pos, norm)
        elif norm["provider"] != "local":
            local_idx = next((i for i, l in enumerate(lanes) if l["provider"] == "local"), len(lanes))
            lanes.insert(local_idx, norm)
        else:
            lanes.append(norm)

        _save_config_unlocked(cfg, cfg_path)
        return norm


def update_lane(lane_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
    cfg_path = routing_config_path()
    with _config_lock(cfg_path):
        cfg = _load_config_unlocked(cfg_path)
        for idx, existing in enumerate(cfg["lanes"]):
            if existing["id"] == lane_id:
                merged = dict(existing)
                for k, v in patch.items():
                    if k == "id":
                        continue
                    merged[k] = v
                cfg["lanes"][idx] = _normalize_lane(merged, idx)
                _save_config_unlocked(cfg, cfg_path)
                return cfg["lanes"][idx]
        return None


def delete_lane(lane_id: str) -> bool:
    cfg_path = routing_config_path()
    with _config_lock(cfg_path):
        cfg = _load_config_unlocked(cfg_path)
        before = len(cfg["lanes"])
        cfg["lanes"] = [l for l in cfg["lanes"] if l["id"] != lane_id]
        if len(cfg["lanes"]) == before:
            return False
        _save_config_unlocked(cfg, cfg_path)
        return True


def reorder_lanes(ordered_ids: list[str]) -> list[dict[str, Any]]:
    cfg_path = routing_config_path()
    with _config_lock(cfg_path):
        cfg = _load_config_unlocked(cfg_path)
        by_id = {l["id"]: l for l in cfg["lanes"]}
        new_order: list[dict[str, Any]] = []
        seen: set[str] = set()
        for lid in ordered_ids:
            if lid in by_id and lid not in seen:
                new_order.append(by_id[lid])
                seen.add(lid)
        for l in cfg["lanes"]:
            if l["id"] not in seen:
                new_order.append(l)
        cfg["lanes"] = new_order
        _save_config_unlocked(cfg, cfg_path)
        return cfg["lanes"]


def get_lane(lane_id: str) -> dict[str, Any] | None:
    for lane in load_config()["lanes"]:
        if lane["id"] == lane_id:
            return lane
    return None


def update_settings(patch: dict[str, Any]) -> dict[str, Any]:
    cfg_path = routing_config_path()
    with _config_lock(cfg_path):
        cfg = _load_config_unlocked(cfg_path)
        settings = copy.deepcopy(cfg.get("settings") or DEFAULT_CONFIG["settings"])
        for k, v in patch.items():
            if k == "auto_offload_hooks":
                settings[k] = bool(v)
            elif k == "default_timeout_sec":
                settings[k] = max(30, min(7200, int(v)))
            elif k in ("custom_offload_patterns", "custom_local_patterns"):
                if isinstance(v, list):
                    settings[k] = [str(x).strip() for x in v if str(x).strip()]
                elif isinstance(v, str):
                    settings[k] = [x.strip() for x in v.splitlines() if x.strip()]
            else:
                settings[k] = v
        cfg["settings"] = settings
        _save_config_unlocked(cfg, cfg_path)
        return settings


def next_lane_id(base: str) -> str:
    existing = {l["id"] for l in load_config()["lanes"]}
    clean = safe_key(base or "lane")
    if clean not in existing:
        return clean
    idx = 2
    while f"{clean}-{idx}" in existing:
        idx += 1
    return f"{clean}-{idx}"


_SENSITIVE_KEY_SUBSTRINGS = ("key", "token", "secret", "pass", "credential")
_BENIGN_EXPORT_KEYS = frozenset({
    "auth_fields",
    "has_credentials",
    "credential_fields",
    "credentials_dir",
    "credentials_dir_exists",
})


def _is_sensitive_export_key(key: str) -> bool:
    low = str(key).lower()
    if low in _BENIGN_EXPORT_KEYS:
        return False
    return any(tok in low for tok in _SENSITIVE_KEY_SUBSTRINGS)


def _scrub_export_value(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: _scrub_export_value(v)
            for k, v in obj.items()
            if not _is_sensitive_export_key(str(k))
        }
    if isinstance(obj, list):
        return [_scrub_export_value(item) for item in obj]
    return obj


def sanitized_export() -> dict[str, Any]:
    """Return a shareable copy of routing.json with any host/credential secrets recursively stripped."""
    cfg = load_config()
    clean_lanes = [_scrub_export_value(lane) for lane in cfg["lanes"]]
    clean_settings = _scrub_export_value(dict(cfg.get("settings") or {}))
    return {
        "version": cfg.get("version", 1),
        "settings": clean_settings,
        "lanes": clean_lanes,
    }
