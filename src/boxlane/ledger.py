"""Append-only dispatch ledger (`events.jsonl`), provider spend tracking, and fleet analytics."""
from __future__ import annotations

import datetime
import json
import os
import re
import time
from collections import Counter
from typing import Any

from boxlane.paths import ensure_dirs, events_log_path, usage_log_path
from boxlane.security import redact

ROUTE_CTX_ENV = "BOXLANE_ROUTE_CTX"

BROWSER_RE = re.compile(
    r"\b(playwright|puppeteer|chromium|chrome-headless|google-chrome|test:e2e|test:browser|test:visual|"
    r"verify:visual|visual:test|visual:verify|visual-verify|visual-test|e2e|capture|screenshot|"
    r"craft-shots|ui-capture)\b",
    re.I,
)
DOCKER_RE = re.compile(r"\b(docker|docker-compose|podman)\b", re.I)
BUILD_RE = re.compile(r"\b(build|tsc|compile|cargo|webpack|esbuild|rollup|bundle|install)\b", re.I)
TEST_RE = re.compile(r"\b(tests?|vitest|jest|pytest|spec|typecheck|lint|check)\b", re.I)


def current_utc_month(ts: float | None = None) -> str:
    t = time.time() if ts is None else ts
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m")


def classify_workload(cmd: str | None, is_browser: bool = False) -> str:
    c = cmd or ""
    if is_browser or BROWSER_RE.search(c):
        return "browser"
    if DOCKER_RE.search(c):
        return "docker"
    if TEST_RE.search(c):
        return "test"
    if BUILD_RE.search(c):
        return "build"
    return "job"


def record_event(
    *,
    lane_id: str,
    provider: str,
    instance: str,
    cmd: str,
    cwd: str,
    rc: int,
    started_epoch: float,
    ended_epoch: float | None = None,
    slot: int | str = 1,
    is_browser: bool = False,
    stage_idx: int | None = None,
    wait_sec: float = 0.0,
    skipped: list[dict[str, Any]] | None = None,
    source: str = "router",
) -> dict[str, Any]:
    ensure_dirs()
    end_t = time.time() if ended_epoch is None else ended_epoch
    dur = max(0.0, round(end_t - started_epoch, 2))
    entry = {
        "v": 1,
        "ts": round(end_t, 2),
        "started": round(started_epoch, 2),
        "ended": round(end_t, 2),
        "duration_sec": dur,
        "wait_sec": round(max(0.0, wait_sec), 2),
        "lane_id": lane_id,
        "provider": provider,
        "instance": instance,
        "slot": slot,
        "stage_idx": stage_idx,
        "workload": classify_workload(cmd, is_browser=is_browser),
        "rc": int(rc),
        "ok": int(rc) == 0,
        "cwd": cwd,
        "project": os.path.basename(cwd.rstrip("/")) if cwd else "",
        "cmd": redact(cmd, max_len=280),
        "skipped": list(skipped or [])[:12],
        "source": source,
    }
    try:
        with events_log_path().open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, separators=(",", ":")) + "\n")
    except OSError:
        pass
    return entry


def read_events(
    *,
    since_sec: float | None = None,
    provider: str | None = None,
    lane_id: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    path = events_log_path()
    if not path.is_file():
        return []
    cutoff = (time.time() - since_sec) if since_sec else 0.0
    out: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if cutoff and float(rec.get("ts") or 0.0) < cutoff:
                    continue
                if provider and rec.get("provider") != provider:
                    continue
                if lane_id and rec.get("lane_id") != lane_id:
                    continue
                out.append(rec)
    except OSError:
        return []
    out.reverse()
    return out[: max(1, min(limit, 1000))]


def summarize_history(
    *,
    range_sec: float = 21600.0,
    provider: str | None = None,
    lane_id: str | None = None,
    limit: int = 120,
) -> dict[str, Any]:
    events = read_events(since_sec=range_sec, provider=provider, lane_id=lane_id, limit=1000)
    total = len(events)
    ok_count = sum(1 for e in events if e.get("ok"))
    by_provider: Counter[str] = Counter()
    by_lane: Counter[str] = Counter()
    by_workload: Counter[str] = Counter()
    spillovers = 0
    total_dur = 0.0
    for e in events:
        by_provider[str(e.get("provider") or "unknown")] += 1
        by_lane[str(e.get("lane_id") or e.get("provider") or "unknown")] += 1
        by_workload[str(e.get("workload") or "job")] += 1
        if e.get("skipped"):
            spillovers += 1
        total_dur += float(e.get("duration_sec") or 0.0)

    shares = [
        {"lane_id": lid, "count": cnt, "pct": round(100.0 * cnt / total, 1) if total else 0.0}
        for lid, cnt in by_lane.most_common()
    ]
    return {
        "range_sec": range_sec,
        "total": total,
        "ok": ok_count,
        "failed": total - ok_count,
        "success_rate": round(100.0 * ok_count / total, 1) if total else 100.0,
        "spillovers": spillovers,
        "total_duration_sec": round(total_dur, 1),
        "avg_duration_sec": round(total_dur / total, 2) if total else 0.0,
        "by_provider": dict(by_provider),
        "by_workload": dict(by_workload),
        "lane_shares": shares,
        "events": events[:limit],
    }


def record_usage(provider: str, payload: dict[str, Any]) -> None:
    """Append a provider usage/billing measurement to ~/.local/state/boxlane/usage/<provider>.jsonl."""
    ensure_dirs()
    entry = {
        "ts": round(time.time(), 2),
        "month": current_utc_month(),
        **payload,
    }
    try:
        with usage_log_path(provider).open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, separators=(",", ":")) + "\n")
    except OSError:
        pass


def sum_usage(
    provider: str,
    field: str,
    *,
    monthly: bool = True,
    filter_key: str | None = None,
    filter_val: str | None = None,
) -> tuple[float, int]:
    """Sum `field` from a provider usage ledger (either current UTC month or lifetime)."""
    path = usage_log_path(provider)
    if not path.is_file():
        return 0.0, 0
    month = current_utc_month()
    total = 0.0
    runs = 0
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if monthly and rec.get("month") != month:
                continue
            if filter_key is not None and rec.get(filter_key) != filter_val:
                continue
            total += float(rec.get(field) or 0.0)
            runs += 1
    except OSError:
        pass
    return round(total, 4), runs
