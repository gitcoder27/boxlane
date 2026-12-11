"""Shared pytest fixtures isolating Boxlane config, state, locks, and home directory per test."""
from __future__ import annotations

import pathlib
import sys

from typing import Iterator

import pytest

SRC_DIR = pathlib.Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from boxlane.providers.instabox import InstaBoxProvider  # noqa: E402

_SCRUBBED_ENV_VARS = (
    "BOXLANE_ROUTING_CONFIG",
    "BOXLANE_EVENTS_LOG",
    "BOXLANE_HEALTH_FILE",
    "BOXLANE_HEALTH_LOCK",
    "E2B_API_KEY",
    "DAYTONA_API_KEY",
    "FREESTYLE_API_KEY",
    "SIMULAR_BOX_API_KEY",
    "MODAL_TOKEN_ID",
    "MODAL_TOKEN_SECRET",
    "MODAL_CONFIG_PATH",
    "MODAL_PROFILE",
    "GH_TOKEN",
    "INSTABOX_API_KEY",
    "INSTABOX_CONFIG_DIR",
    "BOXLANE_NO_OFFLOAD",
    "VPS_RESOURCE_GATE_NO_OFFLOAD",
    "BOXLANE_LOCAL_ONLY",
    "BOXLANE_AUTH_TOKEN",
)


def _clear_instabox_caches() -> None:
    with InstaBoxProvider._cache_lock:
        InstaBoxProvider._info_cache.clear()
        InstaBoxProvider._refreshing.clear()


@pytest.fixture(autouse=True)
def isolated_boxlane_env(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[pathlib.Path]:
    cfg_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    lock_dir = tmp_path / "locks"
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    monkeypatch.setenv("BOXLANE_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("BOXLANE_STATE_DIR", str(state_dir))
    monkeypatch.setenv("BOXLANE_LOCK_DIR", str(lock_dir))
    monkeypatch.setenv("HOME", str(fake_home))
    for var in _SCRUBBED_ENV_VARS:
        monkeypatch.delenv(var, raising=False)

    _clear_instabox_caches()
    try:
        yield tmp_path
    finally:
        _clear_instabox_caches()
