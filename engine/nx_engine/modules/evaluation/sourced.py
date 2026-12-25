"""Test cases and the documents they rest on, for the modules that watch the documents.

When a document changes, `cases_from` says which cases came from it, and `change_cases` takes the
decisions of a person into a new version of the test set.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import replace

from nx_engine.contracts.evaluation import CaseChange, CasePassage, SourcedCase, TestSet
from nx_engine.modules.evaluation import testsets
from nx_engine.modules.evaluation.cases import Case, CaseOrigin, CaseText, NewCase, Passage
from nx_engine.modules.evaluation.testsets import (
    CaseHiddenError,
    CasesNotValidError,
    TestSetChangedError,
    TestSets,
)


class SourcedCases:
    def __init__(self, test_sets: TestSets, changed: Callable[[TestSet], None]) -> None:
        """`changed` is called with each new version of a test set."""
        self._test_sets = test_sets
        self._changed = changed

    def cases_from(self, line_id: str, document_ids: Collection[str]) -> list[SourcedCase]:
        wanted = frozenset(document_ids)
        found = []
        for test_set in self._test_sets.for_line(line_id):
            hidden = self._test_sets.hidden_cases(test_set.id, test_set.version)
            for case in self._test_sets.cases_for_run(
                test_set.id, test_set.version, include_blind=True
            ):
                if any(it.document_id in wanted for it in case.text.passages):
                    one = _sourced(case, test_set.version, hidden=case.id in hidden)
                    if one.is_blind:
                        named = tuple(it for it in one.passages if it.document_id in wanted)
                        one = replace(one, passages=named)
                    found.append(one)
        return found

    def blind_case(self, case_id: str, *, reason: str) -> SourcedCase:
        case, made = self._test_sets.open_blind_case(case_id, reason=reason)
        if made is not None:
            self._changed(made)
        version = (
            made.version if made is not None else self._test_sets.get(case.test_set_id).version
        )
        return _sourced(case, version, hidden=False)

    def change(self, test_set_id: str, changes: Sequence[CaseChange], *, reason: str) -> TestSet:
        now = self._test_sets.get(test_set_id)
        newest = self._test_sets.versions(test_set_id)[0].test_set.version
        if newest != now.version:
            raise TestSetChangedError(
                f"Version {newest} of this test set is prepared and not in use yet."
            )
        if not changes or any(change.remove and change.key is None for change in changes):
            raise CasesNotValidError(
                "There is nothing to change.", ["Name the case that you change or remove."]
            )
        cases = {
            case.key: case
            for case in self._test_sets.cases_for_run(test_set_id, now.version, include_blind=True)
        }
        hidden = self._test_sets.hidden_cases(test_set_id, now.version)
        for change in changes:
            case = cases.get(change.key) if change.key else None
            if case is not None and case.id in hidden:
                raise CaseHiddenError("This case is blind. Open it before you change it.")
        made = self._test_sets.change(
            test_set_id,
            base_version=now.version,
            reason=reason,
            add=[_new(change) for change in changes if change.key is None],
            update=[
                testsets.CaseChange(key=change.key, case=_corrected(cases.get(change.key), change))
                for change in changes
                if change.key is not None and not change.remove
            ],
            remove=[change.key for change in changes if change.key is not None and change.remove],
        )
        self._changed(made)
        return made


def _sourced(case: Case, version: int, *, hidden: bool) -> SourcedCase:
    return SourcedCase(
        id=case.id,
        key=case.key,
        test_set_id=case.test_set_id,
        test_set_version=version,
        is_blind=hidden,
        question=None if hidden else case.text.question,
        reference=None if hidden else case.text.reference,
        slice=case.slice,
        critical=case.critical,
        passages=tuple(
            CasePassage(
                document_id=it.document_id,
                document_version=it.document_version,
                chunk_id=it.chunk_id,
                text=None if hidden else it.text,
                document_name=it.document_name,
                page=it.page,
            )
            for it in case.text.passages
            if it.document_id
        ),
    )


def _passages(change: CaseChange) -> tuple[Passage, ...]:
    return tuple(
        Passage(
            text=it.text or "",
            document_name=it.document_name,
            document_id=it.document_id,
            document_version=it.document_version,
            chunk_id=it.chunk_id,
            page=it.page,
        )
        for it in change.passages
    )


def _new(change: CaseChange) -> NewCase:
    case = NewCase(
        text=CaseText(
            question=change.question, reference=change.reference, passages=_passages(change)
        )
    )
    return _named(case, change)


def _corrected(old: Case | None, change: CaseChange) -> NewCase:
    """Everything that the change does not name stays: importance, critical list, history."""
    if old is None:
        return _new(change)  # `TestSets.change` names the key that is unknown.
    kept = testsets.as_new(old, blind=False)
    text = replace(
        kept.text,
        question=change.question,
        reference=change.reference,
        passages=_passages(change),
    )
    return _named(replace(kept, text=text), change)


def _named(case: NewCase, change: CaseChange) -> NewCase:
    if change.slice is not None:
        case = replace(case, slice=change.slice)
    if change.written_by_model:
        case = replace(case, origin=CaseOrigin.MODEL, source_name=change.written_by_model)
    return case
