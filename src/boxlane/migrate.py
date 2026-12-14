"""Migrate legacy `vps-offload` routing, credentials, and usage/event ledgers into Boxlane."""
from __future__ import annotations

import copy
import json
import os
import pathlib
import threading
from typing import Any

from boxlane import config, paths
from boxlane.security import save_credentials


def _merge_jsonl_lines(src: pathlib.Path, dst: pathlib.Path) -> tuple[int, int]:
    """Merge non-empty JSONL lines from `src` into `dst` without overwriting existing rows.

    Preserves order and deduplicates exact lines. Writes atomically via a temp file when new
    lines are added. Returns `(incoming_count, added_count)`.
    """
    incoming = [
        ln.strip()
        for ln in src.read_text(encoding="utf-8", errors="replace").splitlines()
        if ln.strip()
    ]
    if not incoming:
        return 0, 0
    existing: list[str] = []
    if dst.is_file():
        existing = [
            ln.strip()
            for ln in dst.read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.strip()
        ]
    seen = set(existing)
    merged = list(existing)
    added = 0
    for ln in incoming:
        if ln not in seen:
            seen.add(ln)
            merged.append(ln)
            added += 1
    if added > 0:
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text("\n".join(merged) + "\n", encoding="utf-8")
            os.replace(tmp, dst)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    return len(incoming), added


def _ensure_chmod_600(path: pathlib.Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def migrate_legacy_vps(base_home: pathlib.Path | None = None) -> dict[str, Any]:
    """Import legacy ~/.config/vps-offload/routing.json, provider keys, and usage ledgers safely.

    Never logs or returns secret values. Preserves existing remote templates (`vps-offload-base`),
    sandbox/VM names, and monthly/lifetime spend totals so budget caps remain continuous.
    """
    h = base_home or paths.home_dir()
    paths.ensure_dirs()
    report: dict[str, Any] = {
        "ok": True,
        "lanes_imported": 0,
        "credentials_imported": [],
        "ledgers_imported": [],
        "events_imported": 0,
    }

    legacy_routing = h / ".config" / "vps-offload" / "routing.json"
    if not legacy_routing.is_file():
        raise FileNotFoundError(f"Legacy routing config not found at {legacy_routing}")

    raw = json.loads(legacy_routing.read_text(encoding="utf-8"))
    raw_stages = (raw.get("stages") or raw.get("lanes") or []) if isinstance(raw, dict) else []
    if not isinstance(raw_stages, list):
        raw_stages = []
    lanes: list[dict[str, Any]] = []

    # Load legacy Altare config if present (host/user/port/identity_file)
    altare_cfg: dict[str, Any] = {}
    altare_cfg_path = h / ".config" / "altare-offload" / "config.json"
    if altare_cfg_path.is_file():
        try:
            loaded = json.loads(altare_cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                altare_cfg = loaded
        except Exception:
            pass

    for st in raw_stages:
        if not isinstance(st, dict) or not st:
            continue
        lane = dict(st)
        prov = str(lane.pop("kind", None) or lane.get("provider") or "local").strip().lower()
        lane["provider"] = prov
        if prov == "e2b":
            lane.setdefault("template", "vps-offload-base")
        elif prov == "daytona":
            lane.setdefault("snapshot", "vps-offload-base")
        elif prov == "modal":
            lane.setdefault("app_name", "boxlane-offload")
        elif prov == "altare" and altare_cfg:
            for k in ("host", "user", "port", "identity_file", "remote_root"):
                if altare_cfg.get(k) is not None:
                    lane[k] = altare_cfg[k]
            if altare_cfg.get("ssh_key") and not lane.get("identity_file"):
                lane["identity_file"] = altare_cfg["ssh_key"]
        lanes.append(lane)

    if not lanes:
        return {
            "ok": False,
            "reason": "no valid lanes found in legacy routing.json",
            "lanes_imported": 0,
            "credentials_imported": [],
            "ledgers_imported": [],
            "events_imported": 0,
        }

    if not any(l.get("provider") == "local" for l in lanes):
        lanes.append(copy.deepcopy(config.DEFAULT_CONFIG["lanes"][0]))

    cfg = config.load_config()
    cfg["lanes"] = lanes
    config.save_config(cfg)
    report["lanes_imported"] = len(lanes)

    # Import chmod 600 API keys (never printed or echoed)
    key_sources = [
        ("freestyle", h / ".config" / "freestyle" / "api_key"),
        ("daytona", h / ".config" / "daytona-offload" / "api_key"),
        ("e2b", h / ".config" / "e2b-offload" / "api_key"),
        ("simular", h / ".config" / "simular-box-offload" / "api_key"),
    ]
    for prov, key_file in key_sources:
        if key_file.is_file():
            val = key_file.read_text(encoding="utf-8").strip()
            if val:
                cred_path = save_credentials(prov, {"api_key": val})
                _ensure_chmod_600(cred_path)
                report["credentials_imported"].append(prov)

    if altare_cfg:
        clean_alt = {
            k: altare_cfg[k]
            for k in ("host", "user", "port", "identity_file")
            if altare_cfg.get(k) not in (None, "")
        }
        if altare_cfg.get("ssh_key") and "identity_file" not in clean_alt:
            clean_alt["identity_file"] = altare_cfg["ssh_key"]
        if clean_alt:
            cred_path = save_credentials("altare", clean_alt)
            _ensure_chmod_600(cred_path)
            report["credentials_imported"].append("altare")

    # Non-destructively merge existing usage ledgers so monthly/lifetime caps stay continuous
    ledger_sources = [
        ("modal", h / ".local" / "state" / "modal-offload" / "usage.jsonl"),
        ("freestyle", h / ".local" / "state" / "freestyle-offload" / "usage.jsonl"),
        ("daytona", h / ".local" / "state" / "daytona-offload" / "usage.jsonl"),
        ("e2b", h / ".local" / "state" / "e2b-offload" / "usage.jsonl"),
        ("codespaces", h / ".local" / "state" / "codespaces-offload" / "usage.jsonl"),
        ("simular", h / ".local" / "state" / "simular-box-offload" / "usage.jsonl"),
    ]
    for prov, src in ledger_sources:
        if src.is_file():
            dst = paths.usage_log_path(prov)
            incoming_count, _added_count = _merge_jsonl_lines(src, dst)
            if incoming_count > 0:
                report["ledgers_imported"].append(prov)

    # Migrate recent dispatch history into Boxlane's events.jsonl if empty
    legacy_events = h / ".local" / "state" / "vps-offload" / "events.jsonl"
    dst_events = paths.events_log_path()
    if legacy_events.is_file() and (not dst_events.is_file() or dst_events.stat().st_size == 0):
        migrated_lines: list[str] = []
        for line in legacy_events.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            ts = float(rec.get("ended") or rec.get("ts") or rec.get("started") or 0.0)
            entry = {
                "v": 1,
                "ts": ts,
                "started": float(rec.get("started") or ts),
                "ended": ts,
                "duration_sec": float(rec.get("duration_sec") or 0.0),
                "wait_sec": float(rec.get("wait_sec") or 0.0),
                "lane_id": str(rec.get("stage_id") or rec.get("lane_id") or rec.get("tier") or "unknown"),
                "provider": str(rec.get("tier") or rec.get("provider") or "unknown"),
                "instance": str(rec.get("instance") or ""),
                "slot": rec.get("slot", 1),
                "stage_idx": rec.get("stage"),
                "workload": str(rec.get("workload") or "job"),
                "rc": int(rec.get("rc") or 0),
                "ok": int(rec.get("rc") or 0) == 0,
                "cwd": str(rec.get("cwd") or ""),
                "project": str(rec.get("project") or ""),
                "cmd": str(rec.get("cmd") or ""),
                "skipped": [
                    {
                        "lane_id": str(s.get("lane_id") or s.get("tier") or f"stage-{s.get('stage', '?')}"),
                        "reason": str(s.get("reason") or ""),
                    }
                    for s in (rec.get("skipped") or [])
                    if isinstance(s, dict)
                ],
                "source": "legacy-import",
            }
            migrated_lines.append(json.dumps(entry, separators=(",", ":")))
        if migrated_lines:
            dst_events.write_text("\n".join(migrated_lines) + "\n", encoding="utf-8")
            report["events_imported"] = len(migrated_lines)

    return report
