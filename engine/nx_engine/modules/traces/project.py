"""What ``traces`` keeps for a project, and what the time limits of `security` can delete."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import UTC, date, datetime, time

from nx_engine.contracts.projects import LineAction, LineBlocker, LineHolding
from nx_engine.contracts.security import DataKind, StoredItem
from nx_engine.contracts.traces import TraceFilter
from nx_engine.modules.traces.forgetting import Forgetting
from nx_engine.modules.traces.imports.work import Imports, ImportState
from nx_engine.modules.traces.reading import Reading


class TracesOfAProject:
    """The ``ProjectParticipant`` of this module."""

    module = "traces"

    def __init__(self, reading: Reading, forgetting: Forgetting, imports: Imports) -> None:
        self._reading = reading
        self._forgetting = forgetting
        self._imports = imports

    def project_blockers(self, project_id: str, action: LineAction) -> Sequence[LineBlocker]:
        return [
            LineBlocker(
                reason=f"The import of “{row.file_name}” has not ended.",
                next_step="Wait until it has ended, or cancel it.",
                job_id=row.job_id,
            )
            for row in self._imports.rows(project_id)
            if row.state == ImportState.RUNNING
        ]

    def project_holdings(self, project_id: str) -> Sequence[LineHolding]:
        stored = self._reading.counts(TraceFilter(project_id=project_id)).stored
        return [LineHolding(kind="traces of agents", count=stored)] if stored else []

    def delete_project(self, project_id: str) -> None:
        self._forgetting.delete_project(project_id)


class TraceKeeper:
    """The ``Keeper`` of this module. An item is one day of a project, because a list with every
    trace would be too long to read. Its time begins on that day."""

    module = "traces"
    kinds: Sequence[DataKind] = (DataKind.TRACE,)

    def __init__(self, forgetting: Forgetting) -> None:
        self._forgetting = forgetting

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Iterator[StoredItem]:
        if project_id is None:
            return
        for day, count in self._forgetting.days(project_id, moment):
            traces = "1 trace" if count == 1 else f"{count:,} traces"
            yield StoredItem(
                kind=kind,
                id=f"{project_id}/{day.isoformat()}",
                name=f"{traces} of {day.isoformat()}",
                project_id=project_id,
                since=datetime.combine(day, time(), UTC),
            )

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
        self._forgetting.delete_day(*_day_of(item))

    def left_of(self, item: StoredItem) -> Sequence[str]:
        count = self._forgetting.count_day(*_day_of(item))
        return [f"{count:,} of its traces in Agent traces."] if count else []


def _day_of(item: StoredItem) -> tuple[str, date]:
    project_id, day = item.id.rsplit("/", 1)
    return project_id, date.fromisoformat(day)
