"""Unified Boxlane CLI entrypoint (`boxlane run|explain|status|ui|init|provider|lanes|hooks|slot|gate|history|doctor`)."""
from __future__ import annotations

import argparse
import getpass
import json
import math
import pathlib
import shlex
import sys
import webbrowser
from typing import Any

from boxlane import __version__, config, diagnostics, gate, health, ledger, paths, router
from boxlane.providers import get_driver, list_catalog
from boxlane.providers.base import RunRequest
from boxlane.security import delete_credentials, safe_key, save_credentials


def _cmd_run(args: argparse.Namespace) -> int:
    if int(args.timeout) <= 0:
        sys.stderr.write(f"Error: --timeout must be a positive integer (got {args.timeout})\n")
        return 2
    cmd_parts = list(args.command or [])
    if cmd_parts and cmd_parts[0] == "--":
        cmd_parts = cmd_parts[1:]
    if not cmd_parts:
        sys.stderr.write("Usage: boxlane run [options] -- <command...>\n")
        return 2
    user_cmd = cmd_parts[0] if len(cmd_parts) == 1 else shlex.join(cmd_parts)
    workdir = pathlib.Path(args.dir).resolve() if args.dir else pathlib.Path.cwd().resolve()

    if args.dry_run:
        is_b, uses_d = router.detect_flags(user_cmd, bool(args.browser), bool(args.docker))
        cfg = config.load_config()
        sim = router.simulate_route(
            cfg["lanes"],
            is_browser=is_b,
            uses_docker=uses_d,
            timeout_sec=int(args.timeout),
            cwd=str(workdir),
            pin_lane=args.lane,
            allow_local=not bool(args.no_fallback),
        )
        reason = sim.get("reason") or ("" if sim.get("selected_lane") else "no eligible lane available")
        payload = {
            "dry_run": True,
            "cmd": user_cmd,
            "workdir": str(workdir),
            "is_browser": is_b,
            "uses_docker": uses_d,
            "timeout_sec": int(args.timeout),
            "allow_local_fallback": not bool(args.no_fallback),
            **sim,
            "reason": reason,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"Dry-run route: {user_cmd}")
            print(f"  Flags  : browser={'yes' if is_b else 'no'}, docker={'yes' if uses_d else 'no'}, timeout={int(args.timeout)}s")
            if sim.get("selected_lane"):
                print(
                    f"  Target : #{sim['selected_stage']} {sim['selected_lane']} "
                    f"({sim['provider']}:{sim.get('instance') or 'default'})"
                )
            else:
                print(f"  Target : NONE ({reason})")
            if sim.get("skipped"):
                print("  Skipped:")
                for s in sim["skipped"]:
                    print(f"    - #{s['stage']} {s['lane_id']} ({s['provider']}): {s['reason']}")
        return 0 if sim.get("selected_lane") else 125

    req = RunRequest(
        cmd=user_cmd,
        workdir=workdir,
        is_browser=bool(args.browser),
        uses_docker=bool(args.docker),
        timeout_sec=int(args.timeout),
        install_mode=args.install,
        extra_env=list(args.env or []),
        extra_includes=list(args.include or []),
        pull_specs=list(args.pull or []),
        no_sync=bool(args.no_sync),
    )
    res = router.dispatch(
        req,
        pin_lane=args.lane,
        allow_local_fallback=not bool(args.no_fallback),
        verbose=not bool(args.quiet),
    )
    if res.stderr and res.rc == 125:
        sys.stderr.write(res.stderr)
    return int(res.rc)


def _cmd_explain(args: argparse.Namespace) -> int:
    if args.timeout is not None and int(args.timeout) <= 0:
        sys.stderr.write(f"Error: --timeout must be a positive integer (got {args.timeout})\n")
        return 2
    cmd_parts = list(args.command or [])
    if cmd_parts and cmd_parts[0] == "--":
        cmd_parts = cmd_parts[1:]
    if not cmd_parts:
        sys.stderr.write("Usage: boxlane explain [--json] [--dir PATH] [--timeout SEC] -- <command...>\n")
        return 2
    user_cmd = cmd_parts[0] if len(cmd_parts) == 1 else shlex.join(cmd_parts)
    workdir = pathlib.Path(args.dir).resolve() if args.dir else pathlib.Path.cwd().resolve()
    cfg = config.load_config()
    timeout_sec = (
        int(args.timeout)
        if args.timeout is not None
        else int(cfg.get("settings", {}).get("default_timeout_sec", 600))
    )
    gate_info = gate.explain_rewrite(user_cmd)
    is_passthrough = gate_info.get("action") == "passthrough"
    is_b, uses_d = router.detect_flags(
        user_cmd,
        explicit_browser=bool(gate_info.get("is_browser")),
        explicit_docker=bool(gate_info.get("uses_docker")),
    )
    route_reason = ""
    route_info: dict[str, Any] | None
    if is_passthrough:
        route_info = None
    else:
        pin_lane = "local" if gate_info.get("mode") in ("browser-slot", "test-slot") else None
        sim = router.simulate_route(
            cfg["lanes"],
            is_browser=is_b,
            uses_docker=uses_d,
            timeout_sec=timeout_sec,
            cwd=str(workdir),
            pin_lane=pin_lane,
            allow_local=True,
        )
        route_reason = sim.get("reason") or ("" if sim.get("selected_lane") else "no eligible lane available")
        route_info = {**sim, "reason": route_reason}
    payload = {
        "cmd": user_cmd,
        "workdir": str(workdir),
        "timeout_sec": timeout_sec,
        "is_browser": is_b,
        "uses_docker": uses_d,
        "gate": gate_info,
        "route": route_info,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0
    action_label = str(gate_info.get("action") or "passthrough").upper()
    mode_label = f" ({gate_info['mode']})" if gate_info.get("mode") else ""
    print(f"Command : {user_cmd}")
    print(f"Hook    : {action_label}{mode_label} — {gate_info.get('reason', '')}")
    if gate_info.get("hooks_paused"):
        print("Warning : Auto-offload hooks are globally paused (`auto_offload_hooks=false`); live hooks will pass through.")
    print(f"Rewrite : {gate_info.get('rewritten', user_cmd)}")
    if gate_info.get("steps"):
        print("Steps   :")
        for idx, step in enumerate(gate_info["steps"], start=1):
            print(f"  {idx}. {step}")
    if route_info is None:
        print("Route   : LOCAL DIRECT (passthrough — runs directly without Boxlane router)")
    elif route_info.get("selected_lane"):
        print(
            f"Route   : #{route_info['selected_stage']} {route_info['selected_lane']} "
            f"({route_info['provider']}:{route_info.get('instance') or 'default'}) "
            f"[browser={'yes' if is_b else 'no'}, docker={'yes' if uses_d else 'no'}, timeout={timeout_sec}s]"
        )
    else:
        print(f"Route   : NONE ({route_reason})")
    if route_info and route_info.get("skipped"):
        print("Skipped :")
        for s in route_info["skipped"]:
            print(f"  - #{s['stage']} {s['lane_id']} ({s['provider']}): {s['reason']}")
    return 0


def _cmd_slot(args: argparse.Namespace) -> int:
    timeout = int(args.timeout)
    cmd_parts = list(args.command or [])
    while cmd_parts and cmd_parts[0] != "--":
        tok = cmd_parts[0]
        if tok == "--timeout":
            if len(cmd_parts) < 2:
                sys.stderr.write("Error: --timeout requires an integer value\n")
                return 2
            try:
                timeout = int(cmd_parts[1])
            except ValueError:
                sys.stderr.write(f"Error: --timeout must be a positive integer (got {cmd_parts[1]})\n")
                return 2
            cmd_parts = cmd_parts[2:]
        elif tok.startswith("--timeout="):
            raw_val = tok.split("=", 1)[1]
            try:
                timeout = int(raw_val)
            except ValueError:
                sys.stderr.write(f"Error: --timeout must be a positive integer (got {raw_val})\n")
                return 2
            cmd_parts = cmd_parts[1:]
        else:
            break
    if timeout <= 0:
        sys.stderr.write(f"Error: --timeout must be a positive integer (got {timeout})\n")
        return 2
    if cmd_parts and cmd_parts[0] == "--":
        cmd_parts = cmd_parts[1:]
    if not cmd_parts:
        sys.stderr.write("Usage: boxlane slot {browser|test} -- <command...>\n")
        return 2
    user_cmd = cmd_parts[0] if len(cmd_parts) == 1 else shlex.join(cmd_parts)
    req = RunRequest(
        cmd=user_cmd,
        workdir=pathlib.Path.cwd().resolve(),
        is_browser=(args.kind == "browser"),
        timeout_sec=timeout,
    )
    res = router.dispatch(req, pin_lane="local", allow_local_fallback=True, source=f"local-{args.kind}", verbose=False)
    return int(res.rc)


def _cmd_status(args: argparse.Namespace) -> int:
    snap = router.fleet_snapshot()
    if args.json:
        print(json.dumps(snap, indent=2))
        return 0
    h = snap["host"]
    print(f"Boxlane v{__version__} · Host {h['hostname']} ({h['os']}/{h['arch']}, {h['cores']}c, load {h['load'][0]}, {h['mem_available_gib']} GiB RAM free)")
    print("-" * 88)
    print(f"{'#':>2}  {'LANE':16s} {'PROVIDER':11s} {'STATE':12s} {'SLOTS':10s} {'BUDGET':20s} {'CAPS'}")
    for l in snap["lanes"]:
        sl = l["slots"]
        slot_txt = f"{sl['job_busy']}/{sl['job_total']}j {sl['browser_busy']}/{sl['browser_total']}b"
        caps = []
        if l["supports_browser"]:
            caps.append("browser")
        if l["supports_docker"]:
            caps.append("docker")
        caps.append(f"≤{l['max_timeout_sec']}s")
        print(
            f"{l['stage']:>2}  {l['id']:16s} {l['provider']:11s} {l['state']:12s} "
            f"{slot_txt:10s} {str(l['budget'].get('label', ''))[:20]:20s} {', '.join(caps)}"
        )
    if snap["active_jobs"]:
        print("\nActive Jobs:")
        for j in snap["active_jobs"]:
            print(f"  - [{j.get('slot_id')}] pid={j.get('pid')} {j.get('cmd', '')[:80]}")
    print("\nNext-Job Routes:")
    for sc, info in snap["scenarios"].items():
        print(f"  {sc:8s} -> {info['selected_lane'] or 'NONE'} ({info['provider'] or 'unavailable'})")
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    paths.ensure_dirs()
    if args.import_legacy:
        from boxlane.migrate import migrate_legacy_vps
        try:
            rep = migrate_legacy_vps()
        except FileNotFoundError as exc:
            print(str(exc))
            return 1
        print(
            f"Migrated legacy VPS offload -> {paths.routing_config_path()}: "
            f"{rep['lanes_imported']} lanes, "
            f"{len(rep['credentials_imported'])} credential sets ({', '.join(rep['credentials_imported']) or 'none'}), "
            f"{len(rep['ledgers_imported'])} usage ledgers, "
            f"{rep['events_imported']} history events."
        )
        return 0

    cfg = config.load_config()
    out = config.save_config(cfg)
    print(f"Initialized Boxlane config at {out}")
    print("Next steps:")
    print("  1. Connect a provider:  boxlane provider add ssh   (or modal / e2b / daytona / freestyle / instabox / codespaces / simular / altare)")
    print("  2. Or launch the UI:    boxlane ui")
    print("  3. Enable agent hooks:  boxlane hooks install claude")
    return 0


def _cmd_provider(args: argparse.Namespace) -> int:
    sub = args.provider_cmd
    if sub == "list":
        for item in list_catalog():
            caps = ("Docker, " if item["supports_docker"] else "") + ("Browser" if item["supports_browser"] else "Unit-only")
            print(f"  {item['kind']:11s}  {item['name']:18s}  [{caps:15s}]  {item['tagline']}")
        return 0

    if sub == "add":
        drv = get_driver(args.kind)
        if not drv:
            print(f"Unknown provider `{args.kind}`. Run `boxlane provider list` to see available providers.")
            return 1
        lane = dict(drv.meta.default_lane)
        raw_id = (args.id or "").strip() or str(lane.get("id") or f"{args.kind}-1").strip()
        lane["id"] = safe_key(raw_id)
        if args.label:
            lane["label"] = args.label

        creds: dict[str, Any] = {}
        cli_supplied = False
        if getattr(args, "host", None):
            host_val = str(args.host).strip()
            creds["host"] = host_val
            lane["host"] = host_val
            cli_supplied = True
        if getattr(args, "user", None):
            user_val = str(args.user).strip()
            creds["user"] = user_val
            lane["user"] = user_val
            cli_supplied = True
        if getattr(args, "port", None) is not None:
            port_val = int(args.port)
            if not (1 <= port_val <= 65535):
                sys.stderr.write(f"Error: --port must be between 1 and 65535 (got {args.port})\n")
                return 2
            creds["port"] = str(port_val)
            lane["port"] = port_val
            cli_supplied = True
        for item in (getattr(args, "cred", None) or []):
            if "=" not in item:
                sys.stderr.write(f"Error: --cred must be in KEY=VAL format (got {item!r})\n")
                return 2
            ck, _, cv = item.partition("=")
            ck = ck.strip()
            cv = cv.strip()
            if not ck:
                sys.stderr.write(f"Error: --cred key cannot be empty (got {item!r})\n")
                return 2
            creds[ck] = cv
            if ck in ("host", "user", "port", "identity_file", "config_dir"):
                lane[ck] = int(cv) if ck == "port" and cv.isdigit() else cv
            cli_supplied = True

        skip_prompts = bool(args.non_interactive) or cli_supplied
        for f in drv.meta.auth_fields:
            if skip_prompts or f.key in creds:
                continue
            prompt = f"  {f.label}" + (f" [{f.placeholder}]" if f.placeholder else "") + ": "
            val = getpass.getpass(prompt) if f.kind == "secret" else input(prompt)
            val = val.strip()
            if val:
                creds[f.key] = val
                if f.key in ("host", "user", "port", "identity_file", "config_dir"):
                    lane[f.key] = int(val) if f.key == "port" and val.isdigit() else val

        if creds:
            save_credentials(f"{args.kind}-{lane['id']}", creds)
        saved = config.upsert_lane(lane)
        print(f"Added lane `{saved['id']}` ({drv.meta.name}).")
        ok, msg = drv.test_connection(saved)
        print(f"Connection test: {'OK' if ok else 'WARN'} — {msg}")
        return 0

    lane = config.get_lane(args.lane_id)
    if not lane:
        print(f"Lane `{args.lane_id}` not found.")
        return 1
    drv = get_driver(lane["provider"])
    if not drv:
        print(f"Unknown provider `{lane['provider']}`.")
        return 1

    if sub == "test":
        ok, msg = drv.test_connection(lane)
        print(f"[{'OK' if ok else 'FAIL'}] {msg}")
        return 0 if ok else 1
    if sub == "provision":
        ok, msg = drv.provision(lane)
        print(f"[{'OK' if ok else 'FAIL'}] {msg}")
        return 0 if ok else 1
    if sub == "pause":
        ok, msg = drv.pause(lane)
        print(f"[{'OK' if ok else 'FAIL'}] {msg}")
        return 0 if ok else 1
    if sub == "prune":
        ok, msg = drv.prune(lane, prune_all=bool(args.all))
        print(f"[{'OK' if ok else 'FAIL'}] {msg}")
        return 0 if ok else 1
    if sub == "remove":
        delete_credentials(f"{lane['provider']}-{lane['id']}")
        health.reset(f"{lane['provider']}:{lane['id']}")
        health.reset_prefix(f"{lane['provider']}:{lane['id']}:")
        config.delete_lane(lane["id"])
        print(f"Removed lane `{lane['id']}`.")
        return 0
    return 1


def _cmd_lanes(args: argparse.Namespace) -> int:
    sub = args.lanes_cmd
    if sub == "list":
        for idx, l in enumerate(config.load_config()["lanes"], start=1):
            print(f"  {idx:>2}. {l['id']:16s} ({l['provider']:10s}) enabled={l['enabled']} max={l['max_timeout_sec']}s")
        return 0
    if sub in ("enable", "disable"):
        updated = config.update_lane(args.lane_id, {"enabled": sub == "enable"})
        if not updated:
            print(f"Lane `{args.lane_id}` not found.")
            return 1
        print(f"{'Enabled' if sub == 'enable' else 'Disabled'} lane `{args.lane_id}`.")
        return 0
    if sub == "reorder":
        lanes = config.reorder_lanes(args.ids)
        print("New lane order:", " -> ".join(l["id"] for l in lanes))
        return 0
    if sub == "reset-health":
        if args.lane_id:
            existing = config.get_lane(args.lane_id)
            if not existing:
                print(f"Lane `{args.lane_id}` not found.")
                return 1
            bkey = f"{existing['provider']}:{existing['id']}"
            health.reset(bkey)
            health.reset_prefix(f"{bkey}:")
            print(f"Reset circuit breakers for lane `{existing['id']}` ({bkey}).")
            return 0
        health.reset(None)
        print("Reset all circuit breakers.")
        return 0
    if sub == "remove":
        existing = config.get_lane(args.lane_id)
        if not existing:
            print(f"Lane `{args.lane_id}` not found.")
            return 1
        delete_credentials(f"{existing['provider']}-{existing['id']}")
        health.reset(f"{existing['provider']}:{existing['id']}")
        health.reset_prefix(f"{existing['provider']}:{existing['id']}:")
        ok = config.delete_lane(args.lane_id)
        print(f"Removed `{args.lane_id}`." if ok else f"Lane `{args.lane_id}` not found.")
        return 0 if ok else 1
    return 1


def _cmd_hooks(args: argparse.Namespace) -> int:
    sub = args.hooks_cmd
    if sub == "status":
        for h in gate.detect_harnesses():
            det = "detected" if h["detected"] else "not found"
            inst = "INSTALLED" if h["installed"] else "not installed"
            print(f"  {h['id']:12s} {h['name']:14s} [{det:9s}]  {inst:13s}  {h['config_path']}")
        return 0
    if sub == "install":
        targets = args.harnesses or [h["id"] for h in gate.detect_harnesses() if h["detected"]]
        if not targets:
            print("No supported harnesses auto-detected. Specify one: claude, codex, antigravity, opencode.")
            return 1
        had_error = False
        for hid in targets:
            ok, msg = gate.install_hook(hid)
            if not ok:
                had_error = True
            print(f"[{'OK' if ok else 'ERR'}] {msg}")
        return 1 if had_error else 0
    if sub == "uninstall":
        had_error = False
        for hid in args.harnesses:
            ok, msg = gate.uninstall_hook(hid)
            if not ok:
                had_error = True
            print(f"[{'OK' if ok else 'ERR'}] {msg}")
        return 1 if had_error else 0
    return 1


def _cmd_history(args: argparse.Namespace) -> int:
    if not math.isfinite(float(args.hours)) or float(args.hours) <= 0:
        sys.stderr.write(f"Error: --hours must be a positive number (got {args.hours})\n")
        return 2
    if int(args.limit) <= 0:
        sys.stderr.write(f"Error: --limit must be a positive integer (got {args.limit})\n")
        return 2
    data = ledger.summarize_history(
        range_sec=float(args.hours) * 3600.0,
        provider=getattr(args, "provider", None),
        lane_id=getattr(args, "lane", None),
        status=getattr(args, "status", None),
        workload=getattr(args, "workload", None),
        q=getattr(args, "query", None),
        limit=int(args.limit),
    )
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    sr = f"{data['success_rate']}%" if data["success_rate"] is not None else "—"
    print(f"Last {args.hours}h: {data['total']} runs · {sr} ok · {data['spillovers']} spillovers · avg {data['avg_duration_sec']}s")
    for e in data["events"][: min(20, int(args.limit))]:
        ok_mark = "OK " if e.get("ok") else f"E{e.get('rc')}"
        print(f"  [{ok_mark:3s}] {e.get('lane_id',''):14s} {e.get('duration_sec',0):5.1f}s  {e.get('workload','job'):7s}  {e.get('cmd','')[:65]}")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    report = diagnostics.collect_diagnostics()
    exit_code = 1 if (getattr(args, "strict", False) and not report["ok"]) else 0

    if getattr(args, "json", False):
        print(json.dumps(report, indent=2))
        return exit_code

    path_info = report["paths"]
    host = report["host"]
    cli_tools = report["cli_tools"]
    python_sdks = report["python_sdks"]
    credentials_audit = report["credentials"]
    cred_files = credentials_audit["files"]
    cred_warnings = credentials_audit["warnings"]
    tripped_breakers = report["tripped_breakers"]
    lanes_summary = report["lanes"]
    hooks_info = report["hooks"]
    warnings = report["warnings"]

    print(f"Boxlane Doctor · v{report['version']}")
    print(f"  Config file : {path_info['config_file']} ({'exists' if path_info['config_exists'] else 'using defaults'})")
    print(f"  Creds dir   : {path_info['credentials_dir']} ({'exists' if path_info['credentials_dir_exists'] else 'not created'})")
    print(f"  Events log  : {path_info['events_log']}")
    print(f"  Lock dir    : {path_info['lock_dir']}")
    print(f"  Host        : {host['os']}/{host['arch']}, {host['cores']} cores, {host['mem_available_gib']} GiB free")

    print("\nCLI Tools:")
    for tool, info in cli_tools.items():
        status = info["path"] if info["available"] else "missing"
        print(f"  {tool:12s} {'OK' if info['available'] else '--':4s} {status}")

    print("\nOptional Python SDKs:")
    for sdk, info in python_sdks.items():
        print(f"  {sdk:12s} {'installed' if info['installed'] else 'not installed'}")

    print("\nCredentials Audit:")
    if not credentials_audit["exists"]:
        print("  No credentials directory yet.")
    elif not cred_warnings:
        print(f"  OK ({len(cred_files)} file(s), mode {credentials_audit['dir_mode']})")
    else:
        for w in cred_warnings:
            print(f"  [WARN] {w}")

    print("\nCircuit Breakers:")
    if not tripped_breakers:
        print("  None tripped.")
    else:
        for b in tripped_breakers:
            print(f"  [TRIPPED] {b['key']} ({b['remaining_sec']}s remaining, fails={b['fails']}): {b['reason']}")
            print(f"            Reset: {b['reset_hint']}")

    print("\nLanes:")
    for l in lanes_summary:
        detail = l["ready_reason"] or l["config_reason"]
        print(f"  #{l['stage']} {l['id']:14s} [{l['state']:12s}] {detail}")

    print("\nAgent Hooks:")
    for h in hooks_info:
        jstat = "valid" if h["json_valid"] else f"INVALID ({h['json_error']})"
        print(f"  {h['id']:12s} detected={h['detected']} installed={h['installed']} json={jstat}")

    if warnings:
        print(f"\nWarnings ({len(warnings)}):")
        for w in warnings:
            print(f"  - {w}")
    return exit_code


def _cmd_ui(args: argparse.Namespace) -> int:
    from boxlane.server import serve
    if args.open:
        webbrowser.open(f"http://{args.host}:{args.port}")
    try:
        serve(
            host=args.host,
            port=int(args.port),
            auth_token=args.auth_token,
            demo=bool(args.demo),
            read_only=bool(args.read_only),
        )
    except ValueError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 2
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="boxlane",
        description="Boxlane — Multi-lane micro-VM & sandbox compute router for AI coding agents",
    )
    p.add_argument("--version", action="version", version=f"boxlane {__version__}")
    sub = p.add_subparsers(dest="cmd")

    # run
    pr = sub.add_parser("run", help="Route and execute a command across your configured compute fleet")
    pr.add_argument("--browser", action="store_true", help="Mark workload as browser / Playwright (acquires exclusive browser lock)")
    pr.add_argument("--docker", action="store_true", help="Mark workload as requiring Docker-in-Docker")
    pr.add_argument("--timeout", type=int, default=600, help="Command timeout in seconds (default: 600)")
    pr.add_argument("--lane", default=None, help="Pin execution to a specific lane ID")
    pr.add_argument("--dir", default=None, help="Working directory to sync (default: current directory)")
    pr.add_argument("--install", choices=["auto", "always", "never"], default="auto", help="Dependency install mode")
    pr.add_argument("-e", "--env", action="append", default=[], help="Pass KEY=VAL env var to remote run (repeatable)")
    pr.add_argument("--include", action="append", default=[], help="Include gitignored path in sync (repeatable)")
    pr.add_argument("--pull", action="append", default=[], help="Pull REMOTE_REL[:LOCAL_PATH] artifacts back (repeatable)")
    pr.add_argument("--no-sync", action="store_true", help="Skip workspace upload sync")
    pr.add_argument("--no-fallback", action="store_true", help="Do not fall back to local host if cloud lanes are unavailable")
    pr.add_argument("--dry-run", action="store_true", help="Simulate routing decision without executing or acquiring locks")
    pr.add_argument("--json", action="store_true", help="Output machine-readable JSON (with --dry-run)")
    pr.add_argument("-q", "--quiet", action="store_true", help="Suppress Boxlane routing banners on stderr")
    pr.add_argument("command", nargs=argparse.REMAINDER, help="Command to execute (prefix with --)")
    pr.set_defaults(func=_cmd_run)

    # explain
    pex = sub.add_parser("explain", help="Explain hook rewrite rules and predicted live fleet route for a command")
    pex.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    pex.add_argument("--dir", default=None, help="Working directory to evaluate (default: current directory)")
    pex.add_argument("--timeout", type=int, default=None, help="Command timeout in seconds (default: configured default)")
    pex.add_argument("command", nargs=argparse.REMAINDER, help="Command to analyze (prefix with --)")
    pex.set_defaults(func=_cmd_explain)

    # slot
    pslot = sub.add_parser("slot", help="Run a command locally inside Boxlane's flock concurrency gate")
    pslot.add_argument("kind", choices=["browser", "test"])
    pslot.add_argument("--timeout", type=int, default=900)
    pslot.add_argument("command", nargs=argparse.REMAINDER)
    pslot.set_defaults(func=_cmd_slot)

    # status
    pst = sub.add_parser("status", help="Show live fleet lanes, slots, budgets, and next-job routes")
    pst.add_argument("--json", action="store_true")
    pst.set_defaults(func=_cmd_status)

    # init
    pi = sub.add_parser("init", help="Initialize Boxlane configuration")
    pi.add_argument("--import-legacy", action="store_true", help="Import existing ~/.config/vps-offload/routing.json")
    pi.set_defaults(func=_cmd_init)

    # provider
    pp = sub.add_parser("provider", help="Connect, test, provision, pause, or prune compute providers")
    ppsub = pp.add_subparsers(dest="provider_cmd", required=True)
    ppsub.add_parser("list", help="List all 10 supported provider drivers")
    pp_add = ppsub.add_parser("add", help="Connect a new provider lane interactively")
    pp_add.add_argument("kind", help="Provider kind (ssh, modal, e2b, daytona, freestyle, instabox, codespaces, simular, altare, local)")
    pp_add.add_argument("--id", default=None, help="Custom lane ID")
    pp_add.add_argument("--label", default=None, help="Display label")
    pp_add.add_argument("--host", default=None, help="Remote host (for SSH/Altare providers)")
    pp_add.add_argument("--user", default=None, help="Remote user (for SSH/Altare providers)")
    pp_add.add_argument("--port", type=int, default=None, help="Remote SSH port")
    pp_add.add_argument("--cred", action="append", default=[], help="Credential KEY=VAL pair (repeatable; skips interactive prompts)")
    pp_add.add_argument("--non-interactive", action="store_true")
    for act in ("test", "provision", "pause", "remove"):
        pa = ppsub.add_parser(act, help=f"{act.title()} a configured lane")
        pa.add_argument("lane_id")
    ppr = ppsub.add_parser("prune", help="Prune stale workspaces on a remote lane")
    ppr.add_argument("lane_id")
    ppr.add_argument("--all", action="store_true")
    pp.set_defaults(func=_cmd_provider)

    # lanes
    pl = sub.add_parser("lanes", help="Manage routing lane order and enable/disable state")
    plsub = pl.add_subparsers(dest="lanes_cmd", required=True)
    plsub.add_parser("list")
    for act in ("enable", "disable", "remove"):
        pa = plsub.add_parser(act)
        pa.add_argument("lane_id")
    plr = plsub.add_parser("reorder")
    plr.add_argument("ids", nargs="+")
    plrh = plsub.add_parser("reset-health", help="Reset circuit-breaker cooldowns for one lane or all lanes")
    plrh.add_argument("lane_id", nargs="?", default=None, help="Optional lane ID to reset (omit to reset all)")
    pl.set_defaults(func=_cmd_lanes)

    # hooks
    ph = sub.add_parser("hooks", help="Install or manage AI agent PreToolUse auto-offload hooks")
    phsub = ph.add_subparsers(dest="hooks_cmd", required=True)
    phsub.add_parser("status")
    phi = phsub.add_parser("install")
    phi.add_argument("harnesses", nargs="*", help="claude, codex, antigravity, opencode (default: all detected)")
    phu = phsub.add_parser("uninstall")
    phu.add_argument("harnesses", nargs="+")
    ph.set_defaults(func=_cmd_hooks)

    # history
    phist = sub.add_parser("history", help="Inspect dispatch history and load-balancing analytics")
    phist.add_argument("--hours", type=float, default=6.0)
    phist.add_argument("--limit", type=int, default=50)
    phist.add_argument("--lane", default=None, help="Filter by lane ID")
    phist.add_argument("--provider", default=None, help="Filter by provider kind")
    phist.add_argument("--status", choices=["ok", "failed"], default=None, help="Filter by execution outcome")
    phist.add_argument("--workload", default=None, help="Filter by workload type (e.g. test, build, browser, docker, job)")
    phist.add_argument("-q", "--query", default=None, help="Substring filter over command, project, lane, and provider")
    phist.add_argument("--json", action="store_true")
    phist.set_defaults(func=_cmd_history)

    # doctor
    pd = sub.add_parser("doctor", help="Diagnose Boxlane environment, providers, and agent hooks")
    pd.add_argument("--json", action="store_true", help="Output machine-readable JSON diagnostics")
    pd.add_argument("--strict", action="store_true", help="Exit with status 1 if any diagnostic warnings or tripped breakers exist")
    pd.set_defaults(func=_cmd_doctor)

    # ui
    pui = sub.add_parser("ui", help="Launch the standalone Boxlane Control Plane Web UI")
    pui.add_argument("--host", default="127.0.0.1")
    pui.add_argument("--port", type=int, default=8795)
    pui.add_argument("--open", action="store_true", help="Open browser automatically")
    pui.add_argument("--auth-token", default=None, help="Require Bearer/cookie auth token (mandatory for non-loopback binds)")
    pui.add_argument("--demo", action="store_true", help="Run in safe public interactive sandbox demo mode (no host shell execution)")
    pui.add_argument("--read-only", action="store_true", help="Disable mutating actions, shell dispatch, and hook edits")
    pui.set_defaults(func=_cmd_ui)

    # gate
    pg = sub.add_parser("gate", help="Internal PreToolUse hook entrypoint (reads stdin JSON)")
    pg.add_argument("--harness", choices=["auto", "claude", "codex", "antigravity"], default="auto")
    pg.set_defaults(func=lambda a: gate.main(["--harness", a.harness]))

    return p


_PROVIDER_ADD_FLAGS = frozenset({
    "-h", "--help", "--id", "--label", "--host", "--user", "--port", "--cred", "--non-interactive",
})


def _normalize_cli_argv(argv: list[str]) -> list[str]:
    """Allow leading-dash values after `--id`/`--label`/`--cred` in `provider add` without requiring `=`."""
    if len(argv) >= 2 and argv[0] == "provider" and argv[1] == "add":
        out: list[str] = []
        i = 0
        while i < len(argv):
            tok = argv[i]
            if (
                tok in ("--id", "--label", "--cred")
                and i + 1 < len(argv)
                and argv[i + 1].startswith("-")
                and argv[i + 1] not in _PROVIDER_ADD_FLAGS
            ):
                out.append(f"{tok}={argv[i + 1]}")
                i += 2
                continue
            out.append(tok)
            i += 1
        return out
    return argv


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(_normalize_cli_argv(raw_argv))
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
