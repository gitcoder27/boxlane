"""Base ProviderDriver interface and shared metadata structures for Boxlane."""
from __future__ import annotations

import dataclasses
import pathlib
from typing import Any


@dataclasses.dataclass
class AuthField:
    key: str
    label: str
    kind: str = "secret"  # "secret" | "text" | "path" | "select"
    required: bool = True
    placeholder: str = ""
    help_text: str = ""
    env_var: str = ""


@dataclasses.dataclass
class ConfigField:
    key: str
    label: str
    kind: str = "text"  # "text" | "number" | "boolean" | "list"
    default: Any = None
    help_text: str = ""


@dataclasses.dataclass
class ProviderMeta:
    kind: str
    name: str
    tagline: str
    category: str  # "cloud-vm" | "serverless" | "sandbox" | "ssh" | "local"
    specs: str
    pricing: str
    docs_url: str
    supports_docker: bool
    supports_browser: bool
    default_max_timeout_sec: int
    default_job_slots: int = 2
    default_browser_slots: int = 1
    supports_provision: bool = False
    supports_pause: bool = False
    supports_prune: bool = False
    auth_fields: list[AuthField] = dataclasses.field(default_factory=list)
    config_fields: list[ConfigField] = dataclasses.field(default_factory=list)
    default_lane: dict[str, Any] = dataclasses.field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "name": self.name,
            "tagline": self.tagline,
            "category": self.category,
            "specs": self.specs,
            "pricing": self.pricing,
            "docs_url": self.docs_url,
            "supports_docker": self.supports_docker,
            "supports_browser": self.supports_browser,
            "default_max_timeout_sec": self.default_max_timeout_sec,
            "default_job_slots": self.default_job_slots,
            "default_browser_slots": self.default_browser_slots,
            "supports_provision": self.supports_provision,
            "supports_pause": self.supports_pause,
            "supports_prune": self.supports_prune,
            "auth_fields": [dataclasses.asdict(f) for f in self.auth_fields],
            "config_fields": [dataclasses.asdict(f) for f in self.config_fields],
            "default_lane": dict(self.default_lane),
        }


@dataclasses.dataclass
class RunRequest:
    cmd: str
    workdir: pathlib.Path
    is_browser: bool = False
    uses_docker: bool = False
    timeout_sec: int = 600
    install_mode: str = "auto"
    extra_env: list[str] = dataclasses.field(default_factory=list)
    extra_includes: list[str] = dataclasses.field(default_factory=list)
    pull_specs: list[str] = dataclasses.field(default_factory=list)
    no_sync: bool = False
    capture_output: bool = False


@dataclasses.dataclass
class RunResult:
    rc: int
    lane_id: str
    provider: str
    instance: str
    duration_sec: float
    stdout: str = ""
    stderr: str = ""
    infra_error: bool = False
    slot_busy: bool = False
    reason: str = ""
    skipped: list[dict[str, Any]] = dataclasses.field(default_factory=list)


class ProviderDriver:
    """Abstract base class implemented by every Boxlane compute provider."""

    meta: ProviderMeta

    def instances(self, lane: dict[str, Any]) -> list[str]:
        return [str(lane.get("id") or self.meta.kind)]

    def is_configured(self, lane: dict[str, Any]) -> tuple[bool, str]:
        return True, "ready"

    def budget_status(self, lane: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "label": "Unmetered", "used": None, "cap": None, "unit": "", "pct": None}

    def check_ready(
        self,
        lane: dict[str, Any],
        *,
        is_browser: bool = False,
        uses_docker: bool = False,
        cwd: str = "",
    ) -> tuple[bool, str, str | None]:
        """Return (can_accept_now, reason, chosen_instance)."""
        ok_cfg, cfg_reason = self.is_configured(lane)
        if not ok_cfg:
            return False, cfg_reason, None
        bud = self.budget_status(lane)
        if not bud.get("ok", True):
            return False, str(bud.get("reason") or "budget cap reached"), None
        insts = self.instances(lane)
        return True, "ready", insts[0] if insts else lane.get("id", self.meta.kind)

    def run(self, lane: dict[str, Any], req: RunRequest, *, instance: str | None = None) -> RunResult:
        raise NotImplementedError

    def test_connection(self, lane: dict[str, Any]) -> tuple[bool, str]:
        ok, reason = self.is_configured(lane)
        return ok, reason

    def pause(self, lane: dict[str, Any], *, instance: str | None = None, only_idle: bool = False) -> tuple[bool, str]:
        return False, f"{self.meta.name} does not support manual pause/hibernate"

    def prune(self, lane: dict[str, Any], *, prune_all: bool = False, instance: str | None = None) -> tuple[bool, str]:
        return False, f"{self.meta.name} does not support workspace pruning"

    def provision(self, lane: dict[str, Any]) -> tuple[bool, str]:
        return False, f"{self.meta.name} does not require automated provisioning"

    def status_details(self, lane: dict[str, Any]) -> dict[str, Any]:
        ok_cfg, cfg_reason = self.is_configured(lane)
        return {
            "configured": ok_cfg,
            "config_reason": cfg_reason,
            "instances": self.instances(lane),
            "budget": self.budget_status(lane),
        }
