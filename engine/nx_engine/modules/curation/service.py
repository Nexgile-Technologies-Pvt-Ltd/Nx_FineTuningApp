"""What `curation` does: the parts of this module, put together."""

from __future__ import annotations

from .models import RunRow
from .runs import RunKind, Runs
from .samples import Samples
from .screening import Screening


def create() -> CurationService:
    """Return the implementation of this module's contract. The registry calls this once."""
    return CurationService()


class CurationService:
    def __init__(self) -> None:
        self.runs = Runs()
        self.screening = Screening()
        self.samples = Samples(self.screening)

    def start_privacy_check(self, project_id: str) -> RunRow:
        """Look for personal data in every document that was not checked with these rules."""
        return self.runs.start(
            RunKind.PRIVACY,
            project_id,
            lambda progress: self.screening.check_all(project_id, progress),
        )
