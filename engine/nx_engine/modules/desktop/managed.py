"""What the organisation has set on this computer, as the app hands it over.

The app reads it before the engine starts, because updates need it even when the engine does not start. It checks
each value (`apps/desktop/src/main/managed/`), so here it is only read. The engine of a server gets nothing.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any
from urllib.parse import urlsplit

from nx_engine.contracts.desktop import ManagedConnection, ManagedSettings
from nx_engine.contracts.security import EgressPurpose
from nx_engine.modules.desktop.servers.address import host_of, port_of
from nx_engine.modules.desktop.servers.calls import PURPOSE as TEAM_SERVER

VARIABLE = "NX_MANAGED_SETTINGS"
"""JSON. The app removes a variable of this name that comes from the user."""
NOTHING_ALLOWED = ManagedSettings(allowed_hosts=(), model_store="", team_server="")

_log = logging.getLogger(__name__)


def from_environment() -> ManagedSettings:
    text = os.environ.get(VARIABLE, "")
    if not text:
        return ManagedSettings()
    try:
        return _read(json.loads(text))
    except (ValueError, TypeError, KeyError):
        _log.error("The settings of the organisation cannot be read, so nothing is allowed.")
        return NOTHING_ALLOWED


def _read(said: dict[str, Any]) -> ManagedSettings:
    hosts = said["allowed_hosts"]
    store, server, updates = (
        _address(said[name]) for name in ("model_store", "team_server", "update_address")
    )
    wanted = (
        (updates, EgressPurpose.APP_UPDATE),
        (store, EgressPurpose.MODEL_DOWNLOAD),
        (server, TEAM_SERVER),
    )
    return ManagedSettings(
        allowed_hosts=None if hosts is None else tuple(str(host) for host in hosts),
        model_store=store,
        team_server=server,
        connections=tuple(
            ManagedConnection(host=host_of(address), port=port_of(address), purpose=purpose)
            for address, purpose in wanted
            if address
        ),
    )


def _address(value: Any) -> str | None:
    if value is None or value == "":
        return value  # type: ignore[no-any-return]
    if not isinstance(value, str) or not urlsplit(value).hostname:
        raise ValueError(value)
    return value
