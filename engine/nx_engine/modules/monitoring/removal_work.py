"""The work of a removal after somebody has decided (MON-9).

Each step looks at what is still open and does that, so the whole can be repeated after a stop of the
app. The order matters: test cases go first, so that the test of a new version does not ask for them.
The rows of a dataset go last, because a new version is trained from the ones that stay.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.orm import Session

from nx_engine.contracts.curation import ChunkFilter, CurationError
from nx_engine.contracts.datasets import Datasets, DatasetVersion, VersionState
from nx_engine.contracts.distill import Distill
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.monitoring import RefreshState
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import THE_APP, DataKind, StoredItem
from nx_engine.modules.monitoring.cases import TestCases
from nx_engine.modules.monitoring.eraser import Erased, Eraser
from nx_engine.modules.monitoring.errors import detail_of
from nx_engine.modules.monitoring.models import RemovalItemRow, RemovalRow
from nx_engine.modules.monitoring.names import pattern
from nx_engine.modules.monitoring.ports import Clock, OpenSession, Publish, amount
from nx_engine.modules.monitoring.refresh import Refreshes
from nx_engine.modules.monitoring.refresh_data import DataParts
from nx_engine.modules.monitoring.removal_data import (
    Found,
    RemovalData,
    RemovalNote,
    RowFilter,
    TouchedItem,
    TouchedKind,
)
from nx_engine.modules.monitoring.removal_state import (
    ACTOR,
    APP_ERROR,
    BY_ITSELF,
    ITEM,
    NOTE,
    OUT,
    SPELLING,
    LineChoice,
    RemovalKind,
    RemovalOutcome,
    RemovalState,
    items_of,
    load,
    quoted,
    shown,
    subject_of,
    tell,
)

_log = logging.getLogger(__name__)

LOOK_AGAIN = timedelta(minutes=10)
"""So often the app looks whether something that it waits for is over (proposed)."""
LEFT_FOR_A_MOMENT = timedelta(minutes=1)
"""A run lets go of its files a moment after its version has gone, for example (proposed)."""
_THEM = ("it", "them")
_ERASED = {
    TouchedKind.DOCUMENT: DataKind.DOCUMENT,
    TouchedKind.VERSION: DataKind.WEIGHTS,
    TouchedKind.DATASET: DataKind.DATASET,
}


@dataclass(frozen=True, slots=True, kw_only=True)
class Wait:
    """The work cannot go on now."""

    text: str
    next_step: str
    path: str | None = None
    needs_somebody: bool = False
    """Then an alert goes out. Otherwise it goes on by itself."""
    at_once: bool = False
    """The next round comes right after this one."""
    again_in: timedelta = LOOK_AGAIN


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkParts:
    session: OpenSession
    read_session: OpenSession
    projects: Projects
    data: DataParts
    publish: Publish
    clock: Clock
    refreshes: Refreshes
    test_cases: TestCases
    distill: Callable[[], Distill | None]
    """None: this version of the app has no distillation."""
    llm: Llm


class RemovalWork:
    def __init__(self, parts: WorkParts, data: RemovalData, eraser: Eraser) -> None:
        self._parts = parts
        self._session = parts.session
        self._read = parts.read_session
        self._now = parts.clock
        self._data = data
        self._eraser = eraser

    def go_on(self, removal_id: str) -> Wait | None:
        """Does what can be done now. None: everything is done, or somebody has to decide again."""
        steps: Sequence[Callable[[RemovalRow], Wait | None]] = (
            self._holds,
            self._cases,
            self._prompts,
            self._clean_datasets,
            self._documents,
            self._versions,
            self._old_datasets,
            self._look_once_more,
            self._search_again,
            self._answers,
        )
        try:
            for step in steps:
                with self._read() as session:
                    row = load(session, removal_id)
                if row.state != RemovalState.WORKING:
                    return None
                wait = step(row)
                if wait is not None:
                    return wait
        except Exception as error:
            detail = detail_of(error)
            if detail is None:
                _log.exception("The removal %s could not go on", removal_id)
            return Wait(
                text=str(detail or APP_ERROR),
                next_step=str(getattr(error, "next_step", None) or "Try again."),
                needs_somebody=True,
            )
        return None

    def forget_answers(self) -> None:
        """`llm` keeps answers, so that nobody pays twice for the same question. It cannot say what
        is in one, so all of them go. The same questions are then asked and paid for again."""
        self._parts.llm.forget_answers()

    def not_searched(self) -> Sequence[RemovalNote]:
        """For a report without any work, because the name was found nowhere."""
        if self._parts.distill() is None:
            return ()
        why = "They were not searched for the name, because nobody confirmed a spelling."
        return (RemovalNote(what="Prompts and answers of distillations", why=why),)

    def add_items(self, session: Session, row: RemovalRow, found: Found) -> list[RemovalItemRow]:
        """Only what is not in the list yet."""
        known = {(it.kind, it.object_id) for it in items_of(session, row.id)}
        new = [it for it in found.items if (it.kind, it.id) not in known]
        added = []
        for place, item in enumerate(new, start=len(known)):
            outcome = RemovalOutcome.OPEN
            if item.is_gone:
                outcome = RemovalOutcome.GONE
            elif item.kind is TouchedKind.COPY:
                outcome = RemovalOutcome.NOTED
            made = RemovalItemRow(
                removal_id=row.id,
                kind=item.kind,
                object_id=item.id,
                project_id=row.project_id,
                line_id=item.line_id,
                place=place,
                found=ITEM.dump_python(item, mode="json"),
                outcome=outcome,
                left=[],
            )
            session.add(made)
            added.append(made)
        session.flush()
        return added

    # The steps

    def _holds(self, row: RemovalRow) -> Wait | None:
        """A legal hold wins over a removal. Nothing is deleted while it protects one of these."""
        held = [
            f"{quoted(shown(row, it))}: {words}"
            for it in self._open_items(row)
            if (words := self._data.hold(row.project_id, it.object_id)) is not None
        ]
        if not held:
            return None
        more = f" It is the same for {len(held) - 1} more." if len(held) > 1 else ""
        return Wait(
            text=f"The removal waits for the end of a legal hold. {held[0]}{more}",
            next_step="Ask an admin whether the hold can end. The removal then goes on by itself.",
            path="/security/time-limits",
            needs_somebody=True,
        )

    def _cases(self, row: RemovalRow) -> Wait | None:
        """Also those of earlier versions and blind ones, with the answers to them. `evaluation`
        refuses while a test runs, and the removal then waits for its end."""
        evaluation = self._parts.data.evaluation
        reason = f"Removal “{row.title}”"
        open_items = self._open_items(row, TouchedKind.TEST_SET)
        now = {it.id: it for it in self._data.test_sets(subject_of(row))} if open_items else {}
        for it in open_items:
            item = now.get(it.object_id)
            if item is not None:
                evaluation.delete_cases(item.id, item.keys, reason=reason)
            plan = ITEM.validate_python(it.found)
            count = plan.count + plan.blind
            said = f"{amount(count, 'case')} went out, with the answers to {_THEM[count > 1]}."
            self._mark(row, it, RemovalOutcome.CHANGED, said)
        versions = {it.object_id for it in self._open_items(row, TouchedKind.VERSION)}
        if versions:  # a leak test holds texts that a version learned
            evaluation.forget_leak_texts(versions, reason=reason)
        name = pattern(row.spellings) if row.spellings else None
        self._parts.test_cases.forget(row.project_id, row.document_ids, name, actor=THE_APP)
        return None

    def _prompts(self, row: RemovalRow) -> None:
        """What teachers were asked about these documents or this person, and what they answered.
        `distill` refuses while a run works with one of the texts, and the removal then waits."""
        distill = self._parts.distill()
        if distill is None:
            return
        name = pattern(row.spellings) if row.spellings else None
        gone = distill.forget_texts(
            row.project_id, row.document_ids, name, reason=_why(row), actor=THE_APP
        )
        if not gone.prompts and not gone.answers:
            return
        with self._session() as session:
            kind = TouchedKind.PROMPTS
            stored = session.get(RemovalItemRow, (row.id, kind, kind.value))
            before = None if stored is None else ITEM.validate_python(stored.found)
            prompts = gone.prompts + (before.count if before else 0)
            answers = gone.answers + (before.total if before else 0)
            item = TouchedItem(
                kind=kind,
                id=kind.value,
                name="Distillation",
                why="A passage of these documents, or the name, was in the texts.",
                count=prompts,
                total=answers,
            )
            if stored is None:
                stored = RemovalItemRow(
                    removal_id=row.id,
                    kind=kind,
                    object_id=item.id,
                    project_id=row.project_id,
                    line_id=None,
                    place=len(items_of(session, row.id)),
                    left=[],
                )
                session.add(stored)
            stored.found, stored.outcome = (
                ITEM.dump_python(item, mode="json"),
                RemovalOutcome.CHANGED,
            )
            stored.detail = f"The text of {amount(prompts, 'prompt')} and {amount(answers, 'answer')} was deleted."
            stored.at = self._now()

    def _clean_datasets(self, row: RemovalRow) -> None:
        """People go on with the newest version of a dataset, so it gets a draft without the rows. What
        a model learned from that somebody keeps for a while is frozen too, for its next refresh."""
        datasets = self._parts.data.datasets
        newest: dict[str, DatasetVersion] = {}
        for version in datasets.list_versions(project_id=row.project_id):
            known = newest.get(version.dataset_id)
            if known is None or version.number > known.number:
                newest[version.dataset_id] = version
        needed = self._behind_kept_models(row)
        wanted = needed | {it.id for it in newest.values()}
        for it in self._open_items(row, TouchedKind.DATASET):
            if it.detail or (it.detail is not None and it.object_id not in needed):
                continue  # an earlier round looked at it, and the newest one can be gone by now
            made = None
            if it.object_id in wanted:
                version, is_needed = datasets.get_version(it.object_id), it.object_id in needed
                made = _clean_version(datasets, version, self._filter(row), freeze=is_needed)
            if it.object_id not in wanted:
                said = ""
            elif made is None:
                said = "No row would be left, so nothing takes its place."
            elif made.state is VersionState.FROZEN:
                said = f"Version {made.number} has its rows without these."
            else:
                said = (
                    f"Version {made.number} is a draft with its rows without these. Freeze it before "
                    "you train with it."
                )
            with self._session() as session:
                key = (row.id, it.kind, it.object_id)
                session.get_one(RemovalItemRow, key).detail = said

    def _behind_kept_models(self, row: RemovalRow) -> set[str]:
        """The dataset versions behind each live version that stays for a while."""
        registry, found = self._parts.data.registry, set[str]()
        for line_id, decision in row.lines.items():
            version = registry.live(line_id) if decision["choice"] == LineChoice.KEEP else None
            seen = set[str]()
            while version is not None and version.id not in seen:
                seen.add(version.id)
                found |= {it.dataset_version_id for it in version.datasets}
                parent = version.parent_version_id
                version = None if parent is None else registry.get(parent)
        return found

    def _documents(self, row: RemovalRow) -> None:
        self._erase(row, self._open_items(row, TouchedKind.DOCUMENT), DataKind.DOCUMENT)

    def _versions(self, row: RemovalRow) -> Wait | None:
        """Every new version starts at once. The old ones of a model line go when nothing affected
        is live there any more, or when somebody decided not to wait for that."""
        waits: list[Wait] = []
        going: list[RemovalItemRow] = []
        for line_id, decision in row.lines.items():
            own = [it for it in self._open_items(row, TouchedKind.VERSION) if it.line_id == line_id]
            choice = LineChoice(decision["choice"])
            if choice is LineChoice.KEEP:
                for it in own:
                    self._mark(row, it, RemovalOutcome.KEPT, None)
            elif choice is LineChoice.REPLACE and (
                wait := self._replace(row, line_id, own, decision["refresh_id"])
            ):
                waits.append(wait)
            else:
                going += own
        self._erase(row, going, DataKind.WEIGHTS)
        waits.sort(key=lambda it: not it.needs_somebody)
        return waits[0] if waits else None

    def _replace(
        self,
        row: RemovalRow,
        line_id: str,
        own: Collection[RemovalItemRow],
        refresh_id: str | None,
    ) -> Wait | None:
        """A new version without the data, trained from the base model. None: nothing affected is
        live any more."""
        live = self._parts.data.registry.live(line_id)
        if live is None or live.id not in {it.object_id for it in own}:
            return None
        refreshes, name = self._parts.refreshes, self._parts.projects.get_line(line_id).name
        page = f"/monitoring/lines/{line_id}/refresh"
        if refresh_id is None:
            if refreshes.current(line_id) is not None:
                return Wait(
                    text=f"Another refresh of “{name}” runs now. The new version comes after it.",
                    next_step="Wait for its end, or stop it.",
                    path=page,
                )
            refresh_id = refreshes.start(
                line_id,
                reason=f"Removal “{row.title}”",
                from_the_start=True,
                without_documents=row.document_ids,
                without_rows=self._rows_out(row, line_id),
                actor=ACTOR.validate_python(row.decided_by),
            ).id
            with self._session() as session:
                stored = load(session, row.id)
                line = {**stored.lines[line_id], "refresh_id": refresh_id}
                stored.lines = {**stored.lines, line_id: line}
        refresh = refreshes.get(refresh_id)
        if refresh.state in (RefreshState.CANDIDATE, RefreshState.LIVE):
            return Wait(
                text=f"The new version of “{name}” is ready. The old ones go when it is live.",
                next_step="Release it, and bring it into service.",
                path=f"/registry/versions/{refresh.version_id}" if refresh.version_id else page,
                needs_somebody=True,
            )
        if refresh.state.has_ended:
            return Wait(
                text=f"There is no new version of “{name}”. {refresh.reason or ''}".strip(),
                next_step="Try again, or choose another way for this model line.",
                path=page,
                needs_somebody=True,
            )
        return Wait(
            text=refresh.reason or f"A new version of “{name}” is on its way.",
            next_step=refresh.next_step or BY_ITSELF,
            path=refresh.screen_path or page,
            needs_somebody=refresh.state is RefreshState.WAITING and refresh.can_go_on,
        )

    def _rows_out(self, row: RemovalRow, line_id: str) -> list[str]:
        """The digests of the rows that go for another reason than their document."""
        wanted, found = self._filter(row), set[str]()
        for it in self._open_items(row, TouchedKind.DATASET):
            if it.line_id in (line_id, None):
                for line in self._parts.data.datasets.iter_rows(it.object_id):
                    if not wanted.is_from_documents(line) and wanted.takes_out(line):
                        found.add(line.content_digest)
        return sorted(found)

    def _old_datasets(self, row: RemovalRow) -> None:
        """The rows go last, and with them the checkpoints of what learned from them."""
        self._erase(row, self._open_items(row, TouchedKind.DATASET), DataKind.DATASET)

    def _checkpoints(self, row: RemovalRow, dataset_version_id: str) -> list[Erased]:
        kept = [id for id, it in row.lines.items() if it["choice"] == LineChoice.KEEP]
        runs = self._data.runs_on(row.project_id, dataset_version_id, but_not=kept)
        wanted = [
            StoredItem(
                kind=DataKind.CHECKPOINT,
                id=run.id,
                name=f"The checkpoints of the run “{run.spec.name}”",
                project_id=run.project_id,
                since=run.ended_at or run.created_at,
            )
            for run in runs
        ]
        return self._eraser.delete(wanted, why=_why(row))

    # The proof

    def _look_once_more(self, row: RemovalRow) -> Wait | None:
        """What was left when something went can be gone by now: a document goes before the rows
        that were made from it. So each module looks again before the report is written."""
        with self._read() as session:
            items = items_of(session, row.id)
        again = [it for it in items if it.outcome == RemovalOutcome.DELETED and it.left]
        if not again or any(
            it.outcome in (RemovalOutcome.OPEN, RemovalOutcome.LEFT) for it in items
        ):
            return None
        is_early = any(it.at and self._now() - it.at < LEFT_FOR_A_MOMENT for it in again)
        for kind, data in _ERASED.items():
            self._erase(row, [it for it in again if it.kind == kind], data)
        with self._read() as session:
            is_left = any(it.left for it in items_of(session, row.id))
        if not is_left or not is_early:
            return None
        return Wait(
            text="Something of what was deleted is still there.",
            next_step="The app looks again in a minute.",
            again_in=LEFT_FOR_A_MOMENT,
        )

    def _search_again(self, row: RemovalRow) -> Wait | None:
        """The same search as at the beginning. What is new goes the same way."""
        found = self._data.find(subject_of(row))
        passages = self._passages(row)
        still = {(it.kind, it.id): it for it in found.items if not it.is_gone}
        with self._session() as session:
            stored = load(session, row.id)
            for it in items_of(session, row.id):
                if it.outcome not in OUT:
                    continue
                again = still.get((TouchedKind(it.kind), it.object_id))
                count = passages.get(it.object_id, 0) if it.kind == TouchedKind.DOCUMENT else 0
                if again is not None:
                    it.found, it.outcome = ITEM.dump_python(again, mode="json"), RemovalOutcome.LEFT
                    it.left = [*it.left, "The search still finds it."]
                elif count:
                    it.outcome = RemovalOutcome.LEFT
                    says = f"{amount(count, 'passage')} of it can still be found in Curation."
                    it.left = [*it.left, says]
            new = [
                it
                for it in self.add_items(session, stored, found)
                if it.outcome == RemovalOutcome.OPEN
            ]
            stored.notes = [NOTE.dump_python(it, mode="json") for it in found.notes]
            stored.searched_at = self._now()
            rest = [
                quoted(shown(row, it))
                for it in items_of(session, row.id)
                if it.outcome == RemovalOutcome.LEFT
            ]
        if any(it.kind == TouchedKind.VERSION and it.line_id not in row.lines for it in new):
            return self._ask_again(
                row.id,
                RemovalState.TO_DECIDE,
                "The app found more affected versions since the plan was made.",
                "Look at the plan again, and decide.",
            )
        if new:
            return Wait(text="The app found more to delete.", next_step=BY_ITSELF, at_once=True)
        if row.kind == RemovalKind.PERSON and (wait := self._new_documents(row)):
            return wait
        if not rest:
            return None
        more = f" and {len(rest) - 3} more" if len(rest) > 3 else ""
        return Wait(
            text=f"Still there: {', '.join(rest[:3])}{more}.",
            next_step="Look at the list, and try again. Or end the removal with a reason.",
            needs_somebody=True,
        )

    def _new_documents(self, row: RemovalRow) -> Wait | None:
        """Documents came in since the search, and the person is named in them, too."""
        known = {*row.document_ids, *(it["id"] for it in row.kept_documents)}
        new = self._data.documents_with(row.project_id, row.spellings)
        if all(it.id in known for it in new):
            return None
        book = self._data.look_for(row.project_id, [*row.names, *row.spellings])
        found = [it for it in book.spellings() if set(it.documents) - known]
        with self._session() as session:
            stored = load(session, row.id)
            stored.suggested = [SPELLING.dump_python(it, mode="json") for it in found]
        return self._ask_again(
            row.id,
            RemovalState.TO_CONFIRM,
            "New documents name this person, too.",
            "Confirm which of them go.",
        )

    def _answers(self, row: RemovalRow) -> None:
        """Only at the end. Before, a test or a judge could still ask with one of the texts, and
        each round of a removal that waits would clear the answers again."""
        self.forget_answers()

    def _ask_again(self, removal_id: str, state: RemovalState, text: str, next_step: str) -> Wait:
        with self._session() as session:
            load(session, removal_id).state = state
        return Wait(text=text, next_step=next_step, needs_somebody=True)

    def _passages(self, row: RemovalRow) -> Mapping[str, int]:
        """How many passages `curation` still has of each document."""
        found: Counter[str] = Counter()
        cursor = None
        while row.document_ids:  # a filter without IDs means every document
            wanted = ChunkFilter(
                project_id=row.project_id, document_ids=tuple(row.document_ids), cursor=cursor
            )
            try:
                page = self._parts.data.curation.list_chunks(wanted)
            except CurationError:  # nothing was cut in this project
                break
            found.update(it.document_id for it in page.items)
            cursor = page.next_cursor
            if cursor is None:
                break
        return found

    # Small pieces

    def _erase(self, row: RemovalRow, items: Sequence[RemovalItemRow], kind: DataKind) -> None:
        before = {
            it.object_id: self._checkpoints(row, it.object_id)
            for it in items
            if kind is DataKind.DATASET
        }
        by_id = {it.object_id: it for it in items}
        wanted = []
        for it in items:
            item = ITEM.validate_python(it.found)
            wanted.append(
                StoredItem(
                    kind=kind,
                    id=item.id,
                    name=shown(row, it),
                    project_id=row.project_id,
                    since=item.since or row.asked_at,
                    digest=item.digest,
                )
            )
        about_a_person = row.kind == RemovalKind.PERSON
        for done in self._eraser.delete(wanted, why=_why(row), forget_names=about_a_person):
            it = by_id[done.item.id]
            parts = (*before.get(it.object_id, ()), done)
            is_gone = all(part.is_deleted for part in parts)
            outcome = RemovalOutcome.DELETED if is_gone else RemovalOutcome.LEFT
            left = [
                says
                for part in parts
                for says in (part.problem, *part.left)
                if says and not _ROWS_THAT_MAY_STAY.search(says)
            ]
            self._mark(row, it, outcome, it.detail, left, done.certificate_id)

    def _filter(self, row: RemovalRow) -> RowFilter:
        with self._read() as session:
            ids = [
                it.object_id for it in items_of(session, row.id) if it.kind == TouchedKind.VERSION
            ]
        return RowFilter(subject_of(row), [self._parts.data.registry.get(id) for id in ids])

    def _open_items(self, row: RemovalRow, *kinds: TouchedKind) -> list[RemovalItemRow]:
        with self._read() as session:
            return [
                it
                for it in items_of(session, row.id)
                if it.outcome == RemovalOutcome.OPEN and (not kinds or it.kind in kinds)
            ]

    def _mark(
        self,
        row: RemovalRow,
        it: RemovalItemRow,
        outcome: RemovalOutcome,
        detail: str | None,
        left: Sequence[str] = (),
        certificate_id: str | None = None,
    ) -> None:
        with self._session() as session:
            stored = session.get_one(RemovalItemRow, (row.id, it.kind, it.object_id))
            stored.outcome, stored.detail, stored.left = outcome, detail, list(left)
            stored.certificate_id, stored.at = certificate_id, self._now()
        tell(self._parts.publish, row)


# The other rows of a dataset go on in its next version, so this says nothing about the content that
# had to go: a version that has it is found and goes too. With other words, the report is not clean.
_ROWS_THAT_MAY_STAY = re.compile(
    r"of its rows (is|are) also in “.+”, version \d+, and stay there\.$"
)


def _why(row: RemovalRow) -> str:
    return f"Removal “{row.title}”"


def _clean_version(
    datasets: Datasets, version: DatasetVersion, wanted: RowFilter, *, freeze: bool
) -> DatasetVersion | None:
    """None when every row has to go."""
    out = {row.row_id for row in datasets.iter_rows(version.id) if wanted.takes_out(row)}
    if len(out) >= version.row_count:
        return None
    draft = datasets.create_draft(
        project_id=version.project_id, parent_version_id=version.id, without_rows=out
    )
    if freeze:
        try:
            return datasets.freeze(draft.id)
        except Exception as error:  # somebody has to look at it first, and it is there as a draft
            _log.info("The clean version of %s stays a draft: %s", version.id, error)
    return datasets.get_version(draft.id)
