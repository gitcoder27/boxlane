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


BROWSER_EXEC_RE = re.compile(
    r"^(?:(?:\S*/)?(?:playwright|puppeteer|chromium|chrome-headless-shell|google-chrome)\b"
    r"|(?:npx|pnpm\s+exec|pnpm|yarn|bunx|bun)\s+(?:--yes\s+)?(?:playwright|puppeteer)\b"
    r"|(?:npm|pnpm|yarn|bun)\s+(?:(?:-s|--silent)\s+)?(?:run\s+)?(?:test:e2e|e2e|test:browser|test:visual|verify:visual|visual:test|visual:verify|visual-verify|visual-test|screenshot|capture|craft-shots|ui-capture)\b"
    r"|(?:\S*/)?(?:node|python3?(?:\.\d+)?)\s+\S*(?:capture|screenshot|playwright|puppeteer|e2e|visual|browser)\S*\.(?:m?js|cjs|ts|py)\b"
    r"|(?:(?:\S*/)?python3?(?:\.\d+)?\s+-m\s+|uv\s+run\s+|(?:\S*/)?)(?:pytest|py\.test)\b.*\b(?:e2e|playwright|browser)\b)",
    re.I,
)
DOCKER_EXEC_RE = re.compile(r"^(?:\S*/)?(?:docker|docker-compose|podman)\b", re.I)
TEST_EXEC_RE = re.compile(
    r"^(?:(?:(?:\S*/)?node\s+|(?:\S*/)?npx\s+|pnpm\s+exec\s+|bunx\s+|(?:\S*/)?)?(?:vitest|jest|mocha|ava)\b"
    r"|(?:(?:\S*/)?python3?(?:\.\d+)?\s+-m\s+|uv\s+run\s+|(?:\S*/)?)(?:pytest|py\.test|mypy|pyright|ruff)\b"
    r"|(?:\S*/)?bun\s+test\b"
    r"|(?:npm|pnpm|yarn|bun)\s+(?:(?:-s|--silent|--prefix\s+\S+)\s+)*(?:run\s+)?(?:test|test:unit|test:integration|typecheck|type-check|lint|check|verify)\b"
    r"|(?:\S*/)?cargo\s+(?:test|check|clippy)\b"
    r"|(?:\S*/)?go\s+test\b)",
    re.I,
)
BUILD_EXEC_RE = re.compile(
    r"^(?:(?:npm|pnpm|yarn|bun)\s+(?:(?:-s|--silent|--prefix\s+\S+)\s+)*(?:run\s+)?(?:build|compile|bundle)\b"
    r"|(?:npx|pnpm\s+exec|bunx)\s+(?:tsc|vite|next|webpack|esbuild|turbo|rollup|prisma)\b"
    r"|(?:\S*/)?(?:tsc|vite|next|webpack|esbuild|turbo|rollup)\b"
    r"|(?:\S*/)?(?:cargo|go)\s+build\b)",
    re.I,
)
_LEAD_ENV_RE = re.compile(
    r"^(?:(?:[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|\"[^\"]*\"|\S+)\s+)|(?:env|time|nice|ionice|sh\s+-c|bash\s+-l?c)\s+)+",
    re.I,
)


def _split_unquoted_segments(text: str) -> list[str]:
    """Split a shell command on unquoted &&, ||, |&, |, ;, and newlines while respecting quotes and escapes."""
    parts: list[str] = []
    buf: list[str] = []
    in_sq = False
    in_dq = False
    esc = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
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
            two = text[i : i + 2]
            if two in ("&&", "||", "|&"):
                seg = "".join(buf).strip()
                if seg:
                    parts.append(seg)
                buf = []
                i += 2
                continue
            if ch in (";", "\n") or (ch == "|" and not (i > 0 and text[i - 1] == ">")):
                seg = "".join(buf).strip()
                if seg:
                    parts.append(seg)
                buf = []
                i += 1
                continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _unwrap_shell_c(seg: str) -> str | None:
    """Unwrap a single `sh -c '...'` or `bash -lc '...'` argument if the whole segment is wrapped."""
    m = re.match(r"^(?:sh|bash)\s+-(?:l?c)\s+(['\"])(.*)\1$", seg, re.DOTALL)
    if not m:
        return None
    q, inner = m.group(1), m.group(2)
    if q == "'":
        if "'" in inner:
            return None
        return inner.strip()
    out: list[str] = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch == "\\" and i + 1 < n and inner[i + 1] in ('"', "\\", "$", "`"):
            out.append(inner[i + 1])
            i += 2
            continue
        if ch == '"':
            return None
        out.append(ch)
        i += 1
    return "".join(out).strip()


def _command_segments(cmd: str) -> list[str]:
    text = (cmd or "").strip()
    if not text:
        return []
    raw_parts = _split_unquoted_segments(text)
    expanded: list[str] = []
    for p in raw_parts:
        inner = _unwrap_shell_c(p)
        if inner:
            expanded.extend(_split_unquoted_segments(inner))
        else:
            expanded.append(p)
    cleaned: list[str] = []
    for p in expanded:
        seg = _LEAD_ENV_RE.sub("", p.strip()).strip()
        if seg:
            cleaned.append(seg)
    return cleaned


def detect_workload_flags(
    cmd: str | None,
    *,
    is_browser: bool = False,
    uses_docker: bool = False,
) -> tuple[bool, bool]:
    """Independently detect browser and Docker execution across all command segments."""
    segs = _command_segments(cmd or "")
    has_browser = bool(is_browser) or any(BROWSER_EXEC_RE.search(s) for s in segs)
    has_docker = bool(uses_docker) or any(DOCKER_EXEC_RE.search(s) for s in segs)
    return has_browser, has_docker


def classify_workload(cmd: str | None, is_browser: bool = False) -> str:
    if is_browser:
        return "browser"
    segs = _command_segments(cmd or "")
    if any(BROWSER_EXEC_RE.search(s) for s in segs):
        return "browser"
    if any(DOCKER_EXEC_RE.search(s) for s in segs):
        return "docker"
    if any(TEST_EXEC_RE.search(s) for s in segs):
        return "test"
    if any(BUILD_EXEC_RE.search(s) for s in segs):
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
    pinned: bool = False,
) -> dict[str, Any]:
    ensure_dirs()
    end_t = time.time() if ended_epoch is None else ended_epoch
    dur = max(0.0, round(end_t - started_epoch, 2))
    real_skipped = [
        {
            "stage": s.get("stage"),
            "lane_id": str(s.get("lane_id") or ""),
            "provider": str(s.get("provider") or ""),
            "reason": redact(str(s.get("reason") or ""), max_len=220),
        }
        for s in (skipped or [])
        if isinstance(s, dict) and not str(s.get("reason") or "").startswith("pinned to ")
    ][:12]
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
        "skipped": real_skipped,
        "pinned": bool(pinned),
        "source": source,
    }
    try:
        with events_log_path().open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, separators=(",", ":")) + "\n")
    except OSError:
        pass
    return entry


def _normalize_event_for_read(rec: dict[str, Any]) -> dict[str, Any]:
    """Sanitize legacy pinned-to-X skip noise so old events.jsonl files render cleanly."""
    raw_skipped = rec.get("skipped") or []
    was_pinned = bool(rec.get("pinned", False))
    real_skipped: list[dict[str, Any]] = []
    for item in raw_skipped:
        if not isinstance(item, dict):
            continue
        reason = str(item.get("reason") or "")
        if reason.startswith("pinned to "):
            was_pinned = True
            continue
        real_skipped.append(item)
    if was_pinned != bool(rec.get("pinned", False)) or len(real_skipped) != len(raw_skipped):
        rec = dict(rec)
        rec["skipped"] = real_skipped
        rec["pinned"] = was_pinned
    return rec


def read_events(
    *,
    since_sec: float | None = None,
    provider: str | None = None,
    lane_id: str | None = None,
    status: str | None = None,
    workload: str | None = None,
    source: str | None = None,
    q: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    path = events_log_path()
    if not path.is_file():
        return []
    cutoff = (time.time() - since_sec) if since_sec else 0.0
    q_low = (q or "").strip().lower()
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
                rec = _normalize_event_for_read(rec)
                if provider and rec.get("provider") != provider:
                    continue
                if lane_id and rec.get("lane_id") != lane_id:
                    continue
                if status == "ok" and not rec.get("ok"):
                    continue
                if status == "failed" and rec.get("ok"):
                    continue
                if workload and rec.get("workload") != workload:
                    continue
                if source and rec.get("source") != source:
                    continue
                if q_low:
                    hay = f"{rec.get('cmd', '')} {rec.get('project', '')} {rec.get('lane_id', '')} {rec.get('provider', '')}".lower()
                    if q_low not in hay:
                        continue
                out.append(rec)
    except OSError:
        return []
    out.reverse()
    return out[: max(1, min(limit, 1000))]


def _is_cloud_provider(provider: Any) -> bool:
    return str(provider or "").strip().lower() not in ("", "local", "none", "unknown")


def _build_timeline(events: list[dict[str, Any]], range_sec: float, buckets: int = 18) -> list[dict[str, Any]]:
    now = time.time()
    span = max(300.0, float(range_sec or 21600.0))
    start = now - span
    step = span / buckets
    slots_arr = [
        {"ts": round(start + i * step, 1), "label": "", "ok": 0, "failed": 0, "spillovers": 0, "cloud": 0, "local": 0}
        for i in range(buckets)
    ]
    for idx, b in enumerate(slots_arr):
        dt = datetime.datetime.fromtimestamp(b["ts"] + step / 2.0, datetime.timezone.utc)
        if span <= 86400:
            b["label"] = dt.strftime("%H:%M")
        else:
            b["label"] = dt.strftime("%b %d")
    for e in events:
        ts = float(e.get("ts") or 0.0)
        if ts < start or ts > now + 60:
            continue
        bi = min(buckets - 1, max(0, int((ts - start) / step)))
        cell = slots_arr[bi]
        if e.get("ok"):
            cell["ok"] += 1
        else:
            cell["failed"] += 1
        if e.get("skipped"):
            cell["spillovers"] += 1
        prov = str(e.get("provider") or "").strip().lower()
        if prov == "local":
            cell["local"] += 1
        elif _is_cloud_provider(prov):
            cell["cloud"] += 1
    return slots_arr


def summarize_history(
    *,
    range_sec: float = 21600.0,
    provider: str | None = None,
    lane_id: str | None = None,
    status: str | None = None,
    workload: str | None = None,
    source: str | None = None,
    q: str | None = None,
    limit: int = 120,
) -> dict[str, Any]:
    events = read_events(
        since_sec=range_sec,
        provider=provider,
        lane_id=lane_id,
        status=status,
        workload=workload,
        source=source,
        q=q,
        limit=1000,
    )
    total = len(events)
    ok_count = sum(1 for e in events if e.get("ok"))
    by_provider: Counter[str] = Counter()
    by_lane: Counter[str] = Counter()
    lane_ok: Counter[str] = Counter()
    lane_dur: dict[str, float] = {}
    lane_provider: dict[str, str] = {}
    by_workload: Counter[str] = Counter()
    spillovers = 0
    total_dur = 0.0
    cloud_runs = 0
    local_runs = 0
    unrouted_runs = 0
    cloud_dur = 0.0

    for e in events:
        prov = str(e.get("provider") or "unknown")
        prov_norm = prov.strip().lower()
        lid = str(e.get("lane_id") or prov)
        dur = float(e.get("duration_sec") or 0.0)
        by_provider[prov] += 1
        by_lane[lid] += 1
        lane_provider[lid] = prov
        lane_dur[lid] = lane_dur.get(lid, 0.0) + dur
        if e.get("ok"):
            lane_ok[lid] += 1
        by_workload[str(e.get("workload") or "job")] += 1
        if e.get("skipped"):
            spillovers += 1
        total_dur += dur
        if prov_norm == "local":
            local_runs += 1
        elif _is_cloud_provider(prov_norm):
            cloud_runs += 1
            cloud_dur += dur
        else:
            unrouted_runs += 1

    shares = [
        {
            "lane_id": lid,
            "provider": lane_provider.get(lid, "unknown"),
            "count": cnt,
            "ok": lane_ok[lid],
            "failed": cnt - lane_ok[lid],
            "pct": round(100.0 * cnt / total, 1) if total else 0.0,
            "avg_duration_sec": round(lane_dur.get(lid, 0.0) / cnt, 2) if cnt else 0.0,
            "total_duration_sec": round(lane_dur.get(lid, 0.0), 1),
        }
        for lid, cnt in by_lane.most_common()
    ]
    return {
        "range_sec": range_sec,
        "total": total,
        "ok": ok_count,
        "failed": total - ok_count,
        "success_rate": round(100.0 * ok_count / total, 1) if total else None,
        "spillovers": spillovers,
        "cloud_runs": cloud_runs,
        "local_runs": local_runs,
        "unrouted_runs": unrouted_runs,
        "offload_pct": round(100.0 * cloud_runs / total, 1) if total else 0.0,
        "local_cpu_saved_sec": round(cloud_dur, 1),
        "total_duration_sec": round(total_dur, 1),
        "avg_duration_sec": round(total_dur / total, 2) if total else 0.0,
        "by_provider": dict(by_provider),
        "by_workload": dict(by_workload),
        "lane_shares": shares,
        "timeline": _build_timeline(events, range_sec),
        "events": events[:limit],
    }


def read_recent_tail(limit: int = 8, max_bytes: int = 262144) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """O(1) tail reader for events.jsonl (safe even if legacy log files are tens of MB)."""
    from boxlane.slots import detect_process_origin, parse_cwd_origin, summarize_command

    path = events_log_path()
    empty_stats = {
        "window_runs": 0,
        "cloud_runs": 0,
        "local_runs": 0,
        "unrouted_runs": 0,
        "offload_pct": None,
        "cpu_saved_sec": 0.0,
        "ok_runs": 0,
    }
    if not path.is_file():
        return [], empty_stats
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                raw = f.read(max_bytes)
                nl = raw.find(b"\n")
                if nl >= 0:
                    raw = raw[nl + 1 :]
            else:
                raw = f.read()
    except OSError:
        return [], empty_stats

    parsed: list[dict[str, Any]] = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            parsed.append(_normalize_event_for_read(rec))

    if not parsed:
        return [], empty_stats

    now = time.time()
    recent_window = [e for e in parsed if (now - float(e.get("ts") or 0.0)) <= 21600.0] or parsed[-40:]
    cloud_runs = 0
    local_runs = 0
    unrouted_runs = 0
    ok_runs = 0
    cpu_saved = 0.0
    for e in recent_window:
        prov_norm = str(e.get("provider") or "").strip().lower()
        if prov_norm == "local":
            local_runs += 1
        elif _is_cloud_provider(prov_norm):
            cloud_runs += 1
            cpu_saved += float(e.get("duration_sec") or 0.0)
        else:
            unrouted_runs += 1
        if e.get("ok"):
            ok_runs += 1
    stats = {
        "window_runs": len(recent_window),
        "cloud_runs": cloud_runs,
        "local_runs": local_runs,
        "unrouted_runs": unrouted_runs,
        "offload_pct": round(100.0 * cloud_runs / len(recent_window), 1) if recent_window else None,
        "cpu_saved_sec": round(cpu_saved, 1),
        "ok_runs": ok_runs,
    }

    compact_recent: list[dict[str, Any]] = []
    for e in reversed(parsed[-max(1, min(limit, 24)) :]):
        cwd = str(e.get("cwd") or "")
        proj, wt = parse_cwd_origin(cwd)
        oid, olabel = detect_process_origin(None, cwd=cwd, source=str(e.get("source") or ""))
        skips = [
            {"lane_id": str(s.get("lane_id") or ""), "reason": redact(str(s.get("reason") or ""), max_len=120)}
            for s in (e.get("skipped") or [])[:4]
            if isinstance(s, dict)
        ]
        compact_recent.append({
            "ts": e.get("ts"),
            "ok": bool(e.get("ok")),
            "rc": int(e.get("rc") or 0),
            "duration_sec": float(e.get("duration_sec") or 0.0),
            "lane_id": str(e.get("lane_id") or ""),
            "provider": str(e.get("provider") or ""),
            "instance": str(e.get("instance") or ""),
            "workload": str(e.get("workload") or "job"),
            "project": proj or str(e.get("project") or ""),
            "worktree": wt,
            "origin_id": oid,
            "origin_label": olabel,
            "summary": summarize_command(e.get("cmd")),
            "cmd": redact(str(e.get("cmd") or ""), max_len=240),
            "cwd": cwd,
            "skipped": skips,
            "pinned": bool(e.get("pinned", False)),
            "source": str(e.get("source") or ""),
        })
    return compact_recent, stats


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
