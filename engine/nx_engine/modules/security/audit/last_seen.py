"""Notice that an older copy of the workspace was put in place of the newer one.

The app keeps the number and the digest of the last entry in a small file beside the
workspaces. A restored backup has an older log. Then the log says so in a new entry, also when
the copy was not made with the app's own backup.

This is a help for honest people, not a protection: the file is as easy to change as the log.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from nx_engine.contracts.security import THE_APP, AuditCategory, AuditHead
from nx_engine.modules.security.audit.service import AuditService

_log = logging.getLogger(__name__)


class LastSeen:
    def __init__(self, file: Path, workspace_id: str, audit: AuditService) -> None:
        self._file = file
        self._workspace_id = workspace_id
        self._audit = audit

    def compare(self) -> None:
        """Call this when the workspace opens."""
        seen = self._read().get(self._workspace_id)
        if seen is not None and not self._audit.has(seen):
            head = self._audit.head()
            self._audit.record(
                "security.older_workspace_opened",
                "workspace",
                self._workspace_id,
                {
                    "last_entry_before": seen.number,
                    "last_entry_now": head.number if head else 0,
                    "digest_before": seen.digest,
                },
                category=AuditCategory.SYSTEM,
                actor=THE_APP,
            )
        self.save()

    def save(self) -> None:
        """Never raises. Without the note, only the next restored backup is not noticed."""
        try:
            head = self._audit.head()
            if head is None:
                return
            seen = {**self._read(), self._workspace_id: head}
            text = json.dumps(
                {name: {"number": h.number, "digest": h.digest} for name, h in seen.items()}
            )
            half = self._file.with_suffix(".tmp")
            half.write_text(text, encoding="utf-8")
            os.replace(half, self._file)
        except Exception as error:
            _log.warning("The end of the activity log was not noted (%s).", type(error).__name__)

    def _read(self) -> dict[str, AuditHead]:
        try:
            kept: Any = json.loads(self._file.read_text(encoding="utf-8"))
            return {
                str(name): AuditHead(number=int(head["number"]), digest=str(head["digest"]))
                for name, head in kept.items()
            }
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            _log.warning("The note of the last entry is not readable (%s).", type(error).__name__)
            return {}
