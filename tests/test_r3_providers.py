"""Round-3 unit tests for provider breakers, hydration fallback, idle-safe pause/prune, pull resilience, and LocalProvider."""
from __future__ import annotations

import base64
import enum
import inspect
import json
import os
import pathlib
import subprocess
import sys
import tarfile
import threading
import time
import types
from typing import Any

import pytest

from boxlane import health, ledger, paths, security, slots, sync
from boxlane.health import EXIT_INFRA_UNAVAILABLE, EXIT_SLOT_BUSY
from boxlane.providers import modal as modal_provider_mod
from boxlane.providers.base import ProviderDriver, RunRequest
from boxlane.providers.codespaces import CodespacesProvider
from boxlane.providers.daytona import DaytonaProvider
from boxlane.providers.e2b import E2BProvider
from boxlane.providers.freestyle import FreestyleProvider
from boxlane.providers.instabox import InstaBoxProvider
from boxlane.providers.local import WORKER_CAP_ENV, LocalProvider
from boxlane.providers.modal import MODAL_APP_TEMPLATE, ModalProvider
from boxlane.providers.simular import SimularBoxProvider
from boxlane.providers.ssh import SSHProvider


def _read_usage_rows(provider: str) -> list[dict[str, Any]]:
    ufile = paths.usage_log_path(provider)
    if not ufile.is_file():
        return []
    return [json.loads(line) for line in ufile.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# 1. Modal per-profile circuit breakers, hydrate fallback & cache_vol.commit
# ---------------------------------------------------------------------------


def test_modal_per_profile_circuit_breaker_isolation(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    fake_home = pathlib.Path(os.environ["HOME"])
    (fake_home / ".modal.toml").write_text(
        '[work]\ntoken_id = "ak-work"\ntoken_secret = "as-work"\nactive = true\n\n'
        '[personal]\ntoken_id = "ak-pers"\ntoken_secret = "as-pers"\n',
        encoding="utf-8",
    )

    drv = ModalProvider()
    lane = {"id": "modal-multi", "provider": "modal", "app_name": "boxlane-offload"}
    proj = tmp_path / "modal-proj"
    proj.mkdir()
    (proj / "app.py").write_text("print(1)\n", encoding="utf-8")

    class FakeClient:
        @classmethod
        def from_env(cls) -> "FakeClient":
            return cls()

    class FakeFn:
        def __init__(self, fail: bool) -> None:
            self._fail = fail

        def hydrate(self, client: Any = None) -> None:
            if self._fail:
                raise RuntimeError("401 Unauthorized on work profile")

        def remote_gen(self, tar_bytes: bytes, slug: str, script: str, pull_specs: Any, timeout: int):
            yield ("out", b"ok\n")
            yield ("done", {"rc": 0, "artifacts": None})

    fail_flag = {"fail": True}
    fake_modal = types.ModuleType("modal")
    fake_modal.Client = FakeClient  # type: ignore[attr-defined]
    fake_modal.Function = types.SimpleNamespace(from_name=lambda app, name: FakeFn(fail_flag["fail"]))  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "modal", fake_modal)

    # Infra failure on profile 'work' trips ONLY modal:modal-multi:work (not lane-wide, not 'personal')
    res_fail = drv.run(lane, RunRequest(cmd="pytest", workdir=proj, capture_output=True), instance="work")
    assert res_fail.rc == EXIT_INFRA_UNAVAILABLE
    assert res_fail.infra_error is True
    assert health.check("modal:modal-multi:work")[0] is False
    assert health.check("modal:modal-multi:personal")[0] is True
    assert health.check("modal:modal-multi")[0] is True

    # check_ready skips tripped 'work' and selects healthy sibling 'personal'
    ok, reason, inst = drv.check_ready(lane)
    assert ok is True
    assert reason == "ready"
    assert inst == "personal"

    # Running on healthy sibling 'personal' succeeds and leaves 'work' tripped
    fail_flag["fail"] = False
    res_ok = drv.run(lane, RunRequest(cmd="pytest", workdir=proj, capture_output=True), instance="personal")
    assert res_ok.rc == 0
    assert res_ok.infra_error is False
    assert health.check("modal:modal-multi:personal")[0] is True
    assert health.check("modal:modal-multi:work")[0] is False

    # Tripping 'personal' too causes check_ready to fail and surface the tripped reason
    health.record("modal:modal-multi:personal", False, "personal quota exhausted")
    ok_all, reason_all, inst_all = drv.check_ready(lane)
    assert ok_all is False
    assert inst_all is None
    assert "personal quota exhausted" in reason_all

    # Legacy lane-wide breaker modal:<lane_id> is still respected when explicitly set
    health.reset("modal:modal-multi:work")
    health.reset("modal:modal-multi:personal")
    health.record("modal:modal-multi", False, "lane maintenance")
    ok_lane, reason_lane, inst_lane = drv.check_ready(lane)
    assert ok_lane is False
    assert inst_lane is None
    assert "lane maintenance" in reason_lane


def test_modal_hydrate_fallback_applies_env_under_lock(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    fake_home = pathlib.Path(os.environ["HOME"])
    (fake_home / ".modal.toml").write_text(
        '[work]\ntoken_id = "ak-work"\ntoken_secret = "as-work"\nactive = true\n\n'
        '[personal]\ntoken_id = "ak-pers"\ntoken_secret = "as-pers"\n',
        encoding="utf-8",
    )

    drv = ModalProvider()
    lane_cred = {"id": "modal-fb-cred", "provider": "modal", "app_name": "boxlane-offload"}
    lane_toml = {"id": "modal-fb-toml", "provider": "modal", "app_name": "boxlane-offload"}
    security.save_credentials("modal-modal-fb-cred", {"token_id": "ak-fb", "token_secret": "as-fb"})

    proj = tmp_path / "modal-fb"
    proj.mkdir()
    (proj / "a.py").write_text("print(1)\n", encoding="utf-8")

    monkeypatch.setenv("MODAL_PROFILE", "stale-ambient")

    class FakeClient:
        @classmethod
        def from_credentials(cls, tok_id: str, tok_sec: str) -> "FakeClient":
            return cls()

        @classmethod
        def from_env(cls) -> "FakeClient":
            return cls()

    observed: list[dict[str, Any]] = []

    # Case 1: fn.hydrate raises TypeError (unsupported `client=` kwarg)
    class FakeFnTypeErrorHydrate:
        def hydrate(self) -> None:  # intentionally rejects `client=` kwarg
            pass

        def remote_gen(self, tar_bytes: bytes, slug: str, script: str, pull_specs: Any, timeout: int):
            observed.append({
                "locked": modal_provider_mod._MODAL_ENV_LOCK.locked(),
                "MODAL_PROFILE": os.environ.get("MODAL_PROFILE"),
                "MODAL_TOKEN_ID": os.environ.get("MODAL_TOKEN_ID"),
                "MODAL_TOKEN_SECRET": os.environ.get("MODAL_TOKEN_SECRET"),
            })
            yield ("out", b"typeerr-ok\n")
            yield ("done", {"rc": 0, "artifacts": None})

    fake_modal = types.ModuleType("modal")
    fake_modal.Client = FakeClient  # type: ignore[attr-defined]
    fake_modal.Function = types.SimpleNamespace(from_name=lambda app, name: FakeFnTypeErrorHydrate())  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "modal", fake_modal)

    res1 = drv.run(lane_cred, RunRequest(cmd="pytest", workdir=proj, capture_output=True))
    assert res1.rc == 0
    assert res1.stdout == "typeerr-ok\n"
    assert len(observed) == 1
    assert observed[0]["locked"] is True
    assert observed[0]["MODAL_PROFILE"] is None
    assert observed[0]["MODAL_TOKEN_ID"] == "ak-fb"
    assert observed[0]["MODAL_TOKEN_SECRET"] == "as-fb"
    assert os.environ.get("MODAL_PROFILE") == "stale-ambient"

    # Case 2: fn lacks `hydrate` attribute altogether (toml profile)
    observed.clear()

    class FakeFnNoHydrate:
        def remote_gen(self, tar_bytes: bytes, slug: str, script: str, pull_specs: Any, timeout: int):
            observed.append({
                "locked": modal_provider_mod._MODAL_ENV_LOCK.locked(),
                "MODAL_PROFILE": os.environ.get("MODAL_PROFILE"),
                "MODAL_TOKEN_ID": os.environ.get("MODAL_TOKEN_ID"),
                "MODAL_TOKEN_SECRET": os.environ.get("MODAL_TOKEN_SECRET"),
            })
            yield ("out", b"nohydrate-ok\n")
            yield ("done", {"rc": 0, "artifacts": None})

    fake_modal.Function = types.SimpleNamespace(from_name=lambda app, name: FakeFnNoHydrate())  # type: ignore[attr-defined]
    res2 = drv.run(lane_toml, RunRequest(cmd="pytest", workdir=proj, capture_output=True), instance="personal")
    assert res2.rc == 0
    assert res2.stdout == "nohydrate-ok\n"
    assert len(observed) == 1
    assert observed[0]["locked"] is True
    assert observed[0]["MODAL_PROFILE"] == "personal"
    assert observed[0]["MODAL_TOKEN_ID"] is None
    assert observed[0]["MODAL_TOKEN_SECRET"] is None
    assert os.environ.get("MODAL_PROFILE") == "stale-ambient"


def test_modal_app_template_cache_vol_commit_guarded_and_skipped_on_timeout(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    rendered = MODAL_APP_TEMPLATE.format(app_name="test-app", volume_name="test-vol")
    commit_state = {"calls": 0, "raise": True}

    class _StubImage:
        def apt_install(self, *a: Any, **kw: Any) -> "_StubImage":
            return self

        def pip_install(self, *a: Any, **kw: Any) -> "_StubImage":
            return self

        def run_commands(self, *a: Any, **kw: Any) -> "_StubImage":
            return self

        def env(self, *a: Any, **kw: Any) -> "_StubImage":
            return self

    class _StubApp:
        def __init__(self, _name: str):
            pass

        def function(self, **kw: Any):
            return lambda fn: fn

    class _StubVol:
        def commit(self) -> None:
            commit_state["calls"] += 1
            if commit_state["raise"]:
                raise RuntimeError("transient modal volume commit failure")

    stub_modal = types.ModuleType("modal")
    stub_modal.App = _StubApp  # type: ignore[attr-defined]
    stub_modal.Volume = types.SimpleNamespace(from_name=lambda *a, **kw: _StubVol())  # type: ignore[attr-defined]
    stub_modal.Image = types.SimpleNamespace(debian_slim=lambda **kw: _StubImage())  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "modal", stub_modal)

    ns: dict[str, Any] = {}
    exec(compile(rendered, "<modal_app_template>", "exec"), ns)
    ns["CACHE_ROOT"] = str(tmp_path / "modal-cache")

    # 1. On rc == 0, cache_vol.commit() error is swallowed and ("done", rc=0) is still yielded
    events_ok = list(ns["run_job"](b"", "commit-err", "echo hello\n", None, 10))
    done_ok = [p for k, p in events_ok if k == "done"]
    assert len(done_ok) == 1 and done_ok[0]["rc"] == 0
    assert commit_state["calls"] == 1

    # 2. On rc == 124 (watchdog timeout), cache_vol.commit() is NOT called
    commit_state["calls"] = 0
    commit_state["raise"] = False
    real_timer = threading.Timer

    class _FastTimer:
        def __init__(self, _interval: float, fn: Any):
            self._inner = real_timer(0.15, fn)
            self.daemon = True

        def start(self) -> None:
            self._inner.daemon = self.daemon
            self._inner.start()

        def cancel(self) -> None:
            self._inner.cancel()

    ns["threading"] = types.SimpleNamespace(Event=threading.Event, Timer=_FastTimer)
    events_to = list(ns["run_job"](b"", "commit-to", "sleep 30\n", None, 10))
    done_to = [p for k, p in events_to if k == "done"]
    assert len(done_to) == 1 and done_to[0]["rc"] == 124
    assert commit_state["calls"] == 0


# ---------------------------------------------------------------------------
# 2. Freestyle & Daytona prune() idle-safety
# ---------------------------------------------------------------------------


def test_freestyle_prune_all_vms_and_always_pauses_idle(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("boxlane.providers.freestyle._freestyle_bin", lambda: "/usr/local/bin/freestyle")
    lane = {"id": "fs-prune", "provider": "freestyle", "vms": ["vm-1", "vm-2"], "job_slots": 2, "browser_slots": 1}
    security.save_credentials("freestyle-fs-prune", {"api_key": "fs_key"})
    drv = FreestyleProvider()

    exec_vms: list[str] = []
    paused_vms: list[str] = []
    mode: dict[str, str] = {}

    def fake_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[1:3] == ["vm", "exec"]:
            vm = cmd[3]
            exec_vms.append(vm)
            if mode.get(vm) == "nonzero":
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="disk busy")
            if mode.get(vm) == "raise":
                raise RuntimeError("exec exploded")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[1:3] == ["vm", "pause"]:
            paused_vms.append(cmd[3])
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    # 1. Default instance=None prunes ALL configured VMs and pauses every idle VM
    ok, msg = drv.prune(lane, prune_all=True)
    assert ok is True
    assert exec_vms == ["vm-1", "vm-2"]
    assert paused_vms == ["vm-1", "vm-2"]
    assert "vm-1" in msg and "vm-2" in msg

    # 2. Non-zero exit on vm-1 and exception on vm-2 STILL call _pause_if_idle for both
    exec_vms.clear()
    paused_vms.clear()
    mode["vm-1"] = "nonzero"
    mode["vm-2"] = "raise"
    ok_err, msg_err = drv.prune(lane)
    assert ok_err is False
    assert "disk busy" in msg_err and "exec exploded" in msg_err
    assert exec_vms == ["vm-1", "vm-2"]
    assert paused_vms == ["vm-1", "vm-2"]

    # 3. Active slot lease on vm-1 prevents _pause_if_idle from pausing vm-1, while idle vm-2 is paused
    exec_vms.clear()
    paused_vms.clear()
    mode.clear()
    lease = slots.try_acquire_slot(
        lane_id="fs-prune",
        provider="freestyle",
        instance="vm-1",
        is_browser=False,
        job_slots=2,
        browser_slots=1,
        cwd=str(tmp_path),
        cmd="pytest",
    )
    assert lease is not None
    try:
        ok_mix, _ = drv.prune(lane)
        assert ok_mix is True
        assert exec_vms == ["vm-1", "vm-2"]
        assert paused_vms == ["vm-2"]
    finally:
        lease.release()


def test_daytona_prune_skips_stop_when_slot_busy(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    lane = {"id": "dt-prune", "provider": "daytona", "sandbox": "dt-1", "job_slots": 2, "browser_slots": 1}
    security.save_credentials("daytona-dt-prune", {"api_key": "dtn_key"})

    class SandboxState(enum.Enum):
        STARTED = "started"
        STOPPED = "stopped"

    starts = 0
    stops = 0

    class FakeSB:
        name = "dt-1"

        def __init__(self) -> None:
            self.state = SandboxState.STOPPED
            self.process = types.SimpleNamespace(exec=lambda cmd, timeout=60: types.SimpleNamespace(exit_code=0, result=""))

    class FakeAPI:
        def list(self) -> list[Any]:
            return [FakeSB()]

        def start(self, sb: Any, timeout: int = 60) -> None:
            nonlocal starts
            starts += 1
            sb.state = SandboxState.STARTED

        def stop(self, sb: Any, timeout: int = 45) -> None:
            nonlocal stops
            stops += 1
            sb.state = SandboxState.STOPPED

    fake_daytona = types.ModuleType("daytona")
    fake_daytona.Daytona = lambda cfg: types.SimpleNamespace(v0=FakeAPI())  # type: ignore[attr-defined]
    fake_daytona.DaytonaConfig = lambda api_key="": types.SimpleNamespace(api_key=api_key)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "daytona", fake_daytona)

    drv = DaytonaProvider()

    # Active slot held -> prune must NOT stop sandbox in finally:
    lease = slots.try_acquire_slot(
        lane_id="dt-prune",
        provider="daytona",
        instance="dt-1",
        is_browser=False,
        job_slots=2,
        browser_slots=1,
        cwd=str(tmp_path),
        cmd="pytest",
    )
    assert lease is not None
    try:
        ok_busy, _ = drv.prune(lane, prune_all=False)
        assert ok_busy is True
        assert starts == 1
        assert stops == 0
    finally:
        lease.release()

    # Once idle -> prune re-stops previously stopped sandbox cleanly
    ok_idle, _ = drv.prune(lane, prune_all=False)
    assert ok_idle is True
    assert starts == 2
    assert stops == 1


# ---------------------------------------------------------------------------
# 3. Idle-safe pause(..., only_idle=True) across all 5 pausable drivers
# ---------------------------------------------------------------------------


def test_pause_only_idle_signature_and_skips_busy_across_five_drivers(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # Verify base ProviderDriver.pause accepts only_idle
    assert "only_idle" in inspect.signature(ProviderDriver.pause).parameters

    # --- 1. Freestyle ---
    monkeypatch.setattr("boxlane.providers.freestyle._freestyle_bin", lambda: "/usr/local/bin/freestyle")
    fs_lane = {"id": "fs-idle", "provider": "freestyle", "vms": ["vm-1", "vm-2"], "job_slots": 2, "browser_slots": 1}
    security.save_credentials("freestyle-fs-idle", {"api_key": "fs_key"})
    fs_paused: list[str] = []

    def fake_fs_pause(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[1:3] == ["vm", "pause"]:
            fs_paused.append(cmd[3])
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_fs_pause)
    fs_drv = FreestyleProvider()

    lease_fs1 = slots.try_acquire_slot(
        lane_id="fs-idle", provider="freestyle", instance="vm-1", is_browser=False, job_slots=2, browser_slots=1, cwd=str(tmp_path), cmd="test",
    )
    assert lease_fs1 is not None
    try:
        # Targeting only busy vm-1 -> skipped, vm pause NOT called
        ok_one, msg_one = fs_drv.pause(fs_lane, instance="vm-1", only_idle=True)
        assert ok_one is False and "Skipped busy" in msg_one
        assert fs_paused == []

        # Targeting whole lane -> skips busy vm-1, pauses idle vm-2
        ok_mix, msg_mix = fs_drv.pause(fs_lane, only_idle=True)
        assert ok_mix is True and "vm-2" in msg_mix and "vm-1" in msg_mix
        assert fs_paused == ["vm-2"]
    finally:
        lease_fs1.release()

    # Once released -> vm-1 is paused
    fs_paused.clear()
    ok_free, _ = fs_drv.pause(fs_lane, instance="vm-1", only_idle=True)
    assert ok_free is True
    assert fs_paused == ["vm-1"]

    # --- 2. E2B ---
    e2b_lane = {"id": "e2b-idle", "provider": "e2b", "sandboxes": ["sb-1", "sb-2"], "job_slots": 2, "browser_slots": 1}
    security.save_credentials("e2b-e2b-idle", {"api_key": "e2b_key"})
    e2b_paused: list[str] = []

    class FakeE2BSandbox:
        def __init__(self, sid: str) -> None:
            self.sandbox_id = sid

        def beta_pause(self) -> None:
            e2b_paused.append(self.sandbox_id)

        @classmethod
        def list(cls, **kw: Any) -> list[Any]:
            return [
                types.SimpleNamespace(sandbox_id="sid-1", metadata={"boxlane_name": "sb-1"}, state="running"),
                types.SimpleNamespace(sandbox_id="sid-2", metadata={"boxlane_name": "sb-2"}, state="running"),
            ]

        @classmethod
        def connect(cls, sid: str, **kw: Any) -> "FakeE2BSandbox":
            return cls(sid)

    fake_e2b = types.ModuleType("e2b")
    fake_e2b.Sandbox = FakeE2BSandbox  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "e2b", fake_e2b)
    e2b_drv = E2BProvider()

    lease_e2b1 = slots.try_acquire_slot(
        lane_id="e2b-idle", provider="e2b", instance="sb-1", is_browser=True, job_slots=2, browser_slots=1, cwd=str(tmp_path), cmd="pw",
    )
    assert lease_e2b1 is not None
    try:
        ok_eb_busy, msg_eb_busy = e2b_drv.pause(e2b_lane, instance="sb-1", only_idle=True)
        assert ok_eb_busy is False and "Skipped busy" in msg_eb_busy
        assert e2b_paused == []

        ok_eb_mix, msg_eb_mix = e2b_drv.pause(e2b_lane, only_idle=True)
        assert ok_eb_mix is True and "sb-2" in msg_eb_mix and "sb-1" in msg_eb_mix
        assert e2b_paused == ["sid-2"]
    finally:
        lease_e2b1.release()

    e2b_paused.clear()
    ok_eb_free, _ = e2b_drv.pause(e2b_lane, instance="sb-1", only_idle=True)
    assert ok_eb_free is True
    assert e2b_paused == ["sid-1"]

    # --- 3. Daytona ---
    dt_lane = {"id": "dt-idle", "provider": "daytona", "sandbox": "dt-1", "job_slots": 2, "browser_slots": 1}
    security.save_credentials("daytona-dt-idle", {"api_key": "dtn_key"})
    dt_stopped: list[str] = []

    class FakeDTAPI:
        def list(self) -> list[Any]:
            return [types.SimpleNamespace(name="dt-1", state="started")]

        def stop(self, sb: Any, timeout: int = 60) -> None:
            dt_stopped.append(sb.name)

    fake_dt = types.ModuleType("daytona")
    fake_dt.Daytona = lambda cfg: types.SimpleNamespace(v0=FakeDTAPI())  # type: ignore[attr-defined]
    fake_dt.DaytonaConfig = lambda api_key="": types.SimpleNamespace(api_key=api_key)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "daytona", fake_dt)
    dt_drv = DaytonaProvider()

    lease_dt = slots.try_acquire_slot(
        lane_id="dt-idle", provider="daytona", instance="dt-1", is_browser=False, job_slots=2, browser_slots=1, cwd=str(tmp_path), cmd="test",
    )
    assert lease_dt is not None
    try:
        ok_dt_busy, msg_dt_busy = dt_drv.pause(dt_lane, only_idle=True)
        assert ok_dt_busy is False and "Skipped busy" in msg_dt_busy
        assert dt_stopped == []
    finally:
        lease_dt.release()

    ok_dt_free, _ = dt_drv.pause(dt_lane, only_idle=True)
    assert ok_dt_free is True
    assert dt_stopped == ["dt-1"]

    # --- 4. Simular ---
    sim_lane = {"id": "sim-idle", "provider": "simular", "box": "main", "job_slots": 2, "browser_slots": 1}
    security.save_credentials("simular-sim-idle", {"api_key": "sbx_key"})
    sim_hibernated: list[str] = []

    def fake_sim_mcp(api_key: str, tool_name: str, arguments: dict[str, Any], timeout: int = 30) -> tuple[bool, Any]:
        if tool_name == "box_hibernate":
            sim_hibernated.append(arguments["box"])
        return True, {"ok": True}

    monkeypatch.setattr("boxlane.providers.simular._mcp_call", fake_sim_mcp)
    sim_drv = SimularBoxProvider()

    lease_sim = slots.try_acquire_slot(
        lane_id="sim-idle", provider="simular", instance="main", is_browser=False, job_slots=2, browser_slots=1, cwd=str(tmp_path), cmd="test",
    )
    assert lease_sim is not None
    try:
        ok_sim_busy, msg_sim_busy = sim_drv.pause(sim_lane, only_idle=True)
        assert ok_sim_busy is False and "Skipped busy" in msg_sim_busy
        assert sim_hibernated == []
    finally:
        lease_sim.release()

    ok_sim_free, _ = sim_drv.pause(sim_lane, only_idle=True)
    assert ok_sim_free is True
    assert sim_hibernated == ["main"]

    # --- 5. Codespaces ---
    monkeypatch.setattr("boxlane.providers.codespaces._gh_bin", lambda: "/usr/bin/gh")
    cs_lane = {"id": "cs-idle", "provider": "codespaces", "repo": "org/dev", "job_slots": 2, "browser_slots": 1}
    cs_deletes: list[list[str]] = []

    def fake_gh_del(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        cs_deletes.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_gh_del)
    cs_drv = CodespacesProvider()

    lease_cs = slots.try_acquire_slot(
        lane_id="cs-idle", provider="codespaces", instance="org/dev", is_browser=False, job_slots=2, browser_slots=1, cwd=str(tmp_path), cmd="test",
    )
    assert lease_cs is not None
    try:
        ok_cs_busy, msg_cs_busy = cs_drv.pause(cs_lane, only_idle=True)
        assert ok_cs_busy is False and "Skipped busy Codespace" in msg_cs_busy
        assert cs_deletes == []
    finally:
        lease_cs.release()

    ok_cs_free, _ = cs_drv.pause(cs_lane, only_idle=True)
    assert ok_cs_free is True
    assert len(cs_deletes) == 1 and cs_deletes[0][1:3] == ["cs", "delete"]


# ---------------------------------------------------------------------------
# 4. Artifact --pull timeout & corrupt-tar resilience across 6 drivers
# ---------------------------------------------------------------------------


def test_pull_resilience_across_six_drivers(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    proj = tmp_path / "pull-proj"
    proj.mkdir()
    (proj / "app.py").write_text("print(1)\n", encoding="utf-8")
    corrupt_tar = b"not-a-valid-gzip-archive"
    corrupt_b64 = base64.b64encode(corrupt_tar).decode("ascii")

    # --- 1. Freestyle (pull timeout + corrupt tar) ---
    monkeypatch.setattr("boxlane.providers.freestyle._freestyle_bin", lambda: "/usr/local/bin/freestyle")
    fs_lane = {"id": "fs-pull", "provider": "freestyle", "vms": ["vm-1"], "max_timeout_sec": 1200}
    security.save_credentials("freestyle-fs-pull", {"api_key": "fs_key"})
    fs_drv = FreestyleProvider()

    for pull_mode in ("timeout", "corrupt"):
        def fake_fs(cmd: list[str], _mode: str = pull_mode, **kw: Any) -> subprocess.CompletedProcess[str]:
            if cmd[1:3] == ["vm", "exec"] and "pull_0" in cmd[-1]:
                if _mode == "timeout":
                    raise subprocess.TimeoutExpired(cmd=cmd, timeout=140)
                return subprocess.CompletedProcess(cmd, 0, stdout=corrupt_b64, stderr="")
            if cmd[1:3] == ["vm", "exec"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="fs-ok\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(subprocess, "run", fake_fs)
        res = fs_drv.run(
            fs_lane,
            RunRequest(cmd="echo ok", workdir=proj, no_sync=True, pull_specs=["out.txt:pulled.txt"], capture_output=True),
            instance="vm-1",
        )
        assert res.rc == 0, pull_mode
        assert res.infra_error is False, pull_mode
        assert res.stdout == "fs-ok\n"
        assert health.check("freestyle:fs-pull:vm-1")[0] is True
        if pull_mode == "timeout":
            assert "artifact pull failed" in res.reason
            assert "artifact pull failed" in res.stderr
    assert len(_read_usage_rows("freestyle")) == 2

    # --- 2. Codespaces (pull timeout + corrupt tar) ---
    monkeypatch.setattr("boxlane.providers.codespaces._gh_bin", lambda: "/usr/bin/gh")
    cs_lane = {"id": "cs-pull", "provider": "codespaces", "repo": "org/dev", "machine": "standardLinux32gb"}
    cs_drv = CodespacesProvider()

    for pull_mode in ("timeout", "corrupt"):
        def fake_cs(cmd: list[str], _mode: str = pull_mode, **kw: Any) -> subprocess.CompletedProcess[Any]:
            if cmd[1:3] == ["cs", "list"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps([{"name": "cs-1", "state": "Available"}]), stderr="")
            if "pull_0" in cmd[-1]:
                if _mode == "timeout":
                    raise subprocess.TimeoutExpired(cmd=cmd, timeout=140)
                return subprocess.CompletedProcess(cmd, 0, stdout=corrupt_tar, stderr=b"")
            return subprocess.CompletedProcess(cmd, 0, stdout=b"cs-ok\n", stderr=b"")

        monkeypatch.setattr(subprocess, "run", fake_cs)
        res = cs_drv.run(
            cs_lane,
            RunRequest(cmd="echo ok", workdir=proj, no_sync=True, pull_specs=["out.txt:pulled.txt"], capture_output=True),
        )
        assert res.rc == 0, pull_mode
        assert res.infra_error is False, pull_mode
        assert res.stdout == "cs-ok\n"
        assert health.check("codespaces:cs-pull")[0] is True
        if pull_mode == "timeout":
            assert "artifact pull failed" in res.reason
            assert "artifact pull failed" in res.stderr
    assert len(_read_usage_rows("codespaces")) == 2

    # --- 3. InstaBox (pull timeout + corrupt tar) ---
    monkeypatch.setattr("boxlane.providers.instabox._instabox_bin", lambda: "/usr/bin/instabox")
    ib_lane = {"id": "ib-pull", "provider": "instabox", "box": "worker-1"}
    ib_drv = InstaBoxProvider()

    for pull_mode in ("timeout", "corrupt"):
        def fake_ib(cmd: list[str], _mode: str = pull_mode, **kw: Any) -> subprocess.CompletedProcess[Any]:
            if "pull_0" in cmd[-1]:
                if _mode == "timeout":
                    raise subprocess.TimeoutExpired(cmd=cmd, timeout=140)
                return subprocess.CompletedProcess(cmd, 0, stdout=corrupt_b64, stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout=b"ib-ok\n", stderr=b"")

        monkeypatch.setattr(subprocess, "run", fake_ib)
        res = ib_drv.run(
            ib_lane,
            RunRequest(cmd="echo ok", workdir=proj, no_sync=True, pull_specs=["out.txt:pulled.txt"], capture_output=True),
            instance="worker-1",
        )
        assert res.rc == 0, pull_mode
        assert res.infra_error is False, pull_mode
        assert res.stdout == "ib-ok\n"
        assert health.check("instabox:ib-pull:worker-1")[0] is True
        if pull_mode == "timeout":
            assert "artifact pull failed" in res.reason
            assert "artifact pull failed" in res.stderr

    # --- 4. SSH (pull timeout + corrupt tar) ---
    ssh_lane = {"id": "ssh-pull", "provider": "ssh", "host": "10.0.0.7", "user": "ubuntu"}
    ssh_drv = SSHProvider()

    for pull_mode in ("timeout", "corrupt"):
        def fake_ssh(cmd: list[str], _mode: str = pull_mode, **kw: Any) -> subprocess.CompletedProcess[Any]:
            if "pull_0" in cmd[-1]:
                if _mode == "timeout":
                    raise subprocess.TimeoutExpired(cmd=cmd, timeout=120)
                return subprocess.CompletedProcess(cmd, 0, stdout=corrupt_tar, stderr=b"")
            return subprocess.CompletedProcess(cmd, 0, stdout=b"ssh-ok\n", stderr=b"")

        monkeypatch.setattr(subprocess, "run", fake_ssh)
        res = ssh_drv.run(
            ssh_lane,
            RunRequest(cmd="echo ok", workdir=proj, no_sync=True, pull_specs=["out.txt:pulled.txt"], capture_output=True),
        )
        assert res.rc == 0, pull_mode
        assert res.infra_error is False, pull_mode
        assert res.stdout == "ssh-ok\n"
        assert health.check("ssh:ssh-pull")[0] is True
        if pull_mode == "timeout":
            assert "artifact pull failed" in res.reason
            assert "artifact pull failed" in res.stderr

    # --- 5. Simular (MCP pull timeout + corrupt tar) ---
    sim_lane = {"id": "sim-pull", "provider": "simular", "box": "main", "credits_per_hour": 200.0}
    security.save_credentials("simular-sim-pull", {"api_key": "sbx_key"})
    sim_drv = SimularBoxProvider()

    for pull_mode in ("timeout", "corrupt"):
        def fake_sim(api_key: str, tool_name: str, arguments: dict[str, Any], timeout: int = 120, _mode: str = pull_mode) -> tuple[bool, Any]:
            if tool_name in ("box_ensure", "box_hibernate"):
                return True, {"ok": True}
            cmd = arguments["command"]
            if "pull_0" in cmd:
                if _mode == "timeout":
                    raise TimeoutError("mcp pull timed out")
                return True, {"content": [{"text": corrupt_b64}]}
            return True, {"content": [{"text": "sim-ok\n__BOXLANE_RC__=0\n"}]}

        monkeypatch.setattr("boxlane.providers.simular._mcp_call", fake_sim)
        res = sim_drv.run(
            sim_lane,
            RunRequest(cmd="echo ok", workdir=proj, no_sync=True, pull_specs=["out.txt:pulled.txt"], capture_output=True),
            instance="main",
        )
        assert res.rc == 0, pull_mode
        assert res.infra_error is False, pull_mode
        assert "sim-ok" in res.stdout
        assert health.check("simular:sim-pull:main")[0] is True
        if pull_mode == "timeout":
            assert "artifact pull failed" in res.reason
            assert "artifact pull failed" in res.stderr
    assert len(_read_usage_rows("simular")) == 2

    # --- 6. Modal (corrupt artifacts tar + unpack exception) ---
    modal_lane = {"id": "modal-pull", "provider": "modal", "app_name": "boxlane-offload"}
    security.save_credentials("modal-modal-pull", {"token_id": "ak-p", "token_secret": "as-p"})
    modal_drv = ModalProvider()

    class FakeModalClient:
        @classmethod
        def from_credentials(cls, tok_id: str, tok_sec: str) -> "FakeModalClient":
            return cls()

    class FakeModalFn:
        def hydrate(self, client: Any = None) -> None:
            pass

        def remote_gen(self, tar_bytes: bytes, slug: str, script: str, pull_specs: Any, timeout: int):
            yield ("out", b"modal-ok\n")
            yield ("done", {"rc": 0, "artifacts": corrupt_tar})

    fake_modal = types.ModuleType("modal")
    fake_modal.Client = FakeModalClient  # type: ignore[attr-defined]
    fake_modal.Function = types.SimpleNamespace(from_name=lambda app, name: FakeModalFn())  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "modal", fake_modal)

    # First with raw corrupt bytes
    res_m1 = modal_drv.run(
        modal_lane,
        RunRequest(cmd="echo ok", workdir=proj, no_sync=True, pull_specs=["out.txt:pulled.txt"], capture_output=True),
        instance="default",
    )
    assert res_m1.rc == 0
    assert res_m1.infra_error is False
    assert res_m1.stdout == "modal-ok\n"
    assert health.check("modal:modal-pull:default")[0] is True

    # Also verify driver catches explicit TarError from unpack_pull_tar even if sync changes later
    def _boom_unpack(*a: Any, **kw: Any) -> int:
        raise tarfile.ReadError("corrupt pull tar")

    monkeypatch.setattr(sync, "unpack_pull_tar", _boom_unpack)
    res_m2 = modal_drv.run(
        modal_lane,
        RunRequest(cmd="echo ok", workdir=proj, no_sync=True, pull_specs=["out.txt:pulled.txt"], capture_output=True),
        instance="default",
    )
    assert res_m2.rc == 0
    assert res_m2.infra_error is False
    assert "artifact pull failed" in res_m2.reason
    assert "artifact pull failed" in res_m2.stderr
    assert health.check("modal:modal-pull:default")[0] is True
    assert len(_read_usage_rows("modal")) == 2


# ---------------------------------------------------------------------------
# 5. LocalProvider unit tests (RAM, load, slots, env caps, short timeout)
# ---------------------------------------------------------------------------


def test_local_provider_readiness_env_slots_and_timeouts(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    drv = LocalProvider()
    lane = {
        "id": "local",
        "provider": "local",
        "job_slots": 1,
        "browser_slots": 1,
        "spillover_max_load": 3.0,
        "min_free_ram_gib": 1.5,
        "max_timeout_sec": 900,
    }

    # 1. Low RAM check rejects readiness
    monkeypatch.setattr("boxlane.platform.mem_available_gib", lambda: 0.5)
    monkeypatch.setattr("boxlane.platform.load_1m", lambda: 0.5)
    ok_ram, reason_ram, inst_ram = drv.check_ready(lane)
    assert ok_ram is False and "low free RAM" in reason_ram and inst_ram is None

    # 2. High load check rejects readiness
    monkeypatch.setattr("boxlane.platform.mem_available_gib", lambda: 8.0)
    monkeypatch.setattr("boxlane.platform.load_1m", lambda: 5.2)
    ok_load, reason_load, inst_load = drv.check_ready(lane)
    assert ok_load is False and "high host load" in reason_load and inst_load is None

    # 3. Healthy host passes readiness
    monkeypatch.setattr("boxlane.platform.load_1m", lambda: 0.4)
    assert drv.check_ready(lane) == (True, "ready", "host")
    assert drv.check_ready(lane, is_browser=True) == (True, "ready", "host")

    # 4. Slot busy rejection (job slot & browser slot)
    job_lease = slots.try_acquire_slot(
        lane_id="local", provider="local", instance="host", is_browser=False, job_slots=1, browser_slots=1, exclusive_browser=False, cwd=str(tmp_path), cmd="busy", prevent_same_cwd=False,
    )
    assert job_lease is not None
    try:
        ok_jb, reason_jb, _ = drv.check_ready(lane, is_browser=False)
        assert ok_jb is False and "test slots busy" in reason_jb
        # Browser slot is independent on LocalProvider (exclusive_browser=False)
        assert drv.check_ready(lane, is_browser=True) == (True, "ready", "host")

        res_busy = drv.run(lane, RunRequest(cmd="echo nope", workdir=tmp_path, capture_output=True))
        assert res_busy.rc == EXIT_SLOT_BUSY
        assert res_busy.slot_busy is True
    finally:
        job_lease.release()

    br_lease = slots.try_acquire_slot(
        lane_id="local", provider="local", instance="host", is_browser=True, job_slots=1, browser_slots=1, exclusive_browser=False, cwd=str(tmp_path), cmd="pw", prevent_same_cwd=False,
    )
    assert br_lease is not None
    try:
        ok_br, reason_br, _ = drv.check_ready(lane, is_browser=True)
        assert ok_br is False and "browser slot busy" in reason_br
        res_br_busy = drv.run(lane, RunRequest(cmd="echo nope", workdir=tmp_path, is_browser=True, capture_output=True))
        assert res_br_busy.rc == EXIT_SLOT_BUSY
        assert res_br_busy.slot_busy is True
    finally:
        br_lease.release()

    # 5. WORKER_CAP_ENV defaults, BOXLANE_LOCAL_SLOT, and extra_env overrides
    for k in WORKER_CAP_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("boxlane.platform.low_priority_prefix", lambda **kw: [])

    res_env = drv.run(
        lane,
        RunRequest(
            cmd='printf "%s|%s|%s|%s" "$GOMAXPROCS" "$RAYON_NUM_THREADS" "$BOXLANE_LOCAL_SLOT" "$CUSTOM_VAR"',
            workdir=tmp_path,
            extra_env=["RAYON_NUM_THREADS=4", "CUSTOM_VAR=hello"],
            capture_output=True,
        ),
    )
    assert res_env.rc == 0
    assert res_env.stdout == "2|4|job:1|hello"

    res_br_env = drv.run(
        lane,
        RunRequest(cmd='printf "%s" "$BOXLANE_LOCAL_SLOT"', workdir=tmp_path, is_browser=True, capture_output=True),
    )
    assert res_br_env.rc == 0
    assert res_br_env.stdout == "browser:1"

    # 6. Short timeout (timeout_sec=1) honors 1s (not 5s floor), exits promptly on SIGTERM, sets rc=124 + reason
    t0 = time.monotonic()
    res_to = drv.run(
        lane,
        RunRequest(cmd="echo before_to; exec sleep 30", workdir=tmp_path, timeout_sec=1, capture_output=True),
    )
    elapsed = time.monotonic() - t0
    assert res_to.rc == 124
    assert res_to.reason == "command timed out"
    assert res_to.infra_error is False
    assert "before_to" in res_to.stdout
    assert elapsed < 3.0  # proves 5s floor and unconditional 1s sleep are gone

    # 7. Respects lane max_timeout_sec cap (e.g. max_timeout_sec=1 overrides req.timeout_sec=30)
    lane_short = dict(lane, max_timeout_sec=1)
    t1 = time.monotonic()
    res_cap_to = drv.run(
        lane_short,
        RunRequest(cmd="exec sleep 30", workdir=tmp_path, timeout_sec=30, capture_output=True),
    )
    elapsed_cap = time.monotonic() - t1
    assert res_cap_to.rc == 124
    assert res_cap_to.reason == "command timed out"
    assert elapsed_cap < 3.0

    # 8. SIGTERM-ignoring process escalates to SIGKILL cleanly and returns rc=124
    t2 = time.monotonic()
    res_kill = drv.run(
        lane,
        RunRequest(cmd="trap '' TERM; sleep 30", workdir=tmp_path, timeout_sec=1, capture_output=True),
    )
    elapsed_kill = time.monotonic() - t2
    assert res_kill.rc == 124
    assert res_kill.reason == "command timed out"
    assert elapsed_kill < 4.5
