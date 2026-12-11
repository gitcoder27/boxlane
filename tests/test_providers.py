"""Unit tests for Boxlane provider drivers, remote sync, budgets, and runway checks."""
from __future__ import annotations

import base64
import datetime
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

from boxlane import health, ledger, security, slots, sync
from boxlane.health import EXIT_INFRA_UNAVAILABLE
from boxlane.providers.base import RunRequest
from boxlane.providers.codespaces import CodespacesProvider
from boxlane.providers.daytona import DaytonaProvider
from boxlane.providers.e2b import E2BProvider
from boxlane.providers.freestyle import FreestyleProvider
from boxlane.providers.instabox import InstaBoxProvider
from boxlane.providers.modal import ModalProvider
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
