"""Migrate legacy `vps-offload` routing, credentials, and usage/event ledgers into Boxlane."""
from __future__ import annotations

import json
import pathlib
import shutil
from typing import Any

from boxlane import config, paths
from boxlane.security import save_credentials


def migrate_legacy_vps(base_home: pathlib.Path | None = None) -> dict[str, Any]:
    """Import legacy ~/.config/vps-offload/routing.json, provider keys, and usage ledgers safely.

    Never logs or returns secret values. Preserves existing remote templates (`vps-offload-base`),
    sandbox/VM names, and monthly/lifetime spend totals so budget caps remain continuous.
    """
    h = base_home or paths.home_dir()
    paths.ensure_dirs()
    report: dict[str, Any] = {
        "lanes_imported": 0,
        "credentials_imported": [],
        "ledgers_imported": [],
        "events_imported": 0,
    }

    legacy_routing = h / ".config" / "vps-offload" / "routing.json"
    if not legacy_routing.is_file():
        raise FileNotFoundError(f"Legacy routing config not found at {legacy_routing}")

    raw = json.loads(legacy_routing.read_text(encoding="utf-8"))
    raw_stages = raw.get("stages") or raw.get("lanes") or []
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
        if not isinstance(st, dict):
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
                save_credentials(prov, {"api_key": val})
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
            save_credentials("altare", clean_alt)
            report["credentials_imported"].append("altare")

    # Copy existing usage ledgers so monthly/lifetime caps do not reset to 0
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
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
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
