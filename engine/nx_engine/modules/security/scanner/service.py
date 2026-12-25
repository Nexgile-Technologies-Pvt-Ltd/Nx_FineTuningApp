"""Both looks at a file from outside, one after the other."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from nx_engine.contracts.security import (
    Audit,
    AuditResult,
    ScanReport,
    UnsafeFileError,
)
from nx_engine.modules.security.scanner import antivirus, content


class FileScanner:
    def __init__(
        self, audit: Audit, find: Callable[[], antivirus.Antivirus | None] = antivirus.find
    ) -> None:
        self._audit = audit
        self._find = find

    def check(self, files: Mapping[str, Path]) -> ScanReport:
        try:
            for name, path in files.items():
                content.look_at(name, path)
            program = self._find()
            if program is not None:
                # Weights are numbers, which was just made sure of, and are too large for it.
                small = [it for it in files.values() if it.stat().st_size <= content.MAX_TEXT]
                program.scan(small)
        except UnsafeFileError as error:
            self._audit.record(
                "security.file_refused",
                "file",
                "from-outside",
                details={"reason": error.code},
                result=AuditResult.REFUSED,
            )
            raise
        return ScanReport(files=len(files), antivirus=program.name if program else None)
