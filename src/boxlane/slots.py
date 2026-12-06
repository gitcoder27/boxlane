"""Kernel flock slot manager, non-interfering lock prober, and per-instance lifecycle mutex.

Key design guarantees:
- Locks are advisory kernel `flock(2)` locks held on open file descriptors: if a runner crashes
  or is SIGKILLed, the OS immediately releases the slot (stale JSON metadata never blocks jobs).
- On Linux, `probe_lock()` inspects `/proc/locks` without ever acquiring a lock (even briefly),
  preventing status polls or UI refreshes from stealing a slot from an incoming job.
- On macOS (no `/proc/locks`), `probe_lock()` falls back cleanly to non-blocking `LOCK_SH`.
- Browser workloads atomically acquire `browser` slot + all `job` slots (`[exclusive-browser]`)
  so concurrent unit tests never starve headless Chromium / SwiftShader.
- Same-repo CWD collision detection prevents two concurrent runs from stomping the same remote
  `/srv/offload/<slug>` workspace.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import signal
import stat
import time
from typing import Any, Iterator

from boxlane.paths import ensure_dirs, lock_dir
from boxlane.security import redact, safe_key

EXCLUSIVE_TAG = "[exclusive-browser]"


def read_proc_flocks(path: str = "/proc/locks") -> dict[str, set[int]] | None:
    """Return held flock()s as {'MM:mm:inode': {pid, ...}}, or None when /proc/locks is absent."""
    try:
        with open(path, encoding="ascii", errors="replace") as f:
            text = f.read(1 << 20)
    except OSError:
        return None
    held: dict[str, set[int]] = {}
    for line in text.splitlines():
        parts = line.split()
        if "->" in parts or len(parts) < 6 or parts[1] != "FLOCK":
            continue
        try:
            pid = int(parts[4])
        except ValueError:
            continue
        if pid > 0:
            held.setdefault(parts[5].lower(), set()).add(pid)
    return held


def _lock_key(st: os.stat_result) -> str:
    try:
        return f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
    except AttributeError:
        return f"00:00:{st.st_ino}"


def _holders(flocks: dict[str, set[int]], st: os.stat_result) -> set[int]:
    pids = flocks.get(_lock_key(st))
    if pids is not None:
        return pids
    tail = f":{st.st_ino}"
    found = [p for k, p in flocks.items() if k.endswith(tail)]
    return found[0] if len(found) == 1 else set()


def slot_lock_path(lane_id: str, instance: str, kind: str, slot: int) -> str:
    ensure_dirs()
    fname = f"slot-{safe_key(lane_id)}-{safe_key(instance)}-{safe_key(kind)}-{int(slot)}.lock"
    return str(lock_dir() / fname)


def probe_lock(path: str, flocks: dict[str, set[int]] | None = None) -> tuple[bool, dict[str, Any] | None, set[int]]:
    """Non-interfering probe: returns (is_busy, meta_if_busy, holder_pids)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return False, None, set()
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return False, None, set()
        pids: set[int] = set()
        busy = False
        if flocks is None:
            flocks = read_proc_flocks()
        if flocks is not None:
            pids = set(_holders(flocks, st))
            busy = bool(pids)
        else:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                fcntl.flock(fd, fcntl.LOCK_UN)
                busy = False
            except BlockingIOError:
                busy = True
            except OSError:
                busy = False
        if not busy:
            return False, None, set()
        try:
            raw = os.pread(fd, 8192, 0).decode("utf-8", errors="replace").strip()
            meta = json.loads(raw) if raw else None
            if not isinstance(meta, dict):
                meta = None
        except Exception:
            meta = None
        # Only trust metadata if the PID matches a real kernel holder (when /proc/locks is available)
        if meta and pids:
            mpid = meta.get("pid")
            if isinstance(mpid, int) and mpid not in pids:
                meta = None
        return True, meta, pids
    finally:
        os.close(fd)


def is_lock_busy(path: str, flocks: dict[str, set[int]] | None = None) -> bool:
    busy, _, _ = probe_lock(path, flocks=flocks)
    return busy


def instance_has_active_cwd(lock_paths: list[str], cwd: str | None, flocks: dict[str, set[int]] | None = None) -> bool:
    """Return True if any busy slot in `lock_paths` is executing a job for the same directory."""
    if not cwd:
        return False
    try:
        norm = os.path.realpath(cwd)
    except OSError:
        norm = cwd
    if flocks is None:
        flocks = read_proc_flocks()
    for path in lock_paths:
        busy, meta, _ = probe_lock(path, flocks=flocks)
        if not busy or not meta:
            continue
        other = meta.get("cwd")
        if isinstance(other, str) and other:
            try:
                if os.path.realpath(other) == norm:
                    return True
            except OSError:
                if other == cwd:
                    return True
    return False


class SlotLease:
    """Active slot lease holding one or more exclusive flock file descriptors."""

    def __init__(
        self,
        lane_id: str,
        instance: str,
        slot_num: int,
        is_browser: bool,
        fds: list[int],
        paths: list[str],
    ) -> None:
        self.lane_id = lane_id
        self.instance = instance
        self.slot_num = slot_num
        self.is_browser = is_browser
        self._fds = list(fds)
        self.paths = list(paths)
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        for fd in self._fds:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass
        self._fds.clear()

    def __enter__(self) -> SlotLease:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


def _try_acquire_fd(path: str) -> int | None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BlockingIOError:
        os.close(fd)
        return None
    except Exception:
        os.close(fd)
        raise


def _write_meta(
    fd: int,
    *,
    lane_id: str,
    provider: str,
    instance: str,
    kind: str,
    slot: int,
    cwd: str,
    cmd: str,
    exclusive: bool = False,
) -> None:
    meta = {
        "lane_id": lane_id,
        "provider": provider,
        "instance": instance,
        "kind": kind,
        "slot": slot,
        "pid": os.getpid(),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "started_epoch": round(time.time(), 1),
        "cwd": cwd,
        "cmd": (f"{EXCLUSIVE_TAG} " if exclusive else "") + redact(cmd, max_len=280),
    }
    payload = (json.dumps(meta) + "\n").encode("utf-8")
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, payload)


def try_acquire_slot(
    *,
    lane_id: str,
    provider: str,
    instance: str,
    is_browser: bool,
    job_slots: int = 2,
    browser_slots: int = 1,
    exclusive_browser: bool = True,
    cwd: str = "",
    cmd: str = "",
    prevent_same_cwd: bool = True,
) -> SlotLease | None:
    """Atomically acquire a free slot (or exclusive browser + all job slots) on an instance."""
    job_paths = [slot_lock_path(lane_id, instance, "job", i) for i in range(1, max(1, job_slots) + 1)]
    browser_paths = [slot_lock_path(lane_id, instance, "browser", i) for i in range(1, max(0, browser_slots) + 1)]

    if is_browser:
        if browser_slots <= 0:
            return None
        bpath = browser_paths[0]
        bfd = _try_acquire_fd(bpath)
        if bfd is None:
            return None
        fds = [bfd]
        paths = [bpath]
        if exclusive_browser:
            for idx, jp in enumerate(job_paths, start=1):
                jfd = _try_acquire_fd(jp)
                if jfd is None:
                    for held in fds:
                        try:
                            fcntl.flock(held, fcntl.LOCK_UN)
                        except OSError:
                            pass
                        os.close(held)
                    return None
                _write_meta(
                    jfd,
                    lane_id=lane_id,
                    provider=provider,
                    instance=instance,
                    kind="job",
                    slot=idx,
                    cwd=cwd,
                    cmd=cmd,
                    exclusive=True,
                )
                fds.append(jfd)
                paths.append(jp)
        _write_meta(
            bfd,
            lane_id=lane_id,
            provider=provider,
            instance=instance,
            kind="browser",
            slot=1,
            cwd=cwd,
            cmd=cmd,
            exclusive=False,
        )
        return SlotLease(lane_id, instance, 1, True, fds, paths)

    # Non-browser job slot
    if prevent_same_cwd and cwd and instance_has_active_cwd(job_paths + browser_paths, cwd):
        return None
    for idx, jp in enumerate(job_paths, start=1):
        jfd = _try_acquire_fd(jp)
        if jfd is not None:
            _write_meta(
                jfd,
                lane_id=lane_id,
                provider=provider,
                instance=instance,
                kind="job",
                slot=idx,
                cwd=cwd,
                cmd=cmd,
                exclusive=False,
            )
            return SlotLease(lane_id, instance, idx, False, [jfd], [jp])
    return None


def inspect_instance_slots(
    lane_id: str,
    instance: str,
    *,
    job_slots: int = 2,
    browser_slots: int = 1,
    flocks: dict[str, set[int]] | None = None,
) -> dict[str, Any]:
    """Return non-interfering status of all slots for a given lane instance."""
    if flocks is None:
        flocks = read_proc_flocks()
    active_jobs: list[dict[str, Any]] = []
    browser_busy = 0
    job_busy = 0

    for i in range(1, max(0, browser_slots) + 1):
        p = slot_lock_path(lane_id, instance, "browser", i)
        busy, meta, pids = probe_lock(p, flocks=flocks)
        if busy:
            browser_busy += 1
            entry = dict(meta or {})
            entry.setdefault("lane_id", lane_id)
            entry.setdefault("instance", instance)
            entry.setdefault("kind", "browser")
            entry.setdefault("slot", i)
            entry["slot_id"] = f"{lane_id}:{instance}:browser:{i}"
            entry["lock_path"] = p
            if pids and not entry.get("pid"):
                entry["pid"] = next(iter(pids))
            active_jobs.append(entry)

    for i in range(1, max(1, job_slots) + 1):
        p = slot_lock_path(lane_id, instance, "job", i)
        busy, meta, pids = probe_lock(p, flocks=flocks)
        if busy:
            job_busy += 1
            # Skip duplicate exclusive-browser placeholders in active job list
            cmd_txt = str((meta or {}).get("cmd") or "")
            if cmd_txt.startswith(EXCLUSIVE_TAG):
                continue
            entry = dict(meta or {})
            entry.setdefault("lane_id", lane_id)
            entry.setdefault("instance", instance)
            entry.setdefault("kind", "job")
            entry.setdefault("slot", i)
            entry["slot_id"] = f"{lane_id}:{instance}:job:{i}"
            entry["lock_path"] = p
            if pids and not entry.get("pid"):
                entry["pid"] = next(iter(pids))
            active_jobs.append(entry)

    return {
        "instance": instance,
        "browser_busy": browser_busy,
        "browser_total": max(0, browser_slots),
        "job_busy": job_busy,
        "job_total": max(1, job_slots),
        "any_busy": (browser_busy > 0 or job_busy > 0),
        "jobs": active_jobs,
    }


def kill_slot_job(slot_id: str) -> tuple[bool, str]:
    """Safely terminate the runner holding `lane_id:instance:kind:slot` after verifying PID ownership."""
    parts = slot_id.split(":")
    if len(parts) != 4:
        return False, "invalid slot_id format"
    lane_id, instance, kind, slot_str = parts
    try:
        slot = int(slot_str)
    except ValueError:
        return False, "invalid slot number"
    if kind not in ("job", "browser") or slot < 1 or slot > 64:
        return False, "invalid slot spec"
    path = slot_lock_path(lane_id, instance, kind, slot)
    busy, meta, pids = probe_lock(path)
    if not busy:
        return False, "slot is already free"
    pid = meta.get("pid") if isinstance(meta, dict) else None
    if not isinstance(pid, int) or pid <= 1 or pid == os.getpid():
        return False, "cannot verify owning process PID"
    if pids and pid not in pids:
        return False, "lock holder PID mismatch"
    try:
        os.kill(pid, signal.SIGTERM)
        return True, f"sent SIGTERM to PID {pid}"
    except ProcessLookupError:
        return False, f"PID {pid} already exited"
    except PermissionError:
        return False, f"permission denied signalling PID {pid}"


@contextlib.contextmanager
def lifecycle_lock(key: str, timeout: float = 180.0) -> Iterator[bool]:
    """Exclusive flock serializing start/resume and idle-pause/stop on one cloud VM/sandbox."""
    ensure_dirs()
    path = str(lock_dir() / f"lifecycle-{safe_key(key)}.lock")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    acquired = False
    deadline = time.monotonic() + max(0.0, timeout)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.2)
        yield acquired
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            os.close(fd)
        except OSError:
            pass
