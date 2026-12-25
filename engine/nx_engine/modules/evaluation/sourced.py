"""Test cases and the documents they rest on, for the modules that watch the documents.

When a document changes, `cases_from` says which cases came from it, and `change_cases` takes the
decisions of a person into a new version of the test set.

When a document or a person is withdrawn (MON-9), `cases_from` and `cases_with` look through all
versions, and `TestSets.delete` takes the texts away for good.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import replace

from nx_engine.contracts.evaluation import CaseChange, CasePassage, SourcedCase, TestSet
from nx_engine.modules.evaluation import testsets
from nx_engine.modules.evaluation.cases import (
    Case,
    CaseOrigin,
    CaseText,
    NewCase,
    Passage,
    normalise,
)
from nx_engine.modules.evaluation.conversations import said
from nx_engine.modules.evaluation.testsets import (
    CaseHiddenError,
    CasesNotValidError,
    TestSetChangedError,
    TestSets,
    need_reason,
)


class SourcedCases:
    def __init__(
        self,
        test_sets: TestSets,
        changed: Callable[[TestSet], None],
        *,
        may_add: Callable[[str, Sequence[NewCase]], None],
    ) -> None:
        """`changed` is called with each new version of a test set. `may_add` gets the model line
        and the cases with a new question, and raises when one of them may not be a test case."""
        self._test_sets = test_sets
        self._changed = changed
        self._may_add = may_add

    def cases_from(
        self, line_id: str, document_ids: Collection[str], *, earlier: bool = False
    ) -> list[SourcedCase]:
        wanted = frozenset(document_ids)

        def fits(case: Case) -> bool:
            return any(it.document_id in wanted for it in case.text.passages)

        if earlier:
            return [
                _only_named(case, wanted)
                for test_set in self._test_sets.for_line(line_id)
                for case in self._in_all_versions(test_set, fits)
            ]
        found = []
        for test_set in self._test_sets.for_line(line_id):
            hidden = self._test_sets.hidden_cases(test_set.id, test_set.version)
            for case in self._test_sets.cases_for_run(
                test_set.id, test_set.version, include_blind=True
            ):
                if fits(case):
                    one = _sourced(case, test_set.version, hidden=case.id in hidden)
                    found.append(_only_named(one, wanted))
        return found

    def cases_with(self, line_id: str, texts: Collection[str], *, reason: str) -> list[SourcedCase]:
        reason = need_reason(reason, "A search in the test cases")
        wanted = [words for text in texts if (words := normalise(text))]
        if not wanted:
            raise CasesNotValidError("There is nothing to look for.", ["Enter a name or a text."])
        found = []
        for test_set in self._test_sets.for_line(line_id):
            if self._test_sets.hidden_cases(test_set.id):
                self._test_sets.log_search(test_set.id, test_set.version, reason=reason)
            found += [
                _only_named(case, frozenset())
                for case in self._in_all_versions(test_set, lambda case: _holds(case, wanted))
            ]
        return found

    def _in_all_versions(
        self, test_set: TestSet, fits: Callable[[Case], bool]
    ) -> list[SourcedCase]:
        """Each case once, in the newest form that fits."""
        found: dict[str, Case] = {}
        in_use = set()
        for case in self._test_sets.cases_of_all_versions(test_set.id):
            if case.in_version(test_set.version):
                in_use.add(case.key)
            if fits(case):
                found[case.key] = case
        hidden = self._test_sets.hidden_cases(test_set.id)
        return [
            replace(
                _sourced(
                    case,
                    test_set.version
                    if case.in_version(test_set.version)
                    else case.last_version or case.first_version,
                    hidden=case.id in hidden,
                ),
                in_use=case.key in in_use,
            )
            for case in found.values()
        ]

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
        add = [_new(change) for change in changes if change.key is None]
        update = [
            testsets.CaseChange(key=change.key, case=_corrected(cases.get(change.key), change))
            for change in changes
            if change.key is not None and not change.remove
        ]
        new = [*add, *self.new_questions(test_set_id, now.version, update)]
        self._may_add(now.line_id, new)
        made = self._test_sets.change(
            test_set_id,
            base_version=now.version,
            reason=reason,
            add=add,
            update=update,
            remove=[change.key for change in changes if change.key is not None and change.remove],
        )
        self._changed(made)
        return made

    def new_questions(
        self, test_set_id: str, version: int, update: Sequence[testsets.CaseChange]
    ) -> list[NewCase]:
        """The corrected cases that ask something else than before."""
        if not update:
            return []
        before = {
            case.key: said(case.text)
            for case in self._test_sets.cases_for_run(test_set_id, version, include_blind=True)
        }
        return [it.case for it in update if said(it.case.text) != before.get(it.key)]


def _only_named(case: SourcedCase, document_ids: Collection[str]) -> SourcedCase:
    """A blind case says only which of these documents it names."""
    if not case.is_blind:
        return case
    return replace(
        case, passages=tuple(it for it in case.passages if it.document_id in document_ids)
    )


def _holds(case: Case, wanted: Sequence[str]) -> bool:
    texts = [normalise(text) for text in _texts(case) if text]
    return any(_begins_a_word(words, text) for words in wanted for text in texts)


def _begins_a_word(words: str, text: str) -> bool:
    """“li” begins a word of “ask li wei”, and none of “the policy”. Some scripts have no spaces
    between words, so outside of ASCII the place does not matter."""
    return f" {words}" in f" {text}" or (not words[0].isascii() and words in text)


def _texts(case: Case) -> Iterator[str | None]:
    """Everything in a case that somebody wrote."""
    text = case.text
    yield from (text.question, text.reference, text.note, case.group, case.source_name)
    yield from (turn.content for turn in text.history)
    for passage in text.passages:
        yield from (passage.text, passage.document_name, passage.heading)
    if text.check is not None:
        yield from (*text.check.say, *text.check.not_say)
        for rule in text.check.rules:
            yield from rule.words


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
