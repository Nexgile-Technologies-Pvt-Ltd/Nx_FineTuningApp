"""Opens the key of the server whose backup comes back, so that its files are encrypted as they were (E02.3).

The core may not depend on a module, so `core/restore.py` asks for this, and `__main__.py` puts both together.
"""

from __future__ import annotations

from pathlib import Path

from .core.artifacts import Cipher
from .core.restore import Copy, FilesKey
from .modules.security import key_service
from .modules.security.audit.service import AuditService
from .modules.security.egress.service import EgressService
from .modules.security.encryption import server_key
from .modules.security.encryption.held import HeldKey
from .modules.security.encryption.workspace import Files


def _open(copy: Copy, folder: Path) -> Cipher | None:
    """Return None when that server had no key, so its files were not encrypted."""
    if not server_key.history(copy):
        return None
    audit = AuditService(copy)
    opened = key_service.open_at_the_start(copy, audit, EgressService(sessions=copy, audit=audit))
    if opened is None or not server_key.encrypts_stored_files(copy):
        return None
    return Files(HeldKey(opened.key).for_files, folder)


KEY = FilesKey(
    frozenset({"security_settings", "security_egress_rules", "security_audit_head"}), _open
)
