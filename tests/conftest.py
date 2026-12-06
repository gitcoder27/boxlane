"""Shared pytest fixtures isolating Boxlane config, state, locks, and home directory per test."""
from __future__ import annotations

import pathlib
import sys

import pytest

SRC_DIR = pathlib.Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


@pytest.fixture(autouse=True)
def isolated_boxlane_env(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    cfg_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    lock_dir = tmp_path / "locks"
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    monkeypatch.setenv("BOXLANE_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("BOXLANE_STATE_DIR", str(state_dir))
    monkeypatch.setenv("BOXLANE_LOCK_DIR", str(lock_dir))
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("BOXLANE_ROUTING_CONFIG", raising=False)
    monkeypatch.delenv("BOXLANE_EVENTS_LOG", raising=False)
    monkeypatch.delenv("BOXLANE_HEALTH_FILE", raising=False)
    monkeypatch.delenv("BOXLANE_HEALTH_LOCK", raising=False)
    return tmp_path
