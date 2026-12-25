"""What a model line has for each term of the confirmed map: pairs, and test cases (CUR-11)."""

from __future__ import annotations

import contextlib
import json
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.curation import ConceptMap, ConceptTerm
from nx_engine.contracts.datasets import DatasetRow, Datasets, DatasetVersion, Message, Split
from nx_engine.contracts.evaluation import CaseChange, Evaluation, TestSetKind
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Security
from nx_engine.core import db, registry
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError
from nx_engine.core.types import utc_now

from .concept_map import ConceptMaps
from .concepts.matching import Finder, Meaning, choose_meaning
from .concepts.terms import EntryKind, fold
from .models import MapCaseRow, MapConflictRow, MapEntryRow, MapLineRow, MapNeedRow, MapTrialRow
from .rows import insert
from .runs import Progress, RunKind, Runs

FEWEST_PAIRS = 5
FEWEST_CASES = 2
"""(proposed) With fewer, a term counts as thin."""
MOST_WANTED = 1000
NOT_COUNTED = "The map is off. Nobody has compared yet whether it helps this model line."


class Wanted(StrEnum):
    """What a run does for a model line."""

    COUNT = "count"
    ANSWERS = "answers"


class MapGap(StrEnum):
    PAIRS = "pairs"
    CASES = "cases"


@dataclass(frozen=True, slots=True)
class LineSettings:
    fewest_pairs: int = FEWEST_PAIRS
    fewest_cases: int = FEWEST_CASES
    model_id: str | None = None


@dataclass(frozen=True, slots=True)
class TermCount:
    term: ConceptTerm
    pairs: int
    cases: int
    chunks: int | None
    """In how many chunks of the documents it stands. None: nobody has looked yet."""
    conflicts: int
    not_needed: bool
    gaps: tuple[MapGap, ...]


@dataclass(frozen=True, slots=True)
class Coverage:
    line: MapLineRow
    version: DatasetVersion | None
    """The one that a count looks at now."""
    is_old: bool
    """The dataset or the map has changed since the numbers were made."""
    terms: tuple[TermCount, ...]


class TermsIn:
    """Says which terms of a map a text speaks of."""

    def __init__(self, map: ConceptMap) -> None:
        names = [(term.id, name) for term in map.terms for name in (term.label, *term.synonyms)]
        self._finder = Finder(names)
        by_name: defaultdict[tuple[str, ...], set[str]] = defaultdict(set)
        for key, name in names:
            by_name[fold(name)].add(key)
        shared = {key for keys in by_name.values() if len(keys) > 1 for key in keys}
        self._meanings = {
            term.id: Meaning.of([term.definition, *term.synonyms])
            for term in map.terms
            if term.id in shared
        }

    def __call__(self, text: str) -> set[str]:
        same: defaultdict[tuple[int, int], set[str]] = defaultdict(set)
        for place in self._finder.find(text):
            same[place.start, place.end].add(place.key)
        return {it for keys in same.values() for it in choose_meaning(keys, text, self._meanings)}


class Lines:
    """The numbers, marks and settings of a model line."""

    def __init__(self, concept_map: ConceptMaps, runs: Callable[[], Runs]) -> None:
        self._map = concept_map
        self._runs = runs
        self.compare_answers: Callable[[str, Progress], None] = lambda line_id, progress: None

    # ---- Settings ------------------------------------------------------------------------

    def settings(self, line_id: str) -> LineSettings:
        row = self.row(line_id)
        return LineSettings(row.fewest_pairs, row.fewest_cases, row.model_id)

    def save_settings(self, line_id: str, settings: LineSettings) -> None:
        if not (
            1 <= settings.fewest_pairs <= MOST_WANTED and 0 <= settings.fewest_cases <= MOST_WANTED
        ):
            raise InvalidError(
                f"Choose numbers up to {MOST_WANTED:,}, and at least one pair.",
                next_step="Correct the numbers.",
                code="curation.map_line_settings",
            )
        with db.session() as session:
            row = open_line(session, line_id)
            row.fewest_pairs, row.fewest_cases = settings.fewest_pairs, settings.fewest_cases
            row.model_id = settings.model_id
            log(
                session,
                row,
                "curation.map_line_settings_changed",
                {
                    "fewest_pairs": settings.fewest_pairs,
                    "fewest_cases": settings.fewest_cases,
                    "model_id": settings.model_id,
                },
            )

    def row(self, line_id: str) -> MapLineRow:
        """The one that is stored, or what counts without one."""
        with db.read_session() as session:
            found = session.get(MapLineRow, line_id)
        return found or _new_row(line_id, registry.get(Projects).get_line(line_id).project_id)

    # ---- Count ---------------------------------------------------------------------------

    def want(self, line_id: str, what: Iterable[Wanted], version_id: str | None = None) -> str:
        """Start a run, or let the one that runs do this too. Returns the ID of its job.

        Without a version it is about the newest one, now and later.
        """
        with db.session() as session:
            row = open_line(session, line_id)
            row.wanted = sorted({*row.wanted, *what})
            row.dataset_version_id = version_id and self._version(row, version_id).id
            project_id = row.project_id
        runs = self._runs()
        try:
            return runs.start(RunKind.MAP_LINES, project_id).id
        except ConflictError:
            latest = runs.latest(RunKind.MAP_LINES, project_id)
            assert latest is not None
            return latest.id

    def work(self, project_id: str, progress: Progress) -> None:
        """Everything that somebody wanted for a line of this project, also what came meanwhile.

        A wish is taken off the list first, so one that fails is not tried again and again.
        """
        while True:
            with db.session() as session:
                rows = session.scalars(
                    sa.select(MapLineRow).where(MapLineRow.project_id == project_id)
                )
                open_ = {it.line_id: it.wanted for it in rows if it.wanted}
                for line_id in open_:
                    session.get_one(MapLineRow, line_id).wanted = []
            if not open_:
                return
            for line_id, wanted in open_.items():
                self.count(line_id, progress)
                if Wanted.ANSWERS in wanted:
                    self.compare_answers(line_id, progress)
                progress.counts["lines"] += 1

    def catch_up(self) -> None:
        """A wish that came at the very end of a run is still there. Start a run for it."""
        with db.read_session() as session:
            rows = session.execute(sa.select(MapLineRow.project_id, MapLineRow.wanted)).all()
        for project_id in sorted({it.project_id for it in rows if it.wanted}):
            with contextlib.suppress(ConflictError):
                self._runs().start(RunKind.MAP_LINES, project_id)

    def count(self, line_id: str, progress: Progress) -> None:
        row = self.row(line_id)
        map = self._map.confirmed(row.project_id)
        find = TermsIn(map)
        version = self.version(row)
        pairs, cases = Counter[str](), Counter[str]()
        totals = Counter[str]()
        if version is not None:
            progress.total += version.row_count
            for it in registry.get(Datasets).iter_rows(version.id):
                if it.split is Split.TRAIN:
                    pairs.update(find(text_of(it)))
                    totals["pairs"] += 1
                progress.step()
        for test_set in registry.get(Evaluation).list_test_sets(line_id):
            if test_set.kind is TestSetKind.QUALITY:
                blind, texts = test_cases(test_set.id)
                totals["blind_cases"] += blind
                for text in texts:
                    totals["cases"] += 1
                    cases.update(find(text))
                    progress.check()
        with db.session() as session:
            row = open_line(session, line_id)
            row.counted_version_id = version.id if version else None
            row.counts = {it.id: [pairs[it.id], cases[it.id]] for it in map.terms}
            row.totals = dict(totals)
            row.counted_at = utc_now()

    def version(self, row: MapLineRow) -> DatasetVersion | None:
        """The version that somebody chose, or else the newest one that is no part of a comparison."""
        found = [
            it for it in registry.get(Datasets).list_versions(line_id=row.line_id) if it.row_count
        ]
        chosen = next((it for it in found if it.id == row.dataset_version_id), None)
        if chosen is not None:
            return chosen
        in_trials = self._of_trials(row.line_id)
        return next((it for it in found if it.id not in in_trials), None)

    def _version(self, row: MapLineRow, version_id: str) -> DatasetVersion:
        for it in registry.get(Datasets).list_versions(line_id=row.line_id):
            if it.id == version_id:
                return it
        raise NotFoundError(
            "This model line has no such dataset version.",
            next_step="Choose one from the list.",
            code="curation.map_line_no_version",
        )

    @staticmethod
    def _of_trials(line_id: str) -> set[str]:
        with db.read_session() as session:
            sides = session.scalars(
                sa.select(MapTrialRow.sides).where(MapTrialRow.line_id == line_id)
            )
            return {
                str(side[key])
                for both in sides
                for side in both.values()
                for key in ("dataset_version_id", "draft_id")
                if key in side
            }

    # ---- What the screen shows -----------------------------------------------------------

    def view(self, line_id: str) -> Coverage:
        row = self.row(line_id)
        map = self._map.confirmed(row.project_id)
        with db.read_session() as session:
            not_needed = set(
                session.scalars(sa.select(MapNeedRow.term_id).where(MapNeedRow.line_id == line_id))
            )
            open_ones = (
                sa.select(MapConflictRow.term_id, sa.func.count())
                .where(MapConflictRow.line_id == line_id, MapConflictRow.state == "open")
                .group_by(MapConflictRow.term_id)
            )
            conflicts = {term_id: count for term_id, count in session.execute(open_ones)}
            entry = MapEntryRow
            places = sa.select(entry.id, entry.places).where(
                entry.project_id == row.project_id, entry.kind == EntryKind.TERM
            )
            chunks = {term_id: count for term_id, count in session.execute(places)}
        found = []
        for term in map.terms:
            pairs, cases = row.counts.get(term.id, (0, 0))
            is_off = term.id in not_needed
            gaps = []
            if row.counted_at is not None and not is_off:
                gaps += [MapGap.PAIRS] * (pairs < row.fewest_pairs)
                gaps += [MapGap.CASES] * (cases < row.fewest_cases)
            found.append(
                TermCount(
                    term,
                    pairs,
                    cases,
                    chunks.get(term.id),
                    conflicts.get(term.id, 0),
                    is_off,
                    tuple(gaps),
                )
            )
        found.sort(key=lambda it: (it.not_needed, it.pairs + it.cases, it.term.label.casefold()))
        version = self.version(row)
        return Coverage(row, version, self._is_old(row, map, version), tuple(found))

    @staticmethod
    def _is_old(row: MapLineRow, map: ConceptMap, version: DatasetVersion | None) -> bool:
        if row.counted_at is None:
            return False
        rows = version.rows_by_split.get(Split.TRAIN, 0) if version else 0
        return (
            row.counted_version_id != (version.id if version else None)
            or row.totals.get("pairs", 0) != rows
            or row.counts.keys() != {it.id for it in map.terms}
        )

    # ---- Marks ---------------------------------------------------------------------------

    def mark(self, line_id: str, term_id: str, *, needed: bool) -> None:
        """Rare in the documents and rare in real use: such a term is no gap."""
        need = MapNeedRow
        with db.session() as session:
            row = open_line(session, line_id)
            term = session.get(MapEntryRow, term_id)
            if term is None or term.project_id != row.project_id or term.kind != EntryKind.TERM:
                raise NotFoundError(
                    "This term is not in the map any more.",
                    next_step="Load the list again.",
                    code="curation.map_entry_not_found",
                )
            if needed:
                session.execute(
                    sa.delete(need).where(need.line_id == line_id, need.term_id == term_id)
                )
            else:
                session.execute(
                    insert(session, need)
                    .values(
                        line_id=line_id,
                        term_id=term_id,
                        project_id=row.project_id,
                        marked_by=actor(),
                        marked_at=utc_now(),
                    )
                    .on_conflict_do_nothing()
                )
            log(session, row, "curation.map_term_marked", {"term_id": term_id, "needed": needed})

    # ---- Test cases that the map asked for -----------------------------------------------

    def add_case(self, line_id: str, term_id: str, test_set_id: str, change: CaseChange) -> None:
        evaluation = registry.get(Evaluation)
        if evaluation.get_test_set(test_set_id).line_id != line_id:
            raise NotFoundError(
                "This model line has no such test set.",
                next_step="Choose one from the list.",
                code="curation.map_line_no_test_set",
            )
        before = _keys(test_set_id)
        evaluation.change_cases(
            test_set_id, [change], reason="The concept map shows too few test cases for a term."
        )
        with db.session() as session:
            row = open_line(session, line_id)
            for key in _keys(test_set_id) - before:
                session.add(
                    MapCaseRow(
                        test_set_id=test_set_id,
                        case_key=key,
                        project_id=row.project_id,
                        line_id=line_id,
                        term_id=term_id,
                        added_by=actor(),
                        added_at=utc_now(),
                    )
                )
            log(
                session,
                row,
                "curation.map_case_added",
                {"term_id": term_id, "test_set_id": test_set_id},
            )


def _keys(test_set_id: str) -> set[str]:
    lines = iter(registry.get(Evaluation).export_test_set(test_set_id))
    next(lines)
    return {str(json.loads(line)["key"]) for line in lines}


def open_line(session: Session, line_id: str) -> MapLineRow:
    row = session.get(MapLineRow, line_id)
    if row is None:
        row = _new_row(line_id, registry.get(Projects).get_line(line_id).project_id)
        session.add(row)
    return row


def _new_row(line_id: str, project_id: str) -> MapLineRow:
    return MapLineRow(
        line_id=line_id,
        project_id=project_id,
        uses_map=False,
        trial_id=None,
        reason=NOT_COUNTED,
        changed_by=None,
        changed_at=None,
        fewest_pairs=FEWEST_PAIRS,
        fewest_cases=FEWEST_CASES,
        model_id=None,
        wanted=[],
        dataset_version_id=None,
        counted_version_id=None,
        counts={},
        totals={},
        counted_at=None,
        compared_at=None,
    )


def text_of(row: DatasetRow) -> str:
    """The question and the right answer. What the system says is the same in every row."""
    return "\n".join(_said((*row.messages, *row.chosen)))


def _said(messages: Sequence[Message]) -> Iterator[str]:
    return (it.content for it in messages if it.role != "system" and it.content)


def test_cases(test_set_id: str, version: int | None = None) -> tuple[int, Iterator[str]]:
    """How many blind cases there are, and the text of the open ones. What a blind case asks stays
    hidden, so nobody learns here for which terms there is one."""
    lines = iter(registry.get(Evaluation).export_test_set(test_set_id, version))
    head = json.loads(next(lines))
    cases = (json.loads(line) for line in lines)
    texts = (f"{it.get('question') or ''}\n{it.get('reference') or ''}" for it in cases)
    return int(head.get("blind_cases_left_out", 0)), texts


def actor() -> str:
    return registry.get(Security).identity.current().name


def log(
    session: Session, row: MapLineRow, action: str, details: Mapping[str, str | int | None]
) -> None:
    registry.get(Security).audit.record(
        action,
        "model_line",
        row.line_id,
        dict(details),
        project_id=row.project_id,
        session=session,
    )
