"""Unit tests for Boxlane provider drivers, remote sync, budgets, and runway checks."""
from __future__ import annotations

import base64
import datetime
import enum
import io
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
from boxlane.health import EXIT_INFRA_UNAVAILABLE
from boxlane.providers import modal as modal_provider_mod
from boxlane.providers.base import RunRequest
from boxlane.providers.codespaces import CodespacesProvider
from boxlane.providers.daytona import DaytonaProvider
from boxlane.providers.e2b import E2BProvider
from boxlane.providers.freestyle import FreestyleProvider
from boxlane.providers.instabox import InstaBoxProvider
from boxlane.providers.modal import MODAL_APP_TEMPLATE, ModalProvider
from boxlane.providers.simular import SimularBoxProvider
from boxlane.providers.ssh import SSHProvider


def _make_large_workspace(tmp_path: pathlib.Path, *, name: str = "large-proj", raw_bytes: int = 270 * 1024) -> tuple[pathlib.Path, bytes]:
    """Create a workspace whose compressed tarball exceeds 250 KiB (>330 KiB base64)."""
    proj = tmp_path / name
    proj.mkdir(parents=True, exist_ok=True)
    blob = os.urandom(raw_bytes)
    (proj / "payload.bin").write_bytes(blob)
    (proj / "app.py").write_text("print('ok')\n", encoding="utf-8")
    tar_bytes, _ = sync.build_sync_tar_bytes(proj)
    assert len(tar_bytes) > 250 * 1024
    assert len(base64.b64encode(tar_bytes)) > 330 * 1024
    return proj, blob


def _seed_remote_caches(remote_dir: pathlib.Path) -> None:
    (remote_dir / "node_modules" / "pkg").mkdir(parents=True, exist_ok=True)
    (remote_dir / "node_modules" / "pkg" / "index.js").write_text("cached-node", encoding="utf-8")
    (remote_dir / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
    (remote_dir / ".venv" / "bin" / "python").write_text("cached-py", encoding="utf-8")
    (remote_dir / ".boxlane-node-hash").write_text("nodehash123", encoding="utf-8")
    (remote_dir / ".boxlane-py-hash").write_text("pyhash456", encoding="utf-8")
    (remote_dir / "stale.txt").write_text("delete-me", encoding="utf-8")


def _assert_remote_caches_preserved(remote_dir: pathlib.Path) -> None:
    assert (remote_dir / "node_modules" / "pkg" / "index.js").read_text(encoding="utf-8") == "cached-node"
    assert (remote_dir / ".venv" / "bin" / "python").read_text(encoding="utf-8") == "cached-py"
    assert (remote_dir / ".boxlane-node-hash").read_text(encoding="utf-8") == "nodehash123"
    assert (remote_dir / ".boxlane-py-hash").read_text(encoding="utf-8") == "pyhash456"


def test_build_sync_extract_cmd_preserves_caches_and_cleans_temp(tmp_path: pathlib.Path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "hello.txt").write_text("v1", encoding="utf-8")
    remote_dir = tmp_path / "remote dir"
    _seed_remote_caches(remote_dir)

    # 1. Stdin mode (tar_path=None)
    tar_bytes, _ = sync.build_sync_tar_bytes(proj)
    cmd_stdin = sync.build_sync_extract_cmd(str(remote_dir))
    assert "--exclude .boxlane-node-hash" in cmd_stdin
    assert "--exclude .boxlane-py-hash" in cmd_stdin
    p = subprocess.run(["bash", "-c", cmd_stdin], input=tar_bytes, capture_output=True, check=False)
    assert p.returncode == 0, p.stderr.decode()
    assert (remote_dir / "hello.txt").read_text(encoding="utf-8") == "v1"
    _assert_remote_caches_preserved(remote_dir)
    if subprocess.run(["bash", "-c", "command -v rsync"], capture_output=True).returncode == 0:
        assert not (remote_dir / "stale.txt").exists()

    # 2. File mode (tar_path=...) cleans up tar_path on success
    (proj / "hello.txt").write_text("v2", encoding="utf-8")
    tar_file = tmp_path / "sync 'quoted'.tar.gz"
    tar_file.write_bytes(sync.build_sync_tar_bytes(proj)[0])
    cmd_file = sync.build_sync_extract_cmd(str(remote_dir), tar_path=str(tar_file))
    p2 = subprocess.run(["bash", "-c", cmd_file], capture_output=True, check=False)
    assert p2.returncode == 0, p2.stderr.decode()
    assert (remote_dir / "hello.txt").read_text(encoding="utf-8") == "v2"
    _assert_remote_caches_preserved(remote_dir)
    assert not tar_file.exists()

    # 3. Fallback to cp -a when rsync is absent
    (proj / "hello.txt").write_text("v3", encoding="utf-8")
    tar_file2 = tmp_path / "sync-norsync.tar.gz"
    tar_file2.write_bytes(sync.build_sync_tar_bytes(proj)[0])
    cmd_norsync = "rsync() { return 127; }; command() { if [ \"$1\" = -v ] && [ \"$2\" = rsync ]; then return 1; fi; builtin command \"$@\"; }; " + sync.build_sync_extract_cmd(str(remote_dir), tar_path=str(tar_file2))
    p3 = subprocess.run(["bash", "-c", cmd_norsync], capture_output=True, check=False)
    assert p3.returncode == 0, p3.stderr.decode()
    assert (remote_dir / "hello.txt").read_text(encoding="utf-8") == "v3"
    _assert_remote_caches_preserved(remote_dir)
    assert not tar_file2.exists()

    # 4. Corrupt tar_path fails non-zero AND still cleans up tar_path
    bad_tar = tmp_path / "corrupt.tar.gz"
    bad_tar.write_bytes(b"not-a-gzip")
    cmd_bad = sync.build_sync_extract_cmd(str(remote_dir), tar_path=str(bad_tar))
    p4 = subprocess.run(["bash", "-c", cmd_bad], capture_output=True, check=False)
    assert p4.returncode != 0
    assert not bad_tar.exists()


def test_freestyle_large_sync_via_fs_write_and_timeout_handling(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    proj, blob = _make_large_workspace(tmp_path)
    remote_root = tmp_path / "fake-vm"
    remote_root.mkdir()
    lane = {"id": "fs-test", "provider": "freestyle", "vms": ["vm-1"], "max_timeout_sec": 1200}
    security.save_credentials("freestyle-fs-test", {"api_key": "fs_test_key"})

    monkeypatch.setattr("boxlane.providers.freestyle._freestyle_bin", lambda: "/usr/local/bin/freestyle")

    calls: list[list[str]] = []
    written_local_paths: list[str] = []
    remote_tar_copies: dict[str, pathlib.Path] = {}
    remote_dir_real = remote_root / "workspace"
    _seed_remote_caches(remote_dir_real)
    real_subprocess_run = subprocess.run

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        calls.append(list(cmd))
        # Ensure no huge base64 ever leaks into argv
        assert all(len(str(a)) < 16 * 1024 for a in cmd)
        if cmd[1:4] == ["vm", "fs", "write"]:
            _vm, remote_tar, local_tar = cmd[4], cmd[5], cmd[6]
            written_local_paths.append(local_tar)
            local_p = pathlib.Path(local_tar)
            assert local_p.exists()
            assert local_p.stat().st_size > 250 * 1024
            copied = remote_root / pathlib.Path(remote_tar).name
            copied.write_bytes(local_p.read_bytes())
            remote_tar_copies[remote_tar] = copied
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[1:3] == ["vm", "exec"]:
            shell_cmd = cmd[-1]
            if "tar -xzf" in shell_cmd:
                # Re-point remote_tar & remote_dir into tmp_path and execute real bash
                mapped = shell_cmd
                for rtar, real_tar in remote_tar_copies.items():
                    mapped = mapped.replace(rtar, str(real_tar))
                slug = sync.slugify_project(proj)
                mapped = mapped.replace(f"/srv/offload/{slug}", str(remote_dir_real))
                real_p = real_subprocess_run(["bash", "-c", mapped], capture_output=True, text=True, check=False)
                return subprocess.CompletedProcess(cmd, real_p.returncode, stdout=real_p.stdout, stderr=real_p.stderr)
            return subprocess.CompletedProcess(cmd, 0, stdout="freestyle-ok\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    drv = FreestyleProvider()
    res = drv.run(lane, RunRequest(cmd="pytest", workdir=proj, capture_output=True), instance="vm-1")
    assert res.rc == 0
    assert res.infra_error is False
    assert res.stdout == "freestyle-ok\n"
    # Local temp tarball was deleted after fs write
    assert len(written_local_paths) == 1
    assert not pathlib.Path(written_local_paths[0]).exists()
    # Remote tarball was deleted by build_sync_extract_cmd trap and large payload + caches intact
    for real_tar in remote_tar_copies.values():
        assert not real_tar.exists()
    assert (remote_dir_real / "payload.bin").read_bytes() == blob
    _assert_remote_caches_preserved(remote_dir_real)
    # Pause called when idle
    assert any(c[1:3] == ["vm", "pause"] for c in calls)

    # Now test TimeoutExpired -> rc=124, infra_error=False, breaker untripped, pause still called
    timeout_calls: list[list[str]] = []

    def fake_run_timeout(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        timeout_calls.append(list(cmd))
        if cmd[1:3] == ["vm", "exec"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run_timeout)
    res_to = drv.run(lane, RunRequest(cmd="sleep 999", workdir=proj, no_sync=True, timeout_sec=5), instance="vm-1")
    assert res_to.rc == 124
    assert res_to.infra_error is False
    assert health.check("freestyle:fs-test:vm-1")[0] is True
    assert any(c[1:3] == ["vm", "pause"] for c in timeout_calls)

    # Now test fs write failure -> deletes local tar, trips breaker, still pauses VM in finally
    fail_local_paths: list[str] = []
    fail_calls: list[list[str]] = []

    def fake_run_fs_fail(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        fail_calls.append(list(cmd))
        if cmd[1:4] == ["vm", "fs", "write"]:
            fail_local_paths.append(cmd[6])
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="upload failed")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run_fs_fail)
    res_fail = drv.run(lane, RunRequest(cmd="pytest", workdir=proj), instance="vm-1")
    assert res_fail.rc == EXIT_INFRA_UNAVAILABLE
    assert res_fail.infra_error is True
    assert len(fail_local_paths) == 1 and not pathlib.Path(fail_local_paths[0]).exists()
    assert health.check("freestyle:fs-test:vm-1")[0] is False
    assert any(c[1:3] == ["vm", "pause"] for c in fail_calls)


def test_e2b_large_sync_reuse_command_exit_cli_output_and_safe_pause(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    proj, blob = _make_large_workspace(tmp_path)
    lane = {"id": "e2b-main", "provider": "e2b", "sandboxes": ["sb-1"], "job_slots": 2, "browser_slots": 1}
    security.save_credentials("e2b-e2b-main", {"api_key": "e2b_test_key"})

    class FakeCommandExitException(Exception):
        def __init__(self, exit_code: int, stdout: str = "", stderr: str = ""):
            super().__init__(f"Command exited with exit code {exit_code}")
            self.exit_code = exit_code
            self.stdout = stdout
            self.stderr = stderr

    FakeCommandExitException.__name__ = "CommandExitException"

    created: list[dict[str, Any]] = []
    connected: list[str] = []
    written_files: list[tuple[str, bytes]] = []
    run_cmds: list[str] = []
    paused_count = 0
    existing_sandboxes: list[Any] = []
    exec_behavior: dict[str, Any] = {"mode": "ok"}

    # Build a valid pull tar.gz payload for --pull verification
    pull_buf = io.BytesIO()
    with tarfile.open(fileobj=pull_buf, mode="w:gz") as tf:
        ti = tarfile.TarInfo("pull_0")
        data = b"artifact-from-failed-run"
        ti.size = len(data)
        tf.addfile(ti, io.BytesIO(data))
    pull_b64 = base64.b64encode(pull_buf.getvalue()).decode("ascii")

    class FakeFiles:
        def write(self, path: str, data: bytes) -> None:
            written_files.append((path, data))

    class FakeCommands:
        def run(self, cmd: str, timeout: int = 60, on_stdout: Any = None, on_stderr: Any = None) -> Any:
            run_cmds.append(cmd)
            if "tar -xzf" in cmd:
                assert len(cmd) < 2048
                assert "--exclude .boxlane-node-hash" in cmd
                assert "--exclude .boxlane-py-hash" in cmd
                if exec_behavior.get("sync_rc", 0) != 0:
                    return types.SimpleNamespace(exit_code=exec_behavior["sync_rc"], stdout="", stderr="tar failed")
                return types.SimpleNamespace(exit_code=0, stdout="", stderr="")
            if "pull_0" in cmd:
                return types.SimpleNamespace(exit_code=0, stdout=pull_b64, stderr="")
            mode = exec_behavior["mode"]
            if mode == "exit_exc":
                raise FakeCommandExitException(2, stdout="fail\n", stderr="err\n")
            if mode == "stream":
                if on_stdout:
                    on_stdout("streamed-out\n")
                if on_stderr:
                    on_stderr("streamed-err\n")
                return types.SimpleNamespace(exit_code=0, stdout="streamed-out\n", stderr="streamed-err\n")
            return types.SimpleNamespace(exit_code=0, stdout="e2b-stdout\n", stderr="e2b-stderr\n")

    class FakeSandbox:
        def __init__(self, sid: str):
            self.sandbox_id = sid
            self.files = FakeFiles()
            self.commands = FakeCommands()

        def set_timeout(self, timeout: int) -> None:
            pass

        def beta_pause(self) -> None:
            nonlocal paused_count
            paused_count += 1

        def kill(self) -> None:
            pass

        @classmethod
        def list(cls, api_key: str = "") -> list[Any]:
            return list(existing_sandboxes)

        @classmethod
        def connect(cls, sid: str, api_key: str = "", timeout: int = 60) -> "FakeSandbox":
            connected.append(sid)
            return cls(sid)

        @classmethod
        def create(cls, **kwargs: Any) -> "FakeSandbox":
            created.append(kwargs)
            return cls("sbx-new")

    fake_e2b = types.ModuleType("e2b")
    fake_e2b.Sandbox = FakeSandbox  # type: ignore[attr-defined]
    fake_e2b.CommandExitException = FakeCommandExitException  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "e2b", fake_e2b)

    drv = E2BProvider()

    # 1. Existing paused sandbox matching metadata["boxlane_name"] is reused via connect (not create)
    existing_sandboxes.append(types.SimpleNamespace(sandbox_id="sbx-existing", metadata={"boxlane_name": "sb-1"}, state="paused"))
    exec_behavior["mode"] = "exit_exc"
    res = drv.run(
        lane,
        RunRequest(cmd="pytest", workdir=proj, pull_specs=["out.txt:pulled/out.txt"], capture_output=False),
        instance="sb-1",
    )
    assert connected == ["sbx-existing"]
    assert created == []
    # Large >250 KiB tarball uploaded via sbx.files.write, not argv
    assert len(written_files) == 1
    assert len(written_files[0][1]) > 250 * 1024
    # AC3: CommandExitException returns rc=2, infra_error=False, breaker untripped, pull ran, usage recorded
    assert res.rc == 2
    assert res.infra_error is False
    assert health.check("e2b:e2b-main:sb-1")[0] is True
    assert (proj / "pulled" / "out.txt").read_bytes() == b"artifact-from-failed-run"
    _used, count = ledger.sum_usage("e2b", "est_usd", monthly=False)
    assert count == 1
    # AC4: capture_output=False wrote stdout and stderr to CLI streams
    captured = capsys.readouterr()
    assert "fail\n" in captured.out
    assert "err\n" in captured.err
    # Idle pause was called once
    assert paused_count == 1

    # CommandExitException with capture_output=True populates RunResult stdout/stderr cleanly
    res_cap = drv.run(lane, RunRequest(cmd="pytest", workdir=proj, no_sync=True, capture_output=True), instance="sb-1")
    assert res_cap.rc == 2
    assert res_cap.infra_error is False
    assert res_cap.stdout == "fail\n"
    assert res_cap.stderr == "err\n"
    assert health.check("e2b:e2b-main:sb-1")[0] is True
    assert paused_count == 2

    # 2. Peer slot active -> beta_pause MUST NOT be called while slot #2 is busy
    other_repo = tmp_path / "other-repo"
    other_repo.mkdir()
    peer_lease = slots.try_acquire_slot(
        lane_id="e2b-main",
        provider="e2b",
        instance="sb-1",
        is_browser=False,
        job_slots=2,
        browser_slots=1,
        cwd=str(other_repo),
        cmd="npm test",
    )
    assert peer_lease is not None
    try:
        exec_behavior["mode"] = "stream"
        res2 = drv.run(lane, RunRequest(cmd="echo hi", workdir=proj, no_sync=True, capture_output=False), instance="sb-1")
        assert res2.rc == 0
        # Output streamed once without duplication
        cap2 = capsys.readouterr()
        assert cap2.out == "streamed-out\n"
        assert cap2.err == "streamed-err\n"
        # Still 2 (did NOT pause while peer_lease is held)
        assert paused_count == 2
    finally:
        peer_lease.release()

    # 3. No matching sandbox -> creates new sandbox; non-zero sync exit_code -> infra_error & trips breaker
    existing_sandboxes.clear()
    exec_behavior["mode"] = "ok"
    exec_behavior["sync_rc"] = 2
    res3 = drv.run(lane, RunRequest(cmd="echo hi", workdir=proj, capture_output=True), instance="sb-1")
    assert len(created) == 1
    assert res3.rc == EXIT_INFRA_UNAVAILABLE
    assert res3.infra_error is True
    assert health.check("e2b:e2b-main:sb-1")[0] is False
    # Idle now -> paused_count incremented to 3
    assert paused_count == 3


def test_daytona_large_sync_cli_output_and_finally_stop(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    proj, _blob = _make_large_workspace(tmp_path)
    lane = {"id": "dt-main", "provider": "daytona", "sandbox": "dt-1", "job_slots": 2, "browser_slots": 1}
    security.save_credentials("daytona-dt-main", {"api_key": "dtn_test_key"})

    uploads: list[tuple[bytes, str]] = []
    exec_cmds: list[str] = []
    started = 0
    stopped = 0
    mode = {"exec": "ok"}

    class FakeFS:
        def upload_file(self, data: bytes, remote_path: str) -> None:
            uploads.append((data, remote_path))

    class FakeProcess:
        def exec(self, cmd: str, timeout: int = 60) -> Any:
            exec_cmds.append(cmd)
            if "tar -xzf" in cmd:
                assert len(cmd) < 2048
                assert "--exclude .boxlane-node-hash" in cmd
                assert "--exclude .boxlane-py-hash" in cmd
                if mode.get("sync_rc", 0) != 0:
                    return types.SimpleNamespace(exit_code=mode["sync_rc"], result="sync extract failed")
                return types.SimpleNamespace(exit_code=0, result="")
            if mode["exec"] == "boom":
                raise RuntimeError("exec exploded")
            return types.SimpleNamespace(exit_code=0, result="daytona-cli-output\n")

    class FakeSB:
        name = "dt-1"
        state = "stopped"
        fs = FakeFS()
        process = FakeProcess()

    class FakeAPI:
        def list(self) -> list[Any]:
            return [FakeSB()]

        def start(self, sb: Any, timeout: int = 60) -> None:
            nonlocal started
            started += 1
            sb.state = "started"

        def stop(self, sb: Any, timeout: int = 45) -> None:
            nonlocal stopped
            stopped += 1
            sb.state = "stopped"

    class FakeDaytona:
        def __init__(self, cfg: Any):
            self.v0 = FakeAPI()

    fake_daytona = types.ModuleType("daytona")
    fake_daytona.Daytona = FakeDaytona  # type: ignore[attr-defined]
    fake_daytona.DaytonaConfig = lambda api_key="": types.SimpleNamespace(api_key=api_key)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "daytona", fake_daytona)

    drv = DaytonaProvider()

    # 1. Large tarball uploaded via sb.fs.upload_file and CLI stdout written when capture_output=False
    res = drv.run(lane, RunRequest(cmd="pytest", workdir=proj, capture_output=False), instance="dt-1")
    assert res.rc == 0
    assert res.infra_error is False
    assert len(uploads) == 1
    assert len(uploads[0][0]) > 250 * 1024
    assert capsys.readouterr().out == "daytona-cli-output\n"
    assert started == 1
    assert stopped == 1

    # 2. Exception after api.start(sb) still stops idle sandbox in finally:
    mode["exec"] = "boom"
    res_err = drv.run(lane, RunRequest(cmd="pytest", workdir=proj, no_sync=True, capture_output=True), instance="dt-1")
    assert res_err.rc == EXIT_INFRA_UNAVAILABLE
    assert res_err.infra_error is True
    assert started == 2
    assert stopped == 2

    # 3. Peer slot busy prevents stopping sandbox on error/completion
    health.reset("daytona:dt-main:dt-1")
    other_repo = tmp_path / "other"
    other_repo.mkdir()
    peer = slots.try_acquire_slot(
        lane_id="dt-main", provider="daytona", instance="dt-1", is_browser=False, job_slots=2, browser_slots=1, cwd=str(other_repo), cmd="check",
    )
    assert peer is not None
    try:
        mode["exec"] = "ok"
        res_busy = drv.run(lane, RunRequest(cmd="echo ok", workdir=proj, no_sync=True, capture_output=True), instance="dt-1")
        assert res_busy.rc == 0
        assert stopped == 2  # NOT stopped while peer slot is busy
    finally:
        peer.release()

    # 4. Non-zero sync extract exit_code trips circuit breaker and still stops idle sandbox in finally:
    mode["sync_rc"] = 2
    res_sync_fail = drv.run(lane, RunRequest(cmd="pytest", workdir=proj, capture_output=True), instance="dt-1")
    assert res_sync_fail.rc == EXIT_INFRA_UNAVAILABLE
    assert res_sync_fail.infra_error is True
    assert health.check("daytona:dt-main:dt-1")[0] is False
    assert stopped == 3


def test_simular_chunked_large_sync_sentinel_timeout_and_mcp_error(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    proj, blob = _make_large_workspace(tmp_path)
    remote_dir_real = tmp_path / "simular-remote"
    _seed_remote_caches(remote_dir_real)
    lane = {"id": "sim-main", "provider": "simular", "box": "main", "max_timeout_sec": 1200}
    security.save_credentials("simular-sim-main", {"api_key": "sbx_test_key"})

    shell_calls: list[dict[str, Any]] = []
    hibernated = 0
    slug = sync.slugify_project(proj)
    mode = {"exec": "real", "fail_sync_chunk": None}
    sync_chunk_seen = 0

    def fake_mcp_call(api_key: str, tool_name: str, arguments: dict[str, Any], timeout: int = 120) -> tuple[bool, Any]:
        nonlocal hibernated, sync_chunk_seen
        if tool_name == "box_ensure":
            return True, {"ok": True}
        if tool_name == "box_hibernate":
            hibernated += 1
            return True, {"ok": True}
        assert tool_name == "shell"
        shell_calls.append(dict(arguments))
        cmd = arguments["command"]
        if "__BOXLANE_RC__=" in cmd:
            if mode["exec"] == "mcp_err":
                return False, "HTTP 502: Bad Gateway"
            # Execute wrapped command in real bash (replacing remote_dir with temp dir)
            mapped = cmd.replace(f"/workspace/offload/{slug}", str(remote_dir_real)).replace("/workspace/caches", str(tmp_path / "caches"))
            p = subprocess.run(["bash", "-c", mapped], capture_output=True, text=True, check=False)
            assert p.returncode == 0
            return True, {"content": [{"text": p.stdout}]}
        if mode["fail_sync_chunk"] is not None and ".b64" in cmd and "printf" in cmd:
            sync_chunk_seen += 1
            if sync_chunk_seen == mode["fail_sync_chunk"]:
                return False, "HTTP 503: chunk write failed"
        # Chunk write or decode/extract -> verify size <= 48 KiB + small wrapper and execute in real bash!
        assert len(cmd) <= 48 * 1024 + 1024
        mapped = cmd.replace(f"/workspace/offload/{slug}", str(remote_dir_real))
        p = subprocess.run(["bash", "-c", mapped], capture_output=True, text=True, check=False)
        return (p.returncode == 0), {"content": [{"text": p.stdout + p.stderr}]}

    monkeypatch.setattr("boxlane.providers.simular._mcp_call", fake_mcp_call)

    drv = SimularBoxProvider()

    # 1. Large >250 KiB tarball synced in <=48 KiB chunks, timeout > 600 honored, non-zero user exit parsed & stripped
    res = drv.run(
        lane,
        RunRequest(cmd="echo sim-line-1; exit 3", workdir=proj, timeout_sec=900, capture_output=False),
        instance="main",
    )
    assert res.rc == 3
    assert res.infra_error is False
    assert health.check("simular:sim-main:main")[0] is True
    assert hibernated == 1

    # Verify multiple chunks were used, payload extracted byte-for-byte, caches preserved
    chunk_writes = [c for c in shell_calls if ".b64" in c["command"] and "printf" in c["command"]]
    assert len(chunk_writes) >= 7
    assert (remote_dir_real / "payload.bin").read_bytes() == blob
    _assert_remote_caches_preserved(remote_dir_real)

    # Verify timeout honored 900s instead of hardcoded 600s
    exec_call = next(c for c in shell_calls if "__BOXLANE_RC__=" in c["command"])
    assert exec_call["timeout_s"] == 900

    # Verify CLI output printed without sentinel
    out = capsys.readouterr().out
    assert "sim-line-1" in out
    assert "__BOXLANE_RC__" not in out

    # 2. Transport/MCP error returns EXIT_INFRA_UNAVAILABLE + trips breaker + hibernates
    mode["exec"] = "mcp_err"
    res_err = drv.run(lane, RunRequest(cmd="echo hi", workdir=proj, no_sync=True, capture_output=True), instance="main")
    assert res_err.rc == EXIT_INFRA_UNAVAILABLE
    assert res_err.infra_error is True
    assert health.check("simular:sim-main:main")[0] is False
    assert hibernated == 2

    # 3. Sync chunk write failure cleans up partial remote file, trips breaker, and still hibernates
    health.reset("simular:sim-main:main")
    mode["exec"] = "real"
    mode["fail_sync_chunk"] = 2
    sync_chunk_seen = 0
    shell_calls.clear()
    res_sync_err = drv.run(lane, RunRequest(cmd="echo hi", workdir=proj, capture_output=True), instance="main")
    assert res_sync_err.rc == EXIT_INFRA_UNAVAILABLE
    assert res_sync_err.infra_error is True
    assert health.check("simular:sim-main:main")[0] is False
    assert any("rm -f" in c["command"] and ".b64" in c["command"] for c in shell_calls)
    assert hibernated == 3


def test_codespaces_instabox_ssh_shared_sync_timeouts_and_cache_isolation(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    proj = tmp_path / "app"
    proj.mkdir()
    (proj / "main.py").write_text("print(1)\n", encoding="utf-8")

    # 1. Codespaces: uses build_sync_extract_cmd + TimeoutExpired -> rc=124 without tripping breaker
    monkeypatch.setattr("boxlane.providers.codespaces._gh_bin", lambda: "/usr/bin/gh")
    cs_lane = {"id": "cs-1", "provider": "codespaces", "repo": "org/dev", "machine": "standardLinux32gb"}
    cs_sync_cmds: list[str] = []

    def fake_cs_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        if cmd[1:3] == ["cs", "list"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps([{"name": "cs-abc", "state": "Available"}]), stderr="")
        if cmd[-2:] == ["bash", "-s"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)
        if "tar -xzf" in cmd[-1]:
            cs_sync_cmds.append(cmd[-1])
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_cs_run)
    cs_res = CodespacesProvider().run(cs_lane, RunRequest(cmd="sleep 99", workdir=proj, timeout_sec=10))
    assert cs_res.rc == 124
    assert cs_res.infra_error is False
    assert health.check("codespaces:cs-1")[0] is True
    assert len(cs_sync_cmds) == 1
    assert "--exclude .boxlane-node-hash --exclude .boxlane-py-hash" in cs_sync_cmds[0]

    # 2. InstaBox: uses build_sync_extract_cmd + TimeoutExpired -> rc=124 without tripping breaker
    monkeypatch.setattr("boxlane.providers.instabox._instabox_bin", lambda: "/usr/bin/instabox")
    ib_lane = {"id": "ib-1", "provider": "instabox", "box": "worker-1"}
    ib_sync_cmds: list[str] = []

    def fake_ib_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        if cmd[-2:] == ["bash", "-s"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)
        if "tar -xzf" in cmd[-1]:
            ib_sync_cmds.append(cmd[-1])
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_ib_run)
    ib_res = InstaBoxProvider().run(ib_lane, RunRequest(cmd="sleep 99", workdir=proj, timeout_sec=10))
    assert ib_res.rc == 124
    assert ib_res.infra_error is False
    assert health.check("instabox:ib-1:worker-1")[0] is True
    assert len(ib_sync_cmds) == 1
    assert "--exclude .boxlane-node-hash --exclude .boxlane-py-hash" in ib_sync_cmds[0]

    # 3. InstaBox _get_info cache isolates two lanes sharing the same box name
    InstaBoxProvider._info_cache.clear()
    security.save_credentials("instabox-acct-a", {"api_key": "key_a"})
    security.save_credentials("instabox-acct-b", {"api_key": "key_b"})
    seen_keys: list[str] = []

    def fake_ib_get(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        api_key = (kwargs.get("env") or {}).get("INSTABOX_API_KEY", "")
        seen_keys.append(api_key)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"status": f"ok-{api_key}"}), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_ib_get)
    ib_drv = InstaBoxProvider()
    info_a, err_a = ib_drv._get_info({"id": "acct-a", "box": "shared-box"})
    info_b, err_b = ib_drv._get_info({"id": "acct-b", "box": "shared-box"})
    assert err_a == "" and err_b == ""
    assert info_a == {"status": "ok-key_a"}
    assert info_b == {"status": "ok-key_b"}
    assert seen_keys == ["key_a", "key_b"]

    # 4. SSH uses build_sync_extract_cmd, TimeoutExpired -> rc=124 without tripping breaker, exit 255 trips breaker
    ssh_lane = {"id": "ssh-1", "provider": "ssh", "host": "10.0.0.5", "user": "ubuntu"}
    ssh_sync_cmds: list[str] = []

    def fake_ssh_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        if "tar -xzf" in cmd[-1]:
            ssh_sync_cmds.append(cmd[-1])
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"ok\n", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_ssh_run)
    ssh_res = SSHProvider().run(ssh_lane, RunRequest(cmd="echo ok", workdir=proj, capture_output=True))
    assert ssh_res.rc == 0
    assert len(ssh_sync_cmds) == 1
    assert "--exclude .boxlane-node-hash --exclude .boxlane-py-hash" in ssh_sync_cmds[0]

    def fake_ssh_timeout(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        if cmd[-2:] == ["bash", "-s"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_ssh_timeout)
    ssh_to = SSHProvider().run(ssh_lane, RunRequest(cmd="sleep 99", workdir=proj, no_sync=True, timeout_sec=10))
    assert ssh_to.rc == 124
    assert ssh_to.infra_error is False
    assert health.check("ssh:ssh-1")[0] is True

    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 255, stdout=b"", stderr=b"Connection reset"))
    ssh_255 = SSHProvider().run(ssh_lane, RunRequest(cmd="echo hi", workdir=proj, no_sync=True, capture_output=True))
    assert ssh_255.rc == EXIT_INFRA_UNAVAILABLE
    assert ssh_255.infra_error is True
    assert health.check("ssh:ssh-1")[0] is False


def test_modal_explicit_creds_precedence_stale_profile_and_timeout(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # Write ~/.modal.toml with multiple profiles
    fake_home = pathlib.Path(os.environ["HOME"])
    (fake_home / ".modal.toml").write_text(
        '[work]\ntoken_id = "ak-work"\ntoken_secret = "as-work"\nactive = true\n\n'
        '[personal]\ntoken_id = "ak-pers"\ntoken_secret = "as-pers"\n',
        encoding="utf-8",
    )

    drv = ModalProvider()
    lane_toml = {"id": "modal-toml", "provider": "modal", "app_name": "boxlane-offload"}
    lane_explicit = {"id": "modal-explicit", "provider": "modal", "app_name": "boxlane-offload"}
    security.save_credentials("modal-modal-explicit", {"token_id": "ak-explicit", "token_secret": "as-explicit"})

    # AC7: Explicit credentials take precedence over ~/.modal.toml profiles
    assert drv.instances(lane_explicit) == ["default"]
    assert drv.instances(lane_toml) == ["work", "personal"]

    # Verify stale MODAL_PROFILE is cleared during run and restored afterwards
    monkeypatch.setenv("MODAL_PROFILE", "stale-profile")
    observed_env: dict[str, str | None] = {}
    mode = {"timeout": False}

    class FunctionTimeoutError(Exception):
        pass

    class FakeFn:
        def remote_gen(self, tar_bytes: bytes, slug: str, script: str, pull_specs: Any, timeout: int):
            observed_env["MODAL_PROFILE"] = os.environ.get("MODAL_PROFILE")
            observed_env["MODAL_TOKEN_ID"] = os.environ.get("MODAL_TOKEN_ID")
            observed_env["MODAL_TOKEN_SECRET"] = os.environ.get("MODAL_TOKEN_SECRET")
            if mode["timeout"]:
                yield ("out", b"partial\n")
                raise FunctionTimeoutError("function timed out")
            yield ("out", b"modal-ok\n")
            yield ("done", {"rc": 0, "artifacts": None})

    fake_modal = types.ModuleType("modal")
    fake_modal_exc = types.ModuleType("modal.exception")
    fake_modal_exc.FunctionTimeoutError = FunctionTimeoutError  # type: ignore[attr-defined]
    fake_modal.exception = fake_modal_exc  # type: ignore[attr-defined]
    fake_modal.Function = types.SimpleNamespace(from_name=lambda app, name: FakeFn())  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "modal", fake_modal)
    monkeypatch.setitem(sys.modules, "modal.exception", fake_modal_exc)

    proj = tmp_path / "modal-proj"
    proj.mkdir()
    (proj / "a.txt").write_text("hi", encoding="utf-8")

    res = drv.run(lane_explicit, RunRequest(cmd="pytest", workdir=proj, capture_output=True))
    assert res.rc == 0
    assert res.stdout == "modal-ok\n"
    assert observed_env["MODAL_PROFILE"] is None
    assert observed_env["MODAL_TOKEN_ID"] == "ak-explicit"
    assert observed_env["MODAL_TOKEN_SECRET"] == "as-explicit"
    assert os.environ.get("MODAL_PROFILE") == "stale-profile"

    # FunctionTimeoutError -> rc=124, infra_error=False, breaker untripped, partial stdout preserved
    mode["timeout"] = True
    res_to = drv.run(lane_explicit, RunRequest(cmd="sleep 999", workdir=proj, capture_output=True))
    assert res_to.rc == 124
    assert res_to.infra_error is False
    assert res_to.stdout == "partial\n"
    assert health.check("modal:modal-explicit")[0] is True
    assert os.environ.get("MODAL_PROFILE") == "stale-profile"

    # Also verify stale MODAL_PROFILE is cleared when running with instance="default" without explicit lane creds
    mode["timeout"] = False
    observed_env.clear()
    res_def = drv.run(lane_toml, RunRequest(cmd="echo hi", workdir=proj, capture_output=True), instance="default")
    assert res_def.rc == 0
    assert observed_env["MODAL_PROFILE"] is None
    assert os.environ.get("MODAL_PROFILE") == "stale-profile"


def test_freestyle_budget_docker_reserve_and_full_cap(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("boxlane.providers.freestyle._freestyle_bin", lambda: "/usr/local/bin/freestyle")
    lane = {
        "id": "fs-budget",
        "provider": "freestyle",
        "vms": ["vm-1"],
        "monthly_vcpu_hrs_cap": 180.0,
        "docker_reserve_vcpu_hrs": 20.0,
    }
    security.save_credentials("freestyle-fs-budget", {"api_key": "fs_budget_key"})
    drv = FreestyleProvider()

    # Prior-month usage must be ignored by Freestyle's monthly cap
    ledger.record_usage("freestyle", {"month": "2020-01", "vcpu_hrs": 500.0})
    assert drv.budget_status(lane, uses_docker=False)["used"] == 0.0

    # Under unit cap (150 < 180 - 20 = 160): both unit and Docker jobs allowed
    ledger.record_usage("freestyle", {"vcpu_hrs": 150.0})
    assert drv.budget_status(lane, uses_docker=False)["ok"] is True
    assert drv.budget_status(lane, uses_docker=True)["ok"] is True
    assert drv.check_ready(lane, uses_docker=False) == (True, "ready", "vm-1")
    assert drv.check_ready(lane, uses_docker=True) == (True, "ready", "vm-1")

    # Inside Docker reserve band (165 >= 160, < 180): unit jobs blocked, Docker still allowed
    ledger.record_usage("freestyle", {"vcpu_hrs": 15.0})
    bud_unit = drv.budget_status(lane, uses_docker=False)
    bud_docker = drv.budget_status(lane, uses_docker=True)
    assert bud_unit["ok"] is False and "Docker" in bud_unit["reason"]
    assert bud_docker["ok"] is True and bud_docker["reason"] == ""
    ok_u, reason_u, inst_u = drv.check_ready(lane, uses_docker=False)
    assert ok_u is False and "Docker" in reason_u and inst_u is None
    assert drv.check_ready(lane, uses_docker=True) == (True, "ready", "vm-1")

    # At/above full monthly cap (185 >= 180): both unit and Docker jobs blocked
    ledger.record_usage("freestyle", {"vcpu_hrs": 20.0})
    bud_full = drv.budget_status(lane, uses_docker=True)
    assert bud_full["ok"] is False and "monthly cap" in bud_full["reason"]
    ok_d, reason_d, inst_d = drv.check_ready(lane, uses_docker=True)
    assert ok_d is False and "monthly cap" in reason_d and inst_d is None


def test_modal_per_profile_usd_cap_failover():
    fake_home = pathlib.Path(os.environ["HOME"])
    (fake_home / ".modal.toml").write_text(
        '[prof-a]\ntoken_id = "ak-a"\ntoken_secret = "as-a"\nactive = true\n\n'
        '[prof-b]\ntoken_id = "ak-b"\ntoken_secret = "as-b"\n',
        encoding="utf-8",
    )
    lane = {"id": "modal-cap", "provider": "modal", "local_budget_usd_per_profile": 25.0}
    drv = ModalProvider()

    # Prior-month spend on prof-a must not block current month
    ledger.record_usage("modal", {"month": "2020-01", "profile": "prof-a", "est_usd": 99.0})
    assert drv.check_ready(lane) == (True, "ready", "prof-a")

    # Cap prof-a at $25 while prof-b stays under cap -> check_ready skips prof-a and selects prof-b
    ledger.record_usage("modal", {"profile": "prof-a", "est_usd": 25.0})
    ledger.record_usage("modal", {"profile": "prof-b", "est_usd": 4.5})
    bud = drv.budget_status(lane)
    assert bud["ok"] is True and bud["used"] == 29.5 and bud["cap"] == 50.0
    assert drv.check_ready(lane) == (True, "ready", "prof-b")

    # Once prof-b also hits $25 -> both budget_status and check_ready report cap reached
    ledger.record_usage("modal", {"profile": "prof-b", "est_usd": 20.5})
    bud_all = drv.budget_status(lane)
    assert bud_all["ok"] is False and "$25/mo" in bud_all["reason"]
    ok, reason, inst = drv.check_ready(lane)
    assert ok is False and "$25/mo" in reason and inst is None


def test_e2b_daytona_simular_and_codespaces_budget_caps(monkeypatch: pytest.MonkeyPatch):
    # 1. E2B lifetime USD cap (includes prior-month usage)
    e2b_lane = {"id": "e2b-cap", "provider": "e2b", "sandboxes": ["sb-1"], "local_budget_usd": 85.0}
    security.save_credentials("e2b-e2b-cap", {"api_key": "e2b_cap_key"})
    e2b_drv = E2BProvider()
    ledger.record_usage("e2b", {"month": "2020-01", "est_usd": 50.0})
    assert e2b_drv.budget_status(e2b_lane)["ok"] is True
    assert e2b_drv.budget_status(e2b_lane)["used"] == 50.0
    assert e2b_drv.check_ready(e2b_lane) == (True, "ready", "sb-1")
    ledger.record_usage("e2b", {"est_usd": 35.0})
    assert e2b_drv.budget_status(e2b_lane)["ok"] is False
    ok_e2b, reason_e2b, inst_e2b = e2b_drv.check_ready(e2b_lane)
    assert ok_e2b is False and "spend cap" in reason_e2b and inst_e2b is None

    # 2. Daytona lifetime USD cap (includes prior-month usage)
    dt_lane = {"id": "dt-cap", "provider": "daytona", "sandbox": "dt-1", "local_budget_usd": 85.0}
    security.save_credentials("daytona-dt-cap", {"api_key": "dtn_cap_key"})
    dt_drv = DaytonaProvider()
    ledger.record_usage("daytona", {"month": "2020-01", "est_usd": 40.0})
    assert dt_drv.budget_status(dt_lane)["ok"] is True
    assert dt_drv.budget_status(dt_lane)["used"] == 40.0
    assert dt_drv.check_ready(dt_lane) == (True, "ready", "dt-1")
    ledger.record_usage("daytona", {"est_usd": 46.0})
    assert dt_drv.budget_status(dt_lane)["ok"] is False
    ok_dt, reason_dt, inst_dt = dt_drv.check_ready(dt_lane)
    assert ok_dt is False and "spend cap" in reason_dt and inst_dt is None

    # 3. Simular lifetime credit cap (includes prior-month usage)
    sim_lane = {"id": "sim-cap", "provider": "simular", "box": "main", "local_budget_credits": 4500.0}
    security.save_credentials("simular-sim-cap", {"api_key": "sbx_cap_key"})
    sim_drv = SimularBoxProvider()
    ledger.record_usage("simular", {"month": "2020-01", "est_credits": 2000.0})
    assert sim_drv.budget_status(sim_lane)["ok"] is True
    assert sim_drv.budget_status(sim_lane)["used"] == 2000.0
    assert sim_drv.check_ready(sim_lane) == (True, "ready", "main")
    ledger.record_usage("simular", {"est_credits": 2500.0})
    assert sim_drv.budget_status(sim_lane)["ok"] is False
    ok_sim, reason_sim, inst_sim = sim_drv.check_ready(sim_lane)
    assert ok_sim is False and "credit cap" in reason_sim and inst_sim is None

    # 4. Codespaces monthly core-hr cap (ignores prior-month usage)
    monkeypatch.setattr("boxlane.providers.codespaces._gh_bin", lambda: "/usr/bin/gh")
    cs_lane = {"id": "cs-cap", "provider": "codespaces", "repo": "org/dev", "monthly_core_hrs_cap": 108.0}
    cs_drv = CodespacesProvider()
    ledger.record_usage("codespaces", {"month": "2020-01", "core_hrs": 300.0})
    assert cs_drv.budget_status(cs_lane)["used"] == 0.0
    assert cs_drv.budget_status(cs_lane)["ok"] is True
    assert cs_drv.check_ready(cs_lane) == (True, "ready", "org/dev")
    ledger.record_usage("codespaces", {"core_hrs": 50.0})
    assert cs_drv.budget_status(cs_lane)["ok"] is True and cs_drv.budget_status(cs_lane)["used"] == 50.0
    ledger.record_usage("codespaces", {"core_hrs": 58.0})
    assert cs_drv.budget_status(cs_lane)["ok"] is False
    ok_cs, reason_cs, inst_cs = cs_drv.check_ready(cs_lane)
    assert ok_cs is False and "core-hr cap" in reason_cs and inst_cs is None


def test_instabox_check_ready_cooldown_runway_and_nonblocking_refresh(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("boxlane.providers.instabox._instabox_bin", lambda: "/usr/bin/instabox")
    drv = InstaBoxProvider()
    lane = {"id": "ib-rw", "provider": "instabox", "box": "worker-1", "min_runway_min": 10}
    payload_box: dict[str, Any] = {"data": {}}

    def fake_get(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload_box["data"]), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_get)

    def _clear_cache() -> None:
        with InstaBoxProvider._cache_lock:
            InstaBoxProvider._info_cache.clear()
            InstaBoxProvider._refreshing.clear()

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    future_iso = (now_utc + datetime.timedelta(minutes=15)).isoformat().replace("+00:00", "Z")
    past_iso = (now_utc - datetime.timedelta(minutes=15)).isoformat().replace("+00:00", "Z")

    # 1. Active cooldown_until (Z suffix) & camelCase cooldownUntil
    for key in ("cooldown_until", "cooldownUntil"):
        _clear_cache()
        payload_box["data"] = {key: future_iso}
        assert drv.check_ready(lane) == (False, "cooldown active", None)

    # 2. Expired cooldown_until allows execution
    _clear_cache()
    payload_box["data"] = {"cooldown_until": past_iso, "remaining_minutes": 30}
    assert drv.check_ready(lane) == (True, "ready", "worker-1")

    # 3. remaining_minutes < min_runway_min blocks; >= allows
    _clear_cache()
    payload_box["data"] = {"remaining_minutes": 6.5}
    assert drv.check_ready(lane) == (False, "low runway (6.5m < 10m)", None)
    _clear_cache()
    payload_box["data"] = {"remaining_minutes": 12.0}
    assert drv.check_ready(lane) == (True, "ready", "worker-1")

    # 4. remaining_seconds fallback
    _clear_cache()
    payload_box["data"] = {"remaining_seconds": 300}
    assert drv.check_ready(lane) == (False, "low runway (5.0m < 10m)", None)

    # 5. max_runtime_minutes - runtime_minutes calculation
    _clear_cache()
    payload_box["data"] = {"max_runtime_minutes": 60, "runtime_minutes": 54}
    assert drv.check_ready(lane) == (False, "low runway (6.0m < 10m)", None)
    _clear_cache()
    payload_box["data"] = {"max_runtime_minutes": 60, "runtime_minutes": 20}
    assert drv.check_ready(lane) == (True, "ready", "worker-1")

    # 6. Non-blocking cold-cache probe & stale-cache background refresh (with deduplication)
    _clear_cache()
    lane_nb = {"id": "ib-nb", "provider": "instabox", "box": "worker-nb", "min_runway_min": 10}
    cache_key = ("ib-nb", "worker-nb", "")

    started_ev = threading.Event()
    release_ev = threading.Event()
    finished_ev = threading.Event()
    bg_calls = {"count": 0, "payload": {"remaining_minutes": 4.0}}

    def slow_get(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        bg_calls["count"] += 1
        started_ev.set()
        release_ev.wait(timeout=3.0)
        try:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(bg_calls["payload"]), stderr="")
        finally:
            finished_ev.set()

    monkeypatch.setattr(subprocess, "run", slow_get)

    # Cold cache returns immediately with probing placeholder without blocking on slow_get
    t0 = time.monotonic()
    assert drv.check_ready(lane_nb, non_blocking=True) == (True, "ready", "worker-nb")
    assert (time.monotonic() - t0) < 0.5
    assert started_ev.wait(timeout=2.0)

    # Second cold non_blocking call while refresh is in-flight deduplicates (_refreshing)
    assert drv.check_ready(lane_nb, non_blocking=True) == (True, "ready", "worker-nb")
    assert bg_calls["count"] == 1

    release_ev.set()
    assert finished_ev.wait(timeout=2.0)
    # Wait briefly until cache entry is visible (stored right before thread removes _refreshing)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        with InstaBoxProvider._cache_lock:
            if cache_key in InstaBoxProvider._info_cache and cache_key not in InstaBoxProvider._refreshing:
                break
        time.sleep(0.01)

    # Subsequent call uses fresh cached data without spawning subprocess
    assert drv.check_ready(lane_nb, non_blocking=True) == (False, "low runway (4.0m < 10m)", None)
    assert bg_calls["count"] == 1

    # Backdate cache entry to make it stale -> non_blocking returns stale result immediately & triggers 1 bg refresh
    with InstaBoxProvider._cache_lock:
        ts_old, info_old, err_old = InstaBoxProvider._info_cache[cache_key]
        InstaBoxProvider._info_cache[cache_key] = (ts_old - 120.0, info_old, err_old)

    started_ev.clear()
    release_ev.clear()
    finished_ev.clear()
    bg_calls["payload"] = {"remaining_minutes": 30.0}

    assert drv.check_ready(lane_nb, non_blocking=True) == (False, "low runway (4.0m < 10m)", None)
    assert started_ev.wait(timeout=2.0)
    # Duplicate stale call while refresh in-flight still returns stale immediately without a 3rd subprocess
    assert drv.check_ready(lane_nb, non_blocking=True) == (False, "low runway (4.0m < 10m)", None)
    assert bg_calls["count"] == 2

    release_ev.set()
    assert finished_ev.wait(timeout=2.0)
    deadline2 = time.monotonic() + 2.0
    while time.monotonic() < deadline2:
        with InstaBoxProvider._cache_lock:
            cur = InstaBoxProvider._info_cache.get(cache_key)
            if cur and cur[1] == {"remaining_minutes": 30.0} and cache_key not in InstaBoxProvider._refreshing:
                break
        time.sleep(0.01)

    assert drv.check_ready(lane_nb, non_blocking=True) == (True, "ready", "worker-nb")
    assert bg_calls["count"] == 2


def _read_usage_rows(provider: str) -> list[dict[str, Any]]:
    ufile = paths.usage_log_path(provider)
    if not ufile.is_file():
        return []
    return [json.loads(line) for line in ufile.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_modal_concurrency_env_precedence_lane_budget_and_template_watchdog(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    fake_home = pathlib.Path(os.environ["HOME"])
    (fake_home / ".modal.toml").write_text(
        '[work]\ntoken_id = "ak-work"\ntoken_secret = "as-work"\nactive = true\n\n'
        '[personal]\ntoken_id = "ak-pers"\ntoken_secret = "as-pers"\n',
        encoding="utf-8",
    )

    drv = ModalProvider()
    lane_toml = {"id": "modal-toml-lane", "provider": "modal", "app_name": "boxlane-offload", "local_budget_usd_per_profile": 25.0}
    lane_explicit = {"id": "modal-cred-lane", "provider": "modal", "app_name": "boxlane-offload", "local_budget_usd_per_profile": 25.0}
    security.save_credentials("modal-modal-cred-lane", {"token_id": "ak-cred", "token_secret": "as-cred"})

    # 1. Per-lane budget_status isolates usage across each lane's own profiles
    monkeypatch.delenv("MODAL_TOKEN_ID", raising=False)
    monkeypatch.delenv("MODAL_TOKEN_SECRET", raising=False)
    ledger.record_usage("modal", {"profile": "default", "est_usd": 11.25})
    ledger.record_usage("modal", {"profile": "work", "est_usd": 7.5})
    ledger.record_usage("modal", {"profile": "personal", "est_usd": 2.5})

    bud_explicit = drv.budget_status(lane_explicit)
    bud_toml = drv.budget_status(lane_toml)
    assert bud_explicit["used"] == 11.25 and bud_explicit["cap"] == 25.0
    assert bud_toml["used"] == 10.0 and bud_toml["cap"] == 50.0

    # 2. Explicit env tokens (MODAL_TOKEN_ID / MODAL_TOKEN_SECRET) take precedence over ~/.modal.toml
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-env")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "as-env")
    monkeypatch.setenv("MODAL_PROFILE", "stale-prof")
    assert drv.instances(lane_toml) == ["default"]
    env_for_default = drv._modal_env(lane_toml, "default")
    assert env_for_default.get("MODAL_TOKEN_ID") == "ak-env"
    assert env_for_default.get("MODAL_TOKEN_SECRET") == "as-env"
    assert "MODAL_PROFILE" not in env_for_default

    # 3. Concurrent ModalProvider.run() using modal.Client overlaps outside _MODAL_ENV_LOCK
    cred_clients: list[tuple[str, str]] = []
    env_clients: list[dict[str, str | None]] = []
    hydrated_clients: list[Any] = []
    barrier = threading.Barrier(2, timeout=3.0)
    lock_held_during_gen: list[bool] = []

    class FakeClient:
        def __init__(self, tag: str):
            self.tag = tag

        @classmethod
        def from_credentials(cls, tok_id: str, tok_sec: str) -> "FakeClient":
            cred_clients.append((tok_id, tok_sec))
            # Zero os.environ mutation when using from_credentials
            assert os.environ.get("MODAL_PROFILE") == "stale-prof"
            return cls(f"cred:{tok_id}")

        @classmethod
        def from_env(cls) -> "FakeClient":
            env_clients.append({
                "MODAL_PROFILE": os.environ.get("MODAL_PROFILE"),
                "MODAL_TOKEN_ID": os.environ.get("MODAL_TOKEN_ID"),
                "MODAL_TOKEN_SECRET": os.environ.get("MODAL_TOKEN_SECRET"),
            })
            return cls(f"env:{os.environ.get('MODAL_PROFILE')}")

    class FakeConcurrentFn:
        def __init__(self) -> None:
            self.client: Any = None

        def hydrate(self, client: Any = None) -> None:
            self.client = client
            hydrated_clients.append(client)

        def remote_gen(self, tar_bytes: bytes, slug: str, script: str, pull_specs: Any, timeout: int):
            lock_held_during_gen.append(modal_provider_mod._MODAL_ENV_LOCK.locked())
            barrier.wait()
            yield ("out", f"ran-on-{self.client.tag}\n".encode("utf-8"))
            yield ("done", {"rc": 0, "artifacts": None})

    fake_modal = types.ModuleType("modal")
    fake_modal.Client = FakeClient  # type: ignore[attr-defined]
    fake_modal.Function = types.SimpleNamespace(from_name=lambda app, name: FakeConcurrentFn())  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "modal", fake_modal)

    proj = tmp_path / "modal-conc"
    proj.mkdir()
    (proj / "app.py").write_text("print(1)\n", encoding="utf-8")

    results: list[Any] = [None, None]
    errors: list[BaseException] = []

    def _worker(idx: int, lane_arg: dict[str, Any], inst: str) -> None:
        try:
            results[idx] = drv.run(lane_arg, RunRequest(cmd="pytest", workdir=proj, capture_output=True), instance=inst)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    t1 = threading.Thread(target=_worker, args=(0, lane_explicit, "default"))
    t2 = threading.Thread(target=_worker, args=(1, lane_explicit, "default"))
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert not errors
    assert all(r is not None and r.rc == 0 for r in results)
    assert cred_clients == [("ak-cred", "as-cred"), ("ak-cred", "as-cred")]
    assert len(hydrated_clients) == 2
    assert lock_held_during_gen == [False, False]
    assert os.environ.get("MODAL_PROFILE") == "stale-prof"

    # Also verify Client.from_env() path overlaps concurrently for ~/.modal.toml profile
    monkeypatch.delenv("MODAL_TOKEN_ID", raising=False)
    monkeypatch.delenv("MODAL_TOKEN_SECRET", raising=False)
    barrier = threading.Barrier(2, timeout=3.0)
    lock_held_during_gen.clear()
    results = [None, None]
    t3 = threading.Thread(target=_worker, args=(0, lane_toml, "work"))
    t4 = threading.Thread(target=_worker, args=(1, lane_toml, "work"))
    t3.start()
    t4.start()
    t3.join(timeout=5.0)
    t4.join(timeout=5.0)
    assert not errors
    assert all(r is not None and r.rc == 0 for r in results)
    assert len(env_clients) == 2
    assert all(ec["MODAL_PROFILE"] == "work" and ec["MODAL_TOKEN_ID"] is None for ec in env_clients)
    assert lock_held_during_gen == [False, False]
    assert os.environ.get("MODAL_PROFILE") == "stale-prof"

    # 4. MODAL_APP_TEMPLATE uses filter="data" and enforces timeout watchdog -> rc=124 on silent hang
    rendered = MODAL_APP_TEMPLATE.format(app_name="test-app", volume_name="test-vol")
    assert 'filter="data"' in rendered
    assert "threading.Timer" in rendered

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
            pass

    stub_modal = types.ModuleType("modal")
    stub_modal.App = _StubApp  # type: ignore[attr-defined]
    stub_modal.Volume = types.SimpleNamespace(from_name=lambda *a, **kw: _StubVol())  # type: ignore[attr-defined]
    stub_modal.Image = types.SimpleNamespace(debian_slim=lambda **kw: _StubImage())  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "modal", stub_modal)

    ns: dict[str, Any] = {}
    exec(compile(rendered, "<modal_app_template>", "exec"), ns)
    ns["CACHE_ROOT"] = str(tmp_path / "modal-cache")

    # Verify watchdog kills silent hanging command cleanly with rc=124
    recorded_waits: list[float] = []
    real_timer = threading.Timer

    class _FastTimer:
        def __init__(self, interval: float, fn: Any):
            recorded_waits.append(interval)
            self._inner = real_timer(0.15, fn)
            self.daemon = True

        def start(self) -> None:
            self._inner.daemon = self.daemon
            self._inner.start()

        def cancel(self) -> None:
            self._inner.cancel()

    fake_threading = types.SimpleNamespace(Event=threading.Event, Timer=_FastTimer)
    ns["threading"] = fake_threading
    t_hang = time.monotonic()
    events = list(ns["run_job"](b"", "hang", "sleep 30\n", None, 1))
    assert (time.monotonic() - t_hang) < 3.0
    assert recorded_waits == [10]
    done_ev = [p for k, p in events if k == "done"]
    assert len(done_ev) == 1 and done_ev[0]["rc"] == 124

    # Verify filter="data" blocks path-traversal tarball entries
    bad_buf = io.BytesIO()
    with tarfile.open(fileobj=bad_buf, mode="w:gz") as tf:
        ti = tarfile.TarInfo("../boxlane_traversal_escape.txt")
        payload = b"escaped"
        ti.size = len(payload)
        tf.addfile(ti, io.BytesIO(payload))
    with pytest.raises(Exception):
        list(ns["run_job"](bad_buf.getvalue(), "evil", "echo hi\n", None, 10))
    assert not pathlib.Path("/tmp/boxlane_traversal_escape.txt").exists()


def test_e2b_pause_prune_isolation_pagination_test_connection_and_timeout(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    proj = tmp_path / "e2b-proj"
    proj.mkdir()
    (proj / "a.txt").write_text("hello", encoding="utf-8")
    lane = {"id": "e2b-safe", "provider": "e2b", "sandboxes": ["sb-1", "sb-2"], "job_slots": 2, "browser_slots": 1}
    security.save_credentials("e2b-e2b-safe", {"api_key": "e2b_valid_key"})

    class TimeoutException(Exception):
        def __init__(self, msg: str = "timed out", stdout: str = "", stderr: str = ""):
            super().__init__(msg)
            self.stdout = stdout
            self.stderr = stderr

    pages_by_call: list[list[Any]] = []
    connected_ids: list[str] = []
    paused_ids: list[str] = []
    killed_ids: list[str] = []
    pruned_ids: list[str] = []
    fail_prune_for: set[str] = set()
    next_items_calls = 0
    exec_mode = {"kind": "timeout"}

    class FakePaginator:
        def __init__(self, pages: list[list[Any]], api_key: str):
            self._pages = [list(p) for p in pages]
            self._idx = 0
            self._api_key = api_key

        @property
        def has_next(self) -> bool:
            return self._idx < len(self._pages)

        def next_items(self) -> list[Any]:
            nonlocal next_items_calls
            next_items_calls += 1
            if self._api_key == "e2b_bad_key":
                raise RuntimeError("401 Unauthorized: invalid API key")
            if self._idx >= len(self._pages):
                return []
            batch = self._pages[self._idx]
            self._idx += 1
            return batch

    class FakeSandbox:
        def __init__(self, sid: str):
            self.sandbox_id = sid
            self.files = types.SimpleNamespace(write=lambda path, data: None)
            self.commands = self

        def run(self, cmd: str, timeout: int = 60, on_stdout: Any = None, on_stderr: Any = None) -> Any:
            if "rm -rf /srv/offload" in cmd or "find /srv/offload" in cmd:
                pruned_ids.append(self.sandbox_id)
                if self.sandbox_id in fail_prune_for:
                    raise RuntimeError("prune exec boom")
                return types.SimpleNamespace(exit_code=0, stdout="", stderr="")
            if "tar -xzf" in cmd:
                if exec_mode["kind"] == "sync_timeout":
                    raise TimeoutException("sync timed out")
                return types.SimpleNamespace(exit_code=0, stdout="", stderr="")
            if exec_mode["kind"] == "timeout":
                raise TimeoutException("command timed out", stdout="partial-out\n", stderr="partial-err\n")
            return types.SimpleNamespace(exit_code=0, stdout="ok\n", stderr="")

        def set_timeout(self, timeout: int) -> None:
            pass

        def beta_pause(self) -> None:
            paused_ids.append(self.sandbox_id)

        def kill(self) -> None:
            killed_ids.append(self.sandbox_id)

        @classmethod
        def list(cls, api_key: str = "", **kw: Any) -> FakePaginator:
            return FakePaginator(pages_by_call, api_key)

        @classmethod
        def connect(cls, sid: str, api_key: str = "", timeout: int = 60) -> "FakeSandbox":
            connected_ids.append(sid)
            return cls(sid)

        @classmethod
        def create(cls, **kw: Any) -> "FakeSandbox":
            return cls("sbx-created")

    fake_e2b = types.ModuleType("e2b")
    fake_e2b_exc = types.ModuleType("e2b.exceptions")
    fake_e2b_exc.TimeoutException = TimeoutException  # type: ignore[attr-defined]
    fake_e2b.Sandbox = FakeSandbox  # type: ignore[attr-defined]
    fake_e2b.exceptions = fake_e2b_exc  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "e2b", fake_e2b)
    monkeypatch.setitem(sys.modules, "e2b.exceptions", fake_e2b_exc)

    drv = E2BProvider()

    # 1. pause() paginates across multiple pages and NEVER touches foreign or other-lane sandboxes
    pages_by_call[:] = [
        [
            types.SimpleNamespace(sandbox_id="sbx-foreign", metadata={}, state="running"),
            types.SimpleNamespace(sandbox_id="sbx-foreign-none", metadata=None, state="running"),
            types.SimpleNamespace(sandbox_id="sbx-other-lane", metadata={"boxlane_name": "sb-other"}, state="running"),
            types.SimpleNamespace(sandbox_id="sbx-1", metadata={"boxlane_name": "sb-1"}, state="running"),
        ],
        [
            types.SimpleNamespace(sandbox_id="sbx-2", metadata={"boxlane_name": "sb-2"}, state="paused"),
            types.SimpleNamespace(sandbox_id="sbx-page2-foreign", metadata={}, state="running"),
        ],
    ]
    ok_p, msg_p = drv.pause(lane)
    assert ok_p is True and "sb-1" in msg_p
    assert connected_ids == ["sbx-1"]
    assert paused_ids == ["sbx-1"]
    assert killed_ids == []

    # 2. prune() ignores non-Boxlane sandboxes, paginates, and re-pauses woken paused sandboxes in finally:
    connected_ids.clear()
    paused_ids.clear()
    pruned_ids.clear()
    ok_pr, msg_pr = drv.prune(lane, prune_all=True)
    assert ok_pr is True and "sb-1" in msg_pr and "sb-2" in msg_pr
    assert connected_ids == ["sbx-1", "sbx-2"]
    assert pruned_ids == ["sbx-1", "sbx-2"]
    # Only sbx-2 (was_paused=True) is re-paused; sbx-1 was already running; foreign sandboxes untouched
    assert paused_ids == ["sbx-2"]

    # Even if prune exec raises on a paused sandbox, finally: still re-pauses it when idle
    connected_ids.clear()
    paused_ids.clear()
    pruned_ids.clear()
    fail_prune_for.add("sbx-2")
    ok_pr2, _ = drv.prune(lane, prune_all=False, instance="sb-2")
    assert ok_pr2 is True
    assert connected_ids == ["sbx-2"]
    assert paused_ids == ["sbx-2"]
    fail_prune_for.clear()

    # If a peer slot on sb-2 is busy during prune(), finally: must NOT re-pause sb-2
    peer_lease = slots.try_acquire_slot(
        lane_id="e2b-safe",
        provider="e2b",
        instance="sb-2",
        is_browser=False,
        job_slots=2,
        browser_slots=1,
        cwd=str(proj),
        cmd="pytest",
    )
    assert peer_lease is not None
    try:
        connected_ids.clear()
        paused_ids.clear()
        ok_pr3, _ = drv.prune(lane, prune_all=False, instance="sb-2")
        assert ok_pr3 is True
        assert connected_ids == ["sbx-2"]
        assert paused_ids == []
    finally:
        peer_lease.release()

    # 3. test_connection() consumes lazy Sandbox.list paginator and rejects invalid API keys
    next_items_calls = 0
    ok_good, _ = drv.test_connection(lane)
    assert ok_good is True and next_items_calls >= 1

    security.save_credentials("e2b-e2b-safe", {"api_key": "e2b_bad_key"})
    next_items_calls = 0
    ok_bad, err_bad = drv.test_connection(lane)
    assert ok_bad is False and "401" in err_bad and next_items_calls == 1
    security.save_credentials("e2b-e2b-safe", {"api_key": "e2b_valid_key"})

    # 4. Command TimeoutException -> rc=124, infra_error=False, partial output flushed, usage billed, breaker untripped
    paused_ids.clear()
    exec_mode["kind"] = "timeout"
    res_to = drv.run(lane, RunRequest(cmd="sleep 99", workdir=proj, capture_output=False), instance="sb-1")
    assert res_to.rc == 124
    assert res_to.infra_error is False
    assert res_to.reason == "command timed out"
    assert health.check("e2b:e2b-safe:sb-1")[0] is True
    cap = capsys.readouterr()
    assert "partial-out\n" in cap.out
    assert "partial-err\n" in cap.err
    rows = _read_usage_rows("e2b")
    assert len(rows) == 1 and rows[0]["rc"] == 124 and rows[0]["sandbox"] == "sb-1"
    assert "sbx-1" in paused_ids

    # 5. Sync TimeoutException -> EXIT_INFRA_UNAVAILABLE, infra_error=True, breaker tripped
    exec_mode["kind"] = "sync_timeout"
    res_sync_to = drv.run(lane, RunRequest(cmd="echo hi", workdir=proj, capture_output=True), instance="sb-1")
    assert res_sync_to.rc == EXIT_INFRA_UNAVAILABLE
    assert res_sync_to.infra_error is True
    assert health.check("e2b:e2b-safe:sb-1")[0] is False


def test_daytona_enum_state_bash_heredoc_timeout_and_prune_finally(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    proj = tmp_path / "dt-proj"
    proj.mkdir()
    (proj / "app.py").write_text("print(1)\n", encoding="utf-8")
    lane = {"id": "dt-r2", "provider": "daytona", "sandbox": "dt-1", "job_slots": 2, "browser_slots": 1}
    security.save_credentials("daytona-dt-r2", {"api_key": "dtn_r2_key"})

    class SandboxState(enum.Enum):
        STARTED = "started"
        STOPPED = "stopped"

    class DaytonaTimeoutError(Exception):
        def __init__(self, msg: str = "timed out", result: str = ""):
            super().__init__(msg)
            self.result = result

    starts = 0
    stops = 0
    seen_cmds: list[str] = []
    mode = {"state": SandboxState.STARTED, "exec": "ok"}

    class FakeSB:
        name = "dt-1"

        def __init__(self) -> None:
            self.state = mode["state"]
            self.fs = types.SimpleNamespace(upload_file=lambda data, path: None)
            self.process = self

        def exec(self, cmd: str, timeout: int = 60) -> Any:
            seen_cmds.append(cmd)
            if "tar -xzf" in cmd:
                if mode["exec"] == "sync_timeout":
                    raise DaytonaTimeoutError("sync timed out")
                return types.SimpleNamespace(exit_code=0, result="")
            if "rm -rf /srv/offload" in cmd or "find /srv/offload" in cmd:
                if mode["exec"] == "prune_boom":
                    raise RuntimeError("prune failed")
                return types.SimpleNamespace(exit_code=0, result="")
            if mode["exec"] == "cmd_timeout":
                raise DaytonaTimeoutError("command timed out", result="dt-partial\n")
            return types.SimpleNamespace(exit_code=0, result="dt-ok\n")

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
    fake_daytona.DaytonaTimeoutError = DaytonaTimeoutError  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "daytona", fake_daytona)

    drv = DaytonaProvider()

    # 1. Enum SandboxState.STARTED skips api.start() AND exec wraps script in bash -s heredoc
    res = drv.run(lane, RunRequest(cmd="echo ok", workdir=proj, no_sync=True, capture_output=True), instance="dt-1")
    assert res.rc == 0
    assert starts == 0
    assert stops == 1
    assert len(seen_cmds) == 1
    wrapped = seen_cmds[0]
    assert wrapped.startswith("bash -s <<'__BOXLANE_SCRIPT_")
    # Execute wrapped heredoc via POSIX /bin/sh to verify set -uo pipefail runs under bash (not dash)
    sh_test_script = wrapped.replace(f"/srv/offload/{sync.slugify_project(proj)}", str(tmp_path / "sh-dir"))
    p_sh = subprocess.run(["/bin/sh", "-c", sh_test_script], capture_output=True, text=True, check=False)
    assert p_sh.returncode == 0, p_sh.stderr
    assert "ok" in p_sh.stdout

    # 2. Command timeout -> rc=124, infra_error=False, usage recorded, breaker untripped, sandbox stopped
    mode["state"] = SandboxState.STOPPED
    mode["exec"] = "cmd_timeout"
    res_to = drv.run(lane, RunRequest(cmd="sleep 99", workdir=proj, no_sync=True, capture_output=True), instance="dt-1")
    assert res_to.rc == 124
    assert res_to.infra_error is False
    assert res_to.reason == "command timed out"
    assert res_to.stdout == "dt-partial\n"
    assert health.check("daytona:dt-r2:dt-1")[0] is True
    assert starts == 1
    assert stops == 2
    dt_rows = _read_usage_rows("daytona")
    assert any(r["rc"] == 124 for r in dt_rows)

    # 3. Sync timeout -> EXIT_INFRA_UNAVAILABLE, infra_error=True, breaker tripped
    mode["exec"] = "sync_timeout"
    res_sync_to = drv.run(lane, RunRequest(cmd="echo hi", workdir=proj, capture_output=True), instance="dt-1")
    assert res_sync_to.rc == EXIT_INFRA_UNAVAILABLE
    assert res_sync_to.infra_error is True
    assert health.check("daytona:dt-r2:dt-1")[0] is False

    # 4. prune() stops sandbox in finally: even when sb.process.exec raises, and respects Enum STARTED state
    starts = 0
    stops = 0
    mode["state"] = SandboxState.STOPPED
    mode["exec"] = "prune_boom"
    ok_pr, err_pr = drv.prune(lane, prune_all=True)
    assert ok_pr is False and "prune failed" in err_pr
    assert starts == 1 and stops == 1

    starts = 0
    stops = 0
    mode["state"] = SandboxState.STARTED
    mode["exec"] = "ok"
    ok_pr2, _ = drv.prune(lane, prune_all=False)
    assert ok_pr2 is True
    assert starts == 0 and stops == 0


def test_simular_sync_sentinel_timeout_billing_and_prune_hibernate(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    proj = tmp_path / "sim-r2"
    proj.mkdir()
    (proj / "a.txt").write_text("hi", encoding="utf-8")
    lane = {"id": "sim-r2", "provider": "simular", "box": "main", "max_timeout_sec": 1200, "credits_per_hour": 200.0}
    security.save_credentials("simular-sim-r2", {"api_key": "sbx_r2_key"})

    hibernated = 0
    exec_called = 0
    mode = {"sync": "bad_rc", "exec": "timeout_exc"}

    def fake_mcp(api_key: str, tool_name: str, arguments: dict[str, Any], timeout: int = 120) -> tuple[bool, Any]:
        nonlocal hibernated, exec_called
        if tool_name == "box_ensure":
            return True, {"ok": True}
        if tool_name == "box_hibernate":
            hibernated += 1
            return True, {"ok": True}
        cmd = arguments["command"]
        if "__BOXLANE_SYNC_RC__=" in cmd:
            if mode["sync"] == "bad_rc":
                return True, {"content": [{"text": "tar: invalid gzip\n__BOXLANE_SYNC_RC__=2\n"}]}
            if mode["sync"] == "missing_sentinel":
                return True, {"content": [{"text": "killed"}]}
            return True, {"content": [{"text": "\n__BOXLANE_SYNC_RC__=0\n"}]}
        if "__BOXLANE_RC__=" in cmd:
            exec_called += 1
            if mode["exec"] == "timeout_exc":
                raise TimeoutError("read timed out")
            if mode["exec"] == "timeout_msg":
                return False, "Shell command timed out after 10s"
            if mode["exec"] == "timeout_504":
                return False, "HTTP 504: Gateway Timeout"
            return True, {"content": [{"text": "ok\n__BOXLANE_RC__=0\n"}]}
        if "rm -rf /workspace/offload" in cmd or "find /workspace/offload" in cmd:
            if mode.get("prune_fail"):
                return False, "prune error"
            return True, {"content": [{"text": ""}]}
        return True, {"content": [{"text": ""}]}

    monkeypatch.setattr("boxlane.providers.simular._mcp_call", fake_mcp)
    drv = SimularBoxProvider()

    # 1. Sync non-zero __BOXLANE_SYNC_RC__ caught even when MCP shell returns ok_s=True
    res_sync = drv.run(lane, RunRequest(cmd="echo hi", workdir=proj, capture_output=True), instance="main")
    assert res_sync.rc == EXIT_INFRA_UNAVAILABLE
    assert res_sync.infra_error is True
    assert exec_called == 0
    assert health.check("simular:sim-r2:main")[0] is False
    assert hibernated == 1

    # Missing sentinel during sync also fails as infra error
    health.reset("simular:sim-r2:main")
    mode["sync"] = "missing_sentinel"
    res_sync2 = drv.run(lane, RunRequest(cmd="echo hi", workdir=proj, capture_output=True), instance="main")
    assert res_sync2.rc == EXIT_INFRA_UNAVAILABLE
    assert res_sync2.infra_error is True
    assert health.check("simular:sim-r2:main")[0] is False
    assert hibernated == 2

    # 2. Command timeout via TimeoutError -> rc=124, infra_error=False, usage recorded, breaker untripped
    health.reset("simular:sim-r2:main")
    mode["sync"] = "ok"
    mode["exec"] = "timeout_exc"
    res_to1 = drv.run(lane, RunRequest(cmd="sleep 99", workdir=proj, no_sync=True, timeout_sec=10), instance="main")
    assert res_to1.rc == 124
    assert res_to1.infra_error is False
    assert res_to1.reason == "command timed out"
    assert health.check("simular:sim-r2:main")[0] is True
    assert hibernated == 3

    # 3. Command timeout via MCP "timed out" message -> rc=124, infra_error=False, usage recorded, breaker untripped
    mode["exec"] = "timeout_msg"
    res_to2 = drv.run(lane, RunRequest(cmd="sleep 99", workdir=proj, no_sync=True, timeout_sec=10), instance="main")
    assert res_to2.rc == 124
    assert res_to2.infra_error is False
    assert health.check("simular:sim-r2:main")[0] is True
    assert hibernated == 4

    sim_rows = _read_usage_rows("simular")
    assert len(sim_rows) == 2 and all(r["rc"] == 124 for r in sim_rows)

    # HTTP 504 Gateway Timeout is an infra error, not a user command timeout
    mode["exec"] = "timeout_504"
    res_504 = drv.run(lane, RunRequest(cmd="echo hi", workdir=proj, no_sync=True), instance="main")
    assert res_504.rc == EXIT_INFRA_UNAVAILABLE
    assert res_504.infra_error is True
    assert health.check("simular:sim-r2:main")[0] is False
    assert hibernated == 5

    # 4. prune() always hibernates idle box in finally: (both on success and failure)
    ok_pr, _ = drv.prune(lane, prune_all=True)
    assert ok_pr is True and hibernated == 6
    mode["prune_fail"] = True
    ok_pr2, _ = drv.prune(lane, prune_all=False)
    assert ok_pr2 is False and hibernated == 7


def test_phase_aware_timeouts_and_ssh_fast_fail_pull(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    proj = tmp_path / "phase-proj"
    proj.mkdir()
    (proj / "main.py").write_text("print(1)\n", encoding="utf-8")

    # 1. Freestyle: start / fs-write / sync timeouts -> EXIT_INFRA_UNAVAILABLE + breaker tripped;
    #    user command timeout -> rc=124 + usage recorded + breaker untripped
    monkeypatch.setattr("boxlane.providers.freestyle._freestyle_bin", lambda: "/usr/local/bin/freestyle")
    fs_lane = {"id": "fs-phase", "provider": "freestyle", "vms": ["vm-1"], "max_timeout_sec": 1200}
    security.save_credentials("freestyle-fs-phase", {"api_key": "fs_phase_key"})
    fs_drv = FreestyleProvider()

    for fail_phase in ("start", "fs_write", "sync"):
        health.reset("freestyle:fs-phase:vm-1")
        seen_local_tars: list[str] = []

        def fake_fs_phase(cmd: list[str], _phase: str = fail_phase, _tars: list[str] = seen_local_tars, **kw: Any) -> subprocess.CompletedProcess[Any]:
            if _phase == "start" and cmd[1:3] == ["vm", "start"]:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=60)
            if cmd[1:4] == ["vm", "fs", "write"]:
                _tars.append(cmd[6])
                if _phase == "fs_write":
                    raise subprocess.TimeoutExpired(cmd=cmd, timeout=140)
            if _phase == "sync" and cmd[1:3] == ["vm", "exec"] and "tar -xzf" in cmd[-1]:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=140)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(subprocess, "run", fake_fs_phase)
        r = fs_drv.run(fs_lane, RunRequest(cmd="pytest", workdir=proj), instance="vm-1")
        assert r.rc == EXIT_INFRA_UNAVAILABLE, fail_phase
        assert r.infra_error is True, fail_phase
        assert health.check("freestyle:fs-phase:vm-1")[0] is False, fail_phase
        for t in seen_local_tars:
            assert not pathlib.Path(t).exists()

    health.reset("freestyle:fs-phase:vm-1")

    def fake_fs_cmd_to(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[Any]:
        if cmd[1:3] == ["vm", "exec"] and "tar -xzf" not in cmd[-1]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_fs_cmd_to)
    r_fs_to = fs_drv.run(fs_lane, RunRequest(cmd="sleep 99", workdir=proj, timeout_sec=10), instance="vm-1")
    assert r_fs_to.rc == 124
    assert r_fs_to.infra_error is False
    assert health.check("freestyle:fs-phase:vm-1")[0] is True
    fs_rows = _read_usage_rows("freestyle")
    assert len(fs_rows) == 1 and fs_rows[0]["rc"] == 124 and fs_rows[0]["vm"] == "vm-1"

    # 2. Codespaces: create / sync timeouts -> EXIT_INFRA_UNAVAILABLE + breaker tripped;
    #    user command timeout -> rc=124 + usage recorded + breaker untripped
    monkeypatch.setattr("boxlane.providers.codespaces._gh_bin", lambda: "/usr/bin/gh")
    cs_lane = {"id": "cs-phase", "provider": "codespaces", "repo": "org/dev", "machine": "standardLinux32gb"}
    cs_drv = CodespacesProvider()

    def fake_cs_create_to(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[Any]:
        if cmd[1:3] == ["cs", "list"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="[]", stderr="")
        if cmd[1:3] == ["cs", "create"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=180)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_cs_create_to)
    r_cs_cr = cs_drv.run(cs_lane, RunRequest(cmd="pytest", workdir=proj))
    assert r_cs_cr.rc == EXIT_INFRA_UNAVAILABLE and r_cs_cr.infra_error is True
    assert health.check("codespaces:cs-phase")[0] is False

    health.reset("codespaces:cs-phase")

    def fake_cs_sync_to(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[Any]:
        if cmd[1:3] == ["cs", "list"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps([{"name": "cs-1", "state": "Available"}]), stderr="")
        if "tar -xzf" in cmd[-1]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=140)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_cs_sync_to)
    r_cs_sy = cs_drv.run(cs_lane, RunRequest(cmd="pytest", workdir=proj))
    assert r_cs_sy.rc == EXIT_INFRA_UNAVAILABLE and r_cs_sy.infra_error is True
    assert health.check("codespaces:cs-phase")[0] is False

    health.reset("codespaces:cs-phase")

    def fake_cs_cmd_to(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[Any]:
        if cmd[1:3] == ["cs", "list"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps([{"name": "cs-1", "state": "Available"}]), stderr="")
        if cmd[-2:] == ["bash", "-s"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_cs_cmd_to)
    r_cs_to = cs_drv.run(cs_lane, RunRequest(cmd="sleep 99", workdir=proj, timeout_sec=10))
    assert r_cs_to.rc == 124 and r_cs_to.infra_error is False
    assert health.check("codespaces:cs-phase")[0] is True
    cs_rows = _read_usage_rows("codespaces")
    assert len(cs_rows) == 1 and cs_rows[0]["rc"] == 124 and cs_rows[0]["codespace"] == "cs-1"

    # 3. InstaBox: sync timeout -> EXIT_INFRA_UNAVAILABLE + breaker tripped; exec timeout -> rc=124 + untripped
    monkeypatch.setattr("boxlane.providers.instabox._instabox_bin", lambda: "/usr/bin/instabox")
    ib_lane = {"id": "ib-phase", "provider": "instabox", "box": "worker-p"}
    ib_drv = InstaBoxProvider()

    def fake_ib_sync_to(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[Any]:
        if "tar -xzf" in cmd[-1]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=140)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_ib_sync_to)
    r_ib_sy = ib_drv.run(ib_lane, RunRequest(cmd="pytest", workdir=proj))
    assert r_ib_sy.rc == EXIT_INFRA_UNAVAILABLE and r_ib_sy.infra_error is True
    assert health.check("instabox:ib-phase:worker-p")[0] is False

    health.reset("instabox:ib-phase:worker-p")

    def fake_ib_cmd_to(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[Any]:
        if cmd[-2:] == ["bash", "-s"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_ib_cmd_to)
    r_ib_to = ib_drv.run(ib_lane, RunRequest(cmd="sleep 99", workdir=proj, timeout_sec=10))
    assert r_ib_to.rc == 124 and r_ib_to.infra_error is False
    assert health.check("instabox:ib-phase:worker-p")[0] is True

    # 4. SSH: sync timeout -> EXIT_INFRA_UNAVAILABLE + breaker tripped;
    #    exit 255 -> skips artifact pull subprocess immediately;
    #    successful pull uses sync.build_pull_pack_cmd(..., base64_output=False)
    ssh_lane = {"id": "ssh-phase", "provider": "ssh", "host": "10.0.0.9", "user": "ubuntu"}
    ssh_drv = SSHProvider()

    def fake_ssh_sync_to(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[Any]:
        if "tar -xzf" in cmd[-1]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=120)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_ssh_sync_to)
    r_ssh_sy = ssh_drv.run(ssh_lane, RunRequest(cmd="pytest", workdir=proj))
    assert r_ssh_sy.rc == EXIT_INFRA_UNAVAILABLE and r_ssh_sy.infra_error is True
    assert health.check("ssh:ssh-phase")[0] is False

    # Exit 255 skips artifact pull completely
    health.reset("ssh:ssh-phase")
    ssh_255_calls: list[list[str]] = []

    def fake_ssh_255(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[Any]:
        ssh_255_calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 255, stdout=b"", stderr=b"Connection closed")

    monkeypatch.setattr(subprocess, "run", fake_ssh_255)
    r_ssh_255 = ssh_drv.run(
        ssh_lane,
        RunRequest(cmd="pytest", workdir=proj, no_sync=True, pull_specs=["out.txt:pulled/out.txt"]),
    )
    assert r_ssh_255.rc == EXIT_INFRA_UNAVAILABLE and r_ssh_255.infra_error is True
    assert health.check("ssh:ssh-phase")[0] is False
    assert len(ssh_255_calls) == 1

    # Successful pull uses sync.build_pull_pack_cmd(remote_dir, specs, base64_output=False)
    health.reset("ssh:ssh-phase")
    pull_buf = io.BytesIO()
    with tarfile.open(fileobj=pull_buf, mode="w:gz") as tf:
        ti = tarfile.TarInfo("pull_0")
        payload = b"ssh-pulled-artifact"
        ti.size = len(payload)
        tf.addfile(ti, io.BytesIO(payload))
    pull_tar_bytes = pull_buf.getvalue()

    pack_calls: list[tuple[str, list[tuple[str, str]], bool]] = []
    real_build_pull = sync.build_pull_pack_cmd

    def spy_build_pull(remote_dir: str, specs: list[tuple[str, str]], *, base64_output: bool = False) -> str:
        pack_calls.append((remote_dir, list(specs), base64_output))
        return real_build_pull(remote_dir, specs, base64_output=base64_output)

    monkeypatch.setattr(sync, "build_pull_pack_cmd", spy_build_pull)
    ssh_pull_cmds: list[list[str]] = []

    def fake_ssh_ok_pull(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[Any]:
        ssh_pull_cmds.append(list(cmd))
        if cmd[-2:] == ["bash", "-s"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"ok\n", stderr=b"")
        return subprocess.CompletedProcess(cmd, 0, stdout=pull_tar_bytes, stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_ssh_ok_pull)
    r_ssh_ok = ssh_drv.run(
        ssh_lane,
        RunRequest(cmd="echo ok", workdir=proj, no_sync=True, pull_specs=["out.txt:pulled/out.txt"], capture_output=True),
    )
    assert r_ssh_ok.rc == 0 and r_ssh_ok.infra_error is False
    assert len(pack_calls) == 1
    assert pack_calls[0][1] == [("out.txt", "pulled/out.txt")]
    assert pack_calls[0][2] is False
    assert len(ssh_pull_cmds) == 2
    expected_pack_cmd = real_build_pull(pack_calls[0][0], pack_calls[0][1], base64_output=False)
    assert ssh_pull_cmds[1][-1] == expected_pack_cmd
    assert (proj / "pulled" / "out.txt").read_bytes() == b"ssh-pulled-artifact"
