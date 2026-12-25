"""What `monitoring` says to `projects` about a model line."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from nx_engine.contracts.monitoring import CheckState, LineWatch, WatchState
from nx_engine.contracts.projects import (
    ActiveRun,
    LineAction,
    LineBlocker,
    LineHolding,
    Stage,
    StageState,
    StageStatus,
)

if TYPE_CHECKING:
    from nx_engine.modules.monitoring.service import MonitoringService

_STATES = {
    WatchState.NO_LIVE_VERSION: StageState.WAITING,
    WatchState.OFF: StageState.NEEDS_ATTENTION,
    WatchState.NEEDS_ATTENTION: StageState.NEEDS_ATTENTION,
    WatchState.OVERDUE: StageState.NEEDS_ATTENTION,
    WatchState.NOT_CHECKED_YET: StageState.WAITING,
    WatchState.FINE: StageState.DONE,
}
_NEXT_STEPS = {
    WatchState.NO_LIVE_VERSION: "Release a version, and give it traffic.",
    WatchState.OFF: "Turn the checks on again.",
    WatchState.NEEDS_ATTENTION: "Open the alert.",
    WatchState.OVERDUE: "Open the checks of this model line.",
}


class MonitorStage:
    """Implements ``LineParticipant`` for the last stage."""

    module = "monitoring"
    stages = (Stage.MONITOR,)

    def __init__(self, service: MonitoringService) -> None:
        self._service = service

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        watch = self._service.watch(line_id)
        running = watch.running
        is_running = running is not None and running.state is CheckState.RUNNING
        needs_help = _STATES[watch.state] is StageState.NEEDS_ATTENTION
        return StageStatus(
            stage=stage,
            state=StageState.RUNNING if is_running and not needs_help else _STATES[watch.state],
            reason=watch.reason,
            next_step=_NEXT_STEPS.get(watch.state),
            screen_path=f"/monitoring/lines/{line_id}",
            active_runs=_active(watch),
        )

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        running = self._service.watch(line_id).running
        if running is None:
            return ()
        return (
            LineBlocker(
                reason=f"A check of {running.version_name} waits or runs.",
                next_step="Wait until it has ended, or stop its test run.",
            ),
        )

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        return tuple(
            LineHolding(kind=kind, count=count)
            for kind, count in self._service.count_for(line_id).items()
            if count
        )

    def delete_line(self, line_id: str) -> None:
        self._service.delete_line(line_id)


def _active(watch: LineWatch) -> tuple[ActiveRun, ...]:
    if watch.running is None:
        return ()
    return (
        ActiveRun(
            run_id=watch.running.run_id or watch.running.id,
            name=f"Check of {watch.running.version_name}",
            started_at=watch.running.started_at,
        ),
    )
