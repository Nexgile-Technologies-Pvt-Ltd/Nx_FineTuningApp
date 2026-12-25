"""Who built, trained, changed or wrote what a gate is about (REG-5).

The activity log is the one place that knows it for every module. It cannot be changed, and it
names each person by their ID.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

from nx_engine.contracts.datasets import Datasets, DatasetsError
from nx_engine.contracts.registry import GateMaker, GateRequest
from nx_engine.contracts.security import (
    Actor,
    ActorKind,
    Audit,
    AuditCategory,
    AuditEntry,
    AuditFilter,
)
from nx_engine.core.errors import NotAvailableError

_PAGE = 200

#: What somebody does with a dataset without changing what is in it. Everything else that the
#: log says about a dataset counts, so a new kind of change counts from its first day.
_CHANGES_NO_ROWS = frozenset(
    f"datasets.{action}"
    for action in (
        "version_exported",
        "version_deleted",
        "use_recorded",
        # A reviewer judges the work of others. Correcting a row is "row_edited", and counts.
        "review_started",
        "row_reviewed",
        "row_skipped",
        "check_judged",
    )
)
_NO_WORK = frozenset({AuditCategory.DATA_READ, AuditCategory.APPROVAL, AuditCategory.SECURITY})


@dataclass(frozen=True, slots=True, kw_only=True)
class Look:
    """One place in the log, and what the people there did."""

    did: str
    where: AuditFilter
    counts: Callable[[AuditEntry], bool]


class Makers:
    def __init__(self, audit: Audit, datasets: Datasets) -> None:
        self._audit = audit
        self._datasets = datasets

    def of(self, request: GateRequest) -> tuple[GateMaker, ...]:
        """For a gate whose owner says nothing more about it."""
        looks: list[Look] = []
        for subject in request.subjects:
            if subject.type == "dataset_version":
                looks += self.dataset(subject.id, "changed this dataset")
            elif subject.type != "model":
                # Whoever put a model into the catalogue did not choose it as a teacher. The
                # one who did asked for the decision.
                looks.append(_about(subject.type, subject.id))
        return self.find(looks)

    def dataset(self, version_id: str, did: str) -> Iterator[Look]:
        """The version, and the ones that it was made from."""
        seen: set[str] = set()
        current: str | None = version_id
        while current is not None and current not in seen:
            seen.add(current)
            yield Look(
                did=did,
                # An entry about a row or an import names the version in its details.
                where=AuditFilter(text=current),
                counts=lambda entry: (
                    entry.action.startswith("datasets.") and entry.action not in _CHANGES_NO_ROWS
                ),
            )
            try:
                current = self._datasets.get_version(current).parent_version_id
            except (DatasetsError, NotAvailableError):
                return

    def find(self, looks: Sequence[Look]) -> tuple[GateMaker, ...]:
        found: dict[Actor, list[str]] = {}
        for look in looks:
            for entry in self._entries(look.where):
                if entry.actor.kind is ActorKind.USER and look.counts(entry):
                    did = found.setdefault(entry.actor, [])
                    if look.did not in did:
                        did.append(look.did)
        return tuple(GateMaker(actor=actor, did=tuple(did)) for actor, did in found.items())

    def _entries(self, where: AuditFilter) -> Iterator[AuditEntry]:
        cursor = None
        while True:
            page = self._audit.search(where, cursor=cursor, limit=_PAGE)
            yield from page.entries
            cursor = page.next_cursor
            if cursor is None:
                return


def trained(run_id: str) -> Look:
    return Look(
        did="trained it",
        where=AuditFilter(object_id=run_id),
        counts=lambda entry: (
            entry.action.startswith(("training.", "distill."))
            # The app started this one, for the person who asked for a refresh.
            or entry.action == "monitoring.refresh_trained"
        ),
    )


def brought_in(version_id: str) -> Look:
    """For an import. The app registers the result of a run by itself."""
    return Look(
        did="brought it in",
        where=AuditFilter(object_type="model_version", object_id=version_id),
        counts=lambda entry: entry.action == "registry.version_registered",
    )


def tests(test_set_id: str) -> Look:
    return Look(
        did="changed its tests",
        where=AuditFilter(object_type="test_set", object_id=test_set_id),
        counts=lambda entry: entry.action.startswith("evaluation.test_set_"),
    )


def _about(type: str, id: str) -> Look:
    return Look(
        did=f"worked on this {type.replace('_', ' ')}",
        where=AuditFilter(object_id=id),
        counts=lambda entry: (
            entry.category not in _NO_WORK and not entry.action.startswith("registry.")
        ),
    )
