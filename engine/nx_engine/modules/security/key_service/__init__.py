"""Asks the key service of the customer for the key of a team server, and stops when it says no (ADM-5)."""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Final

from nx_engine.contracts.security import SecurityError, VaultUnavailableError
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.encryption import server_key
from nx_engine.modules.security.encryption.server_key import Master, Opened, ServerKeyError
from nx_engine.modules.security.key_service import settings
from nx_engine.modules.security.key_service.clients import CLIENTS
from nx_engine.modules.security.models import Sessions

_WAITS: Final = (2.0, 5.0)
"""Seconds between the tries at the start of the server (proposed). After that Kubernetes tries again."""


def masters(egress: EgressService) -> Sequence[Master]:
    """Everything in the secret of this server that can open its key. The first one locks it from now on."""
    services = settings.from_files()
    egress.for_this_server = settings.addresses(services)
    return [*(CLIENTS[it.kind](it, egress) for it in services), *server_key.from_file()]


def open_at_the_start(
    sessions: Sessions, audit: AuditService, egress: EgressService
) -> Opened | None:
    """The server does not start without its key, because nothing in it would work (NFR-7)."""
    for wait in (*_WAITS, None):
        try:
            return server_key.open_key(sessions, audit, masters(egress))
        except VaultUnavailableError as error:
            if wait is None:
                raise ServerKeyError(error.detail, next_step=error.next_step) from None
            time.sleep(wait)
        except ServerKeyError:
            raise
        except SecurityError as error:
            raise ServerKeyError(error.detail, next_step=error.next_step) from None
    raise AssertionError("unreachable")
