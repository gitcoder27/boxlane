"""Altare always-on $0/mo lightweight SSH container provider (unit tests / typechecks / lint)."""
from __future__ import annotations

from typing import Any

from boxlane.providers.base import AuthField, ConfigField, ProviderMeta
from boxlane.providers.ssh import SSHProvider
from boxlane.security import load_credentials


class AltareProvider(SSHProvider):
    meta = ProviderMeta(
        kind="altare",
        name="Altare",
        tagline="Always-on $0/mo lightweight Debian SSH container for fast unit tests & typechecks",
        category="ssh",
        specs="1.25 vCPU / 4 GiB RAM / 20 GiB disk (no browser, no Docker)",
        pricing="$0/mo always-on free container",
        docs_url="https://altare.sh",
        supports_docker=False,
        supports_browser=False,
        default_max_timeout_sec=600,
        default_job_slots=1,
        default_browser_slots=0,
        supports_provision=True,
        supports_pause=False,
        supports_prune=True,
        auth_fields=[
            AuthField("host", "Altare SSH Host", "text", True, "node.altare.sh", "Hostname from your Altare panel"),
            AuthField("user", "SSH User", "text", True, "root", "SSH user"),
            AuthField("port", "SSH Port", "text", False, "22", "SSH port"),
            AuthField("identity_file", "Private Key Path", "path", False, "~/.ssh/id_ed25519", "Optional SSH key path"),
        ],
        config_fields=[
            ConfigField("remote_root", "Remote workspace root", "text", "/srv/offload"),
            ConfigField("job_slots", "Concurrent job slots", "number", 1),
            ConfigField("max_timeout_sec", "Max timeout (seconds)", "number", 600),
        ],
        default_lane={
            "id": "altare",
            "provider": "altare",
            "label": "Altare",
            "enabled": True,
            "host": "",
            "user": "root",
            "port": 22,
            "remote_root": "/srv/offload",
            "max_timeout_sec": 600,
            "supports_docker": False,
            "supports_browser": False,
            "browser_slots": 0,
            "job_slots": 1,
        },
    )

    def _creds(self, lane: dict[str, Any]) -> dict[str, Any]:
        return load_credentials(f"altare-{lane['id']}") or load_credentials("altare")
