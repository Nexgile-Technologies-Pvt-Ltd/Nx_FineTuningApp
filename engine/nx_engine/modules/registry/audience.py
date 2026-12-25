"""May everybody who can ask a model see what it learned from (DAT-12)?

`datasets` works that out, and a person can allow it there with a reason. The registry holds back a
version that never answered real users before. It never stops one that does: `monitoring` tells a
person then.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass

from nx_engine.contracts import datasets as data
from nx_engine.contracts.datasets import AudienceCheck, AudienceGap, Datasets, PartyKind
from nx_engine.contracts.registry import (
    TAKES_TRAFFIC,
    AudienceNotAllowedError,
    GateEvidence,
    ServeCheck,
    Version,
    VersionNotFoundError,
    VersionStatus,
)
from nx_engine.core.errors import NotAvailableError

#: These have answered real users, so nobody is asked again.
_HAS_ANSWERED = TAKES_TRAFFIC | {VersionStatus.ROLLBACK_TARGET}

NEXT_STEP = (
    "Open the dataset, and look at its audience. There you can choose who can ask the model, or allow "
    "it with a reason."
)


@dataclass(frozen=True, slots=True)
class _Asked:
    dataset_version_id: str
    check: AudienceCheck | None
    """None when the dataset is not there any more, so that nobody can look at its documents."""


class Audience:
    def __init__(self, datasets: Datasets, get: Callable[[str], Version]) -> None:
        self._datasets = datasets
        self._get = get

    def check(self, version_id: str) -> ServeCheck:
        """The sentences name no document, because they are kept in alerts and decisions, and the
        name of a file can be the name of a person."""
        reasons = dict.fromkeys(
            _sentence(gap)
            for asked in self._ask(version_id)
            if asked.check is not None and not asked.check.allowed
            for gap in asked.check.gaps
            if gap.override_id is None
        )
        return ServeCheck(
            version_id=version_id,
            allowed=not reasons,
            reasons=tuple(reasons),
            next_step=NEXT_STEP if reasons else None,
        )

    def before_the_first_answer(self, version: Version) -> ServeCheck:
        if version.status in _HAS_ANSWERED:
            return ServeCheck(version_id=version.id, allowed=True)
        return self.check(version.id)

    def require(self, version: Version) -> None:
        check = self.before_the_first_answer(version)
        if not check.allowed:
            raise AudienceNotAllowedError(" ".join(check.reasons), next_step=check.next_step)

    def evidence(self, version_id: str) -> Iterator[GateEvidence]:
        """What a person sees about it before they release the version."""
        for asked in self._ask(version_id):
            path = f"/datasets/versions/{asked.dataset_version_id}"
            says, is_ok = _for_a_release(asked.check)
            yield GateEvidence(label="Who can ask it", value=says, is_ok=is_ok, screen_path=path)

    def _ask(self, version_id: str) -> Iterator[_Asked]:
        """For all that it learned from, also through the version that it was made from, and through
        teachers of our own. Their answers and scores can hold what they learned."""
        first = self._get(version_id)
        seen = {first.id}
        ids: dict[str, None] = {}
        waiting = deque([first])
        while waiting:
            version = waiting.popleft()
            ids |= dict.fromkeys(it.dataset_version_id for it in version.datasets)
            for before in (version.parent_version_id, *(it.model_id for it in version.teachers)):
                if before is None or before in seen:
                    continue
                seen.add(before)
                # Not found: the model of a provider, or a version of another workspace.
                with suppress(VersionNotFoundError):
                    waiting.append(self._get(before))
        for id in ids:
            try:
                yield _Asked(id, self._datasets.check_audience(id, first.line_id))
            except (data.VersionNotFoundError, NotAvailableError):
                yield _Asked(id, None)


def _for_a_release(check: AudienceCheck | None) -> tuple[str, bool]:
    if check is None:
        return (
            "The app does not have the dataset any more, so nobody can check who may see its documents.",
            False,
        )
    open_gaps = [gap for gap in check.gaps if gap.override_id is None]
    if not check.allowed and open_gaps:
        return " ".join(_sentence(gap) for gap in open_gaps), False
    if check.gaps:
        says = " ".join(_sentence(gap) for gap in check.gaps)
        return f"{says} A person allowed that with a reason.", True
    who = ", ".join(party.name for party in check.callers if party.kind is not PartyKind.PERSON)
    people = sum(party.kind is PartyKind.PERSON for party in check.callers)
    if people:
        who = ", ".join(filter(None, (who, "1 person" if people == 1 else f"{people:,} people")))
    return f"{who}. They may see all the documents that it learned from.", True


def _sentence(gap: AudienceGap) -> str:
    what = f"{gap.document_count:,} of the documents that it learned from"
    if gap.document_count == 0:
        what = "all that it learned from, because some rows name no document"
    who = {
        PartyKind.GROUP: f"The people in “{gap.party.name}” can ask the model",
        PartyKind.COMPANY: "Everybody at the company can ask the model",
        PartyKind.ANYONE: "Everybody can ask the model, also outside the company",
    }.get(gap.party.kind)
    if who is None:
        return f"Somebody who can ask the model may not see {what}."
    return f"{who}, and not all of them may see {what}."
