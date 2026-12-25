"""Puts the cluster of this installation together, and finds out what the app knows of its runs."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence

from nx_engine.contracts.compute import ComputeError, Target, TargetNotFoundError
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Security
from nx_engine.contracts.training import Training
from nx_engine.core import db, registry
from nx_engine.modules.compute.cluster import settings as cluster_settings
from nx_engine.modules.compute.cluster.kube import Kube
from nx_engine.modules.compute.cluster.line import Identity, Lines
from nx_engine.modules.compute.cluster.queues import NO_UNIT
from nx_engine.modules.compute.cluster.service import Cluster, RunNote, RunNotes
from nx_engine.modules.compute.cluster.settings import ClusterSettingsError
from nx_engine.modules.compute.estimates.measured import Measurements
from nx_engine.modules.compute.packs.download import Downloader
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.runs.manager import Runs

log = logging.getLogger(__name__)


class MaybeCluster:
    """The cluster, or why there is none."""

    def __init__(self, found: Cluster | None, problem: ComputeError | None = None) -> None:
        self.found = found
        self._problem = problem

    def require(self) -> Cluster:
        if self._problem is not None:
            raise self._problem
        if self.found is None:
            raise TargetNotFoundError("This installation has no cluster for runs.")
        return self.found

    def targets(self) -> Sequence[Target]:
        if self.found is not None:
            return (self.found.target(),)
        return (Cluster.missing(self._problem),) if self._problem else ()

    def close(self) -> None:
        if self.found is not None:
            self.found.close()


def cluster(
    database: db.Database,
    security: Callable[[], Security],
    lists: PackLists,
    downloads: Downloader,
    notes: RunNotes,
) -> MaybeCluster:
    """Only the team server has one, and only when its administrator has set it up."""
    try:
        settings = cluster_settings.read()
    except ClusterSettingsError as error:
        return MaybeCluster(None, error)
    if settings is None:
        return MaybeCluster(None)
    return MaybeCluster(
        Cluster(
            settings,
            Kube(settings, security),
            Lines(settings.port, lambda: Identity.saved(security())),
            database.session,
            database.read_session,
            security,
            lists,
            downloads,
            notes,
        )
    )


class Owners:
    """The project of each run. It never changes, so nobody has to ask twice."""

    def __init__(self) -> None:
        self._known: dict[str, str] = {}

    def project(self, run_id: str) -> str | None:
        if run_id not in self._known:
            found = _project_of(run_id)
            if found is None:
                return None
            self._known[run_id] = found
        return self._known[run_id]


def _project_of(run_id: str) -> str | None:
    try:
        return registry.get(Training).get_run(run_id).project_id
    except Exception as error:
        # A run without a known project still trains.
        log.warning("The project of a run is not known (%s)", type(error).__name__)
        return None


def unit_of(run_id: str) -> str | None:
    """The business unit of the project of this run."""
    project_id = _project_of(run_id)
    return registry.get(Projects).get(project_id).business_unit if project_id else None


def notes(
    runs: Runs, measurements: Measurements, owners: Owners, run_ids: Sequence[str]
) -> Mapping[str, RunNote]:
    """What the app itself knows about these runs, beside what Kubernetes says."""
    found = {}
    for run_id, name, unit, priority in runs.in_queue(run_ids):
        left = runs.seconds_left(run_id)
        if left is None:
            left = measurements.expected_seconds(run_id)
        found[run_id] = RunNote(
            name=name,
            unit=unit or NO_UNIT,
            priority=priority,
            seconds_left=left,
            project_id=owners.project(run_id),
        )
    return found
