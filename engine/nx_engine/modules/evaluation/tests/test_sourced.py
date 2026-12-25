"""Test cases that come from documents, and the decisions about them (asked for by E18.5)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nx_engine.contracts.evaluation import (
    BlindState,
    CaseChange,
    CasePassage,
    SourcedCase,
    TestSet,
)
from nx_engine.modules.evaluation.cases import BlindUseKind, CaseOrigin, Importance, Passage
from nx_engine.modules.evaluation.tests.helpers import LINE, MARKER, blind_case, open_case
from nx_engine.modules.evaluation.tests.world import World
from nx_engine.modules.evaluation.testsets import (
    CaseHiddenError,
    CaseNotFoundError,
    TestSetChangedError,
)


@pytest.fixture
def world() -> World:
    return World()


def two_sided(world: World) -> TestSet:
    """Two open cases and two blind ones. The first blind one rests on two documents."""
    first = blind_case(100)
    more = Passage(text=f"{MARKER} more", document_id="doc-1", document_name="Sample guide 1.pdf")
    text = replace(first.text, passages=(*first.text.passages, more))
    return world.test_set(
        [
            open_case(0, critical=True, importance=Importance.HIGH),
            open_case(1),
            replace(first, text=text),
            blind_case(101),
        ]
    )


def only(cases: list[SourcedCase]) -> SourcedCase:
    [case] = cases
    return case


def test_a_blind_case_shows_no_text_and_no_other_document(world: World) -> None:
    two_sided(world)
    found = list(world.service.cases_from(LINE, ["doc-1"]))
    assert MARKER not in repr(found)
    hidden = only([it for it in found if it.is_blind])
    assert [it.document_id for it in hidden.passages] == ["doc-1"]
    assert only([it for it in found if not it.is_blind]).question == "Sample question 1?"


def test_only_the_versions_in_use_count(world: World) -> None:
    test_set = two_sided(world)
    key = only(list(world.service.cases_from(LINE, ["doc-0"]))).key
    world.service.test_sets.change(test_set.id, base_version=1, reason="Sample", remove=[key])
    assert world.service.cases_from(LINE, ["doc-0"]) == []


def test_a_correction_keeps_what_it_does_not_name(world: World) -> None:
    test_set = two_sided(world)
    case = only(list(world.service.cases_from(LINE, ["doc-0"])))
    world.service.change_cases(
        test_set.id,
        [
            CaseChange(
                key=case.key,
                question="Sample question 0?",
                reference="Sample answer 0b",
                passages=(CasePassage(document_id="doc-0", document_version="2", text="New"),),
                written_by_model="Sample model",
            )
        ],
        reason="Sample",
    )
    now = only(list(world.service.cases_from(LINE, ["doc-0"])))
    full = world.service.test_sets.case(now.id)
    assert (full.critical, full.importance, full.slice) == (True, Importance.HIGH, "Motor")
    assert (full.origin, full.source_name) == (CaseOrigin.MODEL, "Sample model")
    assert full.text.passages[0].document_version == "2"
    # The old result still belongs to the old case.
    assert world.service.test_sets.case(case.id).text.reference == "Sample answer 0"


def test_opening_one_case_is_recorded_and_leaves_the_others_blind(world: World) -> None:
    test_set = two_sided(world)
    hidden = only([it for it in world.service.cases_from(LINE, ["doc-1"]) if it.is_blind])
    with pytest.raises(CaseHiddenError):
        world.service.test_sets.case(hidden.id)
    shown = world.service.blind_case(hidden.id, reason="Sample: the document changed")
    assert MARKER in (shown.question or "")
    now = world.service.get_test_set(test_set.id)
    assert (now.version, now.blind_cases, now.blind_state) == (2, 1, BlindState.BLIND)
    look = world.service.test_sets.blind_uses(test_set.id)[0]
    assert (look.kind, look.reason) == (BlindUseKind.CASE_OPENED, "Sample: the document changed")
    entry = next(e for e in world.audit.entries if e.action == "evaluation.blind_case_opened")
    assert entry.details["case_id"] == hidden.id
    assert MARKER not in repr(world.audit.entries)
    # A second look at the case is free, because it is open now.
    again = world.service.blind_case(shown.id, reason="Sample")
    assert (again, world.service.get_test_set(test_set.id).version) == (shown, 2)


def test_the_old_version_still_hides_the_case_that_was_opened(world: World) -> None:
    test_set = two_sided(world)
    hidden = only([it for it in world.service.cases_from(LINE, ["doc-1"]) if it.is_blind])
    world.service.blind_case(hidden.id, reason="Sample")
    first = world.service.get_test_set(test_set.id, version=1)
    assert (first.blind_cases, first.blind_state) == (2, BlindState.BLIND)
    with pytest.raises(TestSetChangedError):
        world.service.blind_case(hidden.id, reason="Sample")
    with pytest.raises(CaseNotFoundError):
        world.service.blind_case(LINE, reason="Sample")


def test_a_prepared_version_is_not_taken_into_use_by_accident(world: World) -> None:
    test_set = two_sided(world)
    world.service.test_sets.change(
        test_set.id, base_version=1, reason="Sample", add=[open_case(9)], put_in_use=False
    )
    with pytest.raises(TestSetChangedError, match="prepared"):
        world.service.change_cases(test_set.id, [CaseChange(question="Sample?")], reason="Sample")
    hidden = only([it for it in world.service.cases_from(LINE, ["doc-1"]) if it.is_blind])
    with pytest.raises(TestSetChangedError):
        world.service.blind_case(hidden.id, reason="Sample")
    assert world.service.get_test_set(test_set.id).version == 1
