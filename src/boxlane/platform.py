"""Cross-platform host telemetry & OS helpers (Linux + macOS)."""
from __future__ import annotations

import glob
import os
import platform
import shutil
import subprocess
from typing import Any


def is_linux() -> bool:
    return platform.system() == "Linux"


def is_macos() -> bool:
    return platform.system() == "Darwin"


def cpu_count() -> int:
    return os.cpu_count() or 1


def load_averages() -> tuple[float, float, float]:
    try:
        l1, l5, l15 = os.getloadavg()
        return round(l1, 2), round(l5, 2), round(l15, 2)
    except (OSError, AttributeError):
        return 0.0, 0.0, 0.0


def load_1m() -> float:
    return load_averages()[0]


def memory_info_gib() -> dict[str, float | None]:
    """Return {'total_gib', 'available_gib', 'used_pct'} across Linux and macOS."""
    if is_linux():
        try:
            vals: dict[str, int] = {}
            with open("/proc/meminfo", encoding="ascii", errors="replace") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2 and parts[0].endswith(":"):
                        key = parts[0][:-1]
                        if key in ("MemTotal", "MemAvailable", "MemFree"):
                            vals[key] = int(parts[1])
            total = vals.get("MemTotal")
            avail = vals.get("MemAvailable", vals.get("MemFree"))
            if total and avail is not None:
                tot_g = round(total / (1024.0 * 1024.0), 2)
                av_g = round(avail / (1024.0 * 1024.0), 2)
                pct = round(100.0 * max(0.0, tot_g - av_g) / tot_g, 1) if tot_g > 0 else None
                return {"total_gib": tot_g, "available_gib": av_g, "used_pct": pct}
        except Exception:
            pass

    if is_macos():
        try:
            tot_out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=2).strip()
            tot_bytes = int(tot_out)
            vm_out = subprocess.check_output(["vm_stat"], text=True, timeout=2)
            page_size = 4096
            pages_free = 0
            pages_inactive = 0
            pages_spec = 0
            for line in vm_out.splitlines():
                if "page size of" in line:
                    try:
                        page_size = int(line.split("page size of")[1].split()[0])
                    except Exception:
                        pass
                elif line.startswith("Pages free:"):
                    pages_free = int(line.split(":")[1].strip().rstrip("."))
                elif line.startswith("Pages inactive:"):
                    pages_inactive = int(line.split(":")[1].strip().rstrip("."))
                elif line.startswith("Pages speculative:"):
                    pages_spec = int(line.split(":")[1].strip().rstrip("."))
            avail_bytes = (pages_free + pages_inactive + pages_spec) * page_size
            tot_g = round(tot_bytes / (1024.0 ** 3), 2)
            av_g = round(avail_bytes / (1024.0 ** 3), 2)
            pct = round(100.0 * max(0.0, tot_g - av_g) / tot_g, 1) if tot_g > 0 else None
            return {"total_gib": tot_g, "available_gib": av_g, "used_pct": pct}
        except Exception:
            pass

    return {"total_gib": None, "available_gib": 8.0, "used_pct": None}


def mem_available_gib() -> float:
    av = memory_info_gib().get("available_gib")
    return float(av) if av is not None else 8.0


def cpu_psi() -> dict[str, float] | None:
    """Read Linux CPU Pressure Stall Information (PSI) if available."""
    if not is_linux():
        return None
    try:
        with open("/proc/pressure/cpu", encoding="ascii", errors="replace") as f:
            for line in f:
                if line.startswith("some "):
                    out: dict[str, float] = {}
                    for tok in line.split()[1:]:
                        if "=" in tok:
                            k, v = tok.split("=", 1)
                            if k in ("avg10", "avg60", "avg300"):
                                out[k] = round(float(v), 2)
                    return out or None
    except Exception:
        return None
    return None


def host_snapshot() -> dict[str, Any]:
    l1, l5, l15 = load_averages()
    mem = memory_info_gib()
    return {
        "hostname": platform.node() or "localhost",
        "os": platform.system().lower(),
        "arch": platform.machine(),
        "cores": cpu_count(),
        "load": [l1, l5, l15],
        "mem_total_gib": mem["total_gib"],
        "mem_available_gib": mem["available_gib"],
        "mem_used_pct": mem["used_pct"],
        "psi": cpu_psi(),
    }


def low_priority_prefix(nice_level: int = 10, idle_io: bool = True) -> list[str]:
    """Return OS-appropriate nice/ionice command prefix (safe on Linux and macOS)."""
    prefix: list[str] = []
    if idle_io and is_linux() and shutil.which("ionice"):
        prefix.extend(["ionice", "-c", "3"])
    if shutil.which("nice"):
        prefix.extend(["nice", "-n", str(int(nice_level))])
    return prefix


def find_executable(name: str) -> str | None:
    """Locate a CLI binary on PATH, ~/.local/bin, ~/.bun/bin, or nvm node bin dirs (systemd-safe)."""
    found = shutil.which(name)
    if found:
        return found
    home = os.path.expanduser("~")
    candidates = [
        os.path.join(home, ".local", "bin", name),
        os.path.join(home, ".bun", "bin", name),
        os.path.join("/usr/local/bin", name),
    ]
    nvm_matches = sorted(glob.glob(os.path.join(home, ".nvm", "versions", "node", "*", "bin", name)), reverse=True)
    candidates.extend(nvm_matches)
    for path in candidates:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None

