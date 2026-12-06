"""Provider registry exposing all 10 built-in Boxlane drivers and their metadata catalog."""
from __future__ import annotations

from boxlane.providers.altare import AltareProvider
from boxlane.providers.base import ProviderDriver, ProviderMeta
from boxlane.providers.codespaces import CodespacesProvider
from boxlane.providers.daytona import DaytonaProvider
from boxlane.providers.e2b import E2BProvider
from boxlane.providers.freestyle import FreestyleProvider
from boxlane.providers.instabox import InstaBoxProvider
from boxlane.providers.local import LocalProvider
from boxlane.providers.modal import ModalProvider
from boxlane.providers.simular import SimularBoxProvider
from boxlane.providers.ssh import SSHProvider

_DRIVERS: dict[str, ProviderDriver] = {
    "ssh": SSHProvider(),
    "instabox": InstaBoxProvider(),
    "modal": ModalProvider(),
    "freestyle": FreestyleProvider(),
    "simular": SimularBoxProvider(),
    "codespaces": CodespacesProvider(),
    "altare": AltareProvider(),
    "e2b": E2BProvider(),
    "daytona": DaytonaProvider(),
    "local": LocalProvider(),
}

CATALOG_ORDER = [
    "ssh",
    "modal",
    "e2b",
    "daytona",
    "freestyle",
    "instabox",
    "codespaces",
    "simular",
    "altare",
    "local",
]


def get_driver(kind: str) -> ProviderDriver | None:
    return _DRIVERS.get(str(kind or "").strip().lower())


def list_drivers() -> list[ProviderDriver]:
    return [_DRIVERS[k] for k in CATALOG_ORDER]


def list_catalog() -> list[dict]:
    return [_DRIVERS[k].meta.to_dict() for k in CATALOG_ORDER]


def get_meta(kind: str) -> ProviderMeta | None:
    drv = get_driver(kind)
    return drv.meta if drv else None
