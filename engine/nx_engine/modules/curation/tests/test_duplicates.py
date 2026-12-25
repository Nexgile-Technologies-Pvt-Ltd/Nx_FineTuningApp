"""Looking for copies, removing them, and bringing them back."""

from __future__ import annotations

import json
import random
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.llm import EmbedResult, Llm, ModelNotAvailableError
from nx_engine.contracts.security import Security
from nx_engine.contracts.sources import Document, DocumentState
from nx_engine.core import registry
from nx_engine.core.errors import ConflictError, InvalidError
from nx_engine.core.types import PageRequest
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.security import FakeSecurity
from nx_engine.fakes.sources import FakeSources, Line
from nx_engine.modules.curation.categories import NewCategory
from nx_engine.modules.curation.copies.clusters import KeepReason
from nx_engine.modules.curation.copies.difference import Side
from nx_engine.modules.curation.duplicates import (
    ClusterFilter,
    DuplicateSettings,
    LookReason,
    MemberState,
    ShownIsOldError,
)
from nx_engine.modules.curation.models import DuplicateMemberRow
from nx_engine.modules.curation.privacy.rules import PrivacyAction, PrivacyRules
from nx_engine.modules.curation.runs import RunState
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT, AddDocument

FIXTURES = Path(__file__).parents[5] / "fixtures" / "curation" / "duplicates"


class NoEmbeddings(FakeLlm):
    def embed(self, *args: Any, **kwargs: Any) -> EmbedResult:
        raise ModelNotAvailableError(
            "The embedding model is not on this computer.", "Download it in Model catalogue."
        )


@pytest.fixture(autouse=True)
def llm(workspace: object) -> FakeLlm:
    """No meanings, unless a test wants them."""
    made_up = NoEmbeddings()
    registry.current().provide(Llm, made_up)
    return made_up


def spell(number: int) -> str:
    """A made-up word without digits, because digits count as numbers."""
    return "".join("bdfgklmnpr"[int(digit)] + "aeiou"[int(digit) % 5] for digit in str(number))


def words(seed: int, count: int = 200) -> str:
    chance = random.Random(seed)
    return " ".join(spell(chance.randrange(1000, 3000)) for _ in range(count))


def find(service: CurationService) -> Mapping[str, int]:
    run = service.runs.wait(service.start_duplicates(PROJECT).id, seconds=60)
    assert run.state == RunState.SUCCEEDED, run.error
    return run.result


def groups(service: CurationService) -> list[list[DuplicateMemberRow]]:
    page = service.duplicates.clusters(PROJECT, PageRequest(limit=200))
    return [service.duplicates.cluster(row.id)[1] for row in page.items]


def states(service: CurationService) -> dict[str, str]:
    return {member.document_id: member.state for group in groups(service) for member in group}


def remove_suggested(service: CurationService) -> str:
    return service.duplicates.remove_suggested(PROJECT, service.duplicates.state(PROJECT))


# ---- Acceptance criteria ---------------------------------------------------------------


def test_nothing_is_removed_before_the_user_confirms_what_was_shown(
    service: CurationService, add: AddDocument
) -> None:
    add("a.pdf", words(1))
    copy = add("a (copy).pdf", words(1))
    find(service)
    shown = service.duplicates.state(PROJECT)
    assert states(service)[copy.id] == MemberState.SUGGESTED
    assert service.duplicates.removed(PROJECT) == set()

    # Another copy appears after the screen was loaded.
    add("a (copy 2).pdf", words(1))
    find(service)
    with pytest.raises(ShownIsOldError):
        service.duplicates.remove_suggested(PROJECT, shown)
    assert service.duplicates.removed(PROJECT) == set()

    remove_suggested(service)
    assert copy.id in service.duplicates.removed(PROJECT)


def test_undo_brings_back_the_exact_state(service: CurationService, add: AddDocument) -> None:
    service.categories.add(PROJECT, [NewCategory("One")])
    category = service.categories.active(PROJECT)[0].id
    documents = [
        add(name, words(seed))
        for seed in (1, 2, 3)
        for name in (f"{seed}.pdf", f"{seed} (copy).pdf", f"{seed} (2).pdf")
    ]
    service.classification.assign(PROJECT, [d.id for d in documents], category)
    find(service)

    def everything() -> object:
        page = service.duplicates.clusters(PROJECT, PageRequest(limit=200))
        rows = [
            {column.key: getattr(row, column.key) for column in row.__table__.c}
            for cluster in page.items
            for row in (cluster, *service.duplicates.cluster(cluster.id)[1])
        ]
        return rows, service.classification.usable(PROJECT), service.duplicates.removed(PROJECT)

    before = everything()
    step = remove_suggested(service)
    assert len(service.duplicates.removed(PROJECT)) == 6
    after_first = everything()

    # One group, then the whole step.
    cluster = service.duplicates.clusters(PROJECT, PageRequest()).items[0]
    assert service.duplicates.undo(PROJECT, cluster_id=cluster.id) == 2
    assert len(service.duplicates.removed(PROJECT)) == 4
    remove_suggested(service)
    assert everything() == after_first
    service.duplicates.undo(PROJECT, batch_id=step)
    service.duplicates.undo(PROJECT, cluster_id=cluster.id)
    assert everything() == before
    with pytest.raises(ConflictError):
        service.duplicates.undo(PROJECT, batch_id=step)
    assert [(b.documents, b.removed) for b in service.duplicates.batches(PROJECT)] == [
        (2, 0),
        (6, 0),
    ]


def test_group_numbers_are_stored_and_stay(service: CurationService, add: AddDocument) -> None:
    one, two = add("a.pdf", words(1)), add("b.pdf", words(1))
    alone = add("c.pdf", words(2))
    find(service)
    first = service.duplicates.cluster_of([one.id, two.id, alone.id])
    assert set(first) == {one.id, two.id}
    assert first[one.id] == first[two.id]
    add("d.pdf", words(1))
    remove_suggested(service)
    find(service)
    assert service.duplicates.cluster_of([one.id, two.id]) == first


# ---- Corner cases ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("one", "two", "reason"),
    [
        ("a limit of 500 euros", "a limit of 5,000 euros", LookReason.NUMBERS),
        ("a limit of five hundred", "a limit of nine hundred", LookReason.NUMBERS),
        ("you must do it", "you must not do it", LookReason.NEGATIONS),
    ],
)
def test_one_changed_number_is_shown_and_never_suggested(
    service: CurationService, add: AddDocument, one: str, two: str, reason: LookReason
) -> None:
    first = add("a.pdf", words(1), f"There is {one}.")
    second = add("b.pdf", words(1), f"There is {two}.")
    find(service)
    (group,) = groups(service)
    assert [member.state for member in group] == [MemberState.KEEP, MemberState.LOOK]
    assert group[1].look_because == reason
    with pytest.raises(ShownIsOldError):
        remove_suggested(service)

    segments, _ = service.duplicates.compare(first.id, second.id)
    marked = [segment for segment in segments if segment.side is not Side.BOTH]
    assert any(segment.matters for segment in marked)

    # A person can still decide that one of them goes.
    kept = group[0].document_id
    service.duplicates.remove(group[1].cluster_id, kept, [group[1].document_id])
    assert service.duplicates.removed(PROJECT) == {group[1].document_id}


def test_a_chain_shows_its_weakest_link(service: CurationService, add: AddDocument) -> None:
    text = words(1, 400).split()
    changed_once = [spell(5000 + n) if 100 <= n < 136 else word for n, word in enumerate(text)]
    changed_twice = [
        spell(6000 + n) if 300 <= n < 336 else word for n, word in enumerate(changed_once)
    ]
    a = add("aaa.pdf", " ".join(text))
    b = add("bb.pdf", " ".join(changed_once))
    c = add("c.pdf", " ".join(changed_twice))
    find(service)
    page = service.duplicates.clusters(PROJECT, PageRequest())
    (cluster,) = page.items
    assert cluster.member_count == 3
    assert {cluster.weakest_one_id, cluster.weakest_two_id} == {a.id, c.id}
    assert cluster.weakest_likeness < service.duplicates.settings(PROJECT).near
    # Only what is like the document that stays is suggested.
    assert cluster.kept_document_id == c.id
    assert states(service) == {
        c.id: MemberState.KEEP,
        b.id: MemberState.SUGGESTED,
        a.id: MemberState.LOOK,
    }


class Meanings(FakeLlm):
    """Gives texts with the same first word the same meaning."""

    def embed(self, texts: Any, **kwargs: Any) -> EmbedResult:
        return super().embed([text.split()[0] for text in texts], **kwargs)


def test_a_translation_is_no_copy_unless_the_user_says_so(
    service: CurationService, add: AddDocument
) -> None:
    llm = Meanings()
    registry.current().provide(Llm, llm)
    english = "Safety rules for the people who work at the press. " + "They wear gloves. " * 9
    german = "Safety Regeln für die Leute, die an der Presse arbeiten. " + "Sie tragen Helme. " * 9
    one = add("rules.pdf", english, language="en")
    two = add("Regeln.pdf", german, language="de")
    find(service)
    assert groups(service) == []
    service.duplicates.save_settings(PROJECT, DuplicateSettings(across_languages=True))
    report = service.duplicates.report(PROJECT)
    assert report is not None and report.made_with != service.duplicates.made_with(PROJECT)
    asked = len(llm.embedded)
    find(service)
    assert set(states(service)) == {one.id, two.id}
    assert set(states(service).values()) == {MemberState.KEEP, MemberState.LOOK}
    assert len(llm.embedded) == asked  # nothing changed, so no text is sent again


def test_known_parts_of_a_template_can_be_ignored(
    service: CurationService, add: AddDocument
) -> None:
    frame = "This form is used for all reports of the service team. " + words(9, 300)
    for number in range(6):
        add(f"{number}.pdf", frame, f"Case: {words(100 + number, 15)}.")
    find(service)
    assert [len(group) for group in groups(service)] == [6]
    (part,) = service.duplicates.templates(PROJECT)
    assert (part.document_count, part.ignored) == (6, False)
    assert part.text.startswith("This form is used")

    service.duplicates.ignore_templates(PROJECT, {part.id}, [])
    find(service)
    assert groups(service) == []
    assert service.duplicates.templates(PROJECT)[0].document_count == 6

    service.duplicates.ignore_templates(PROJECT, set(), [f"  {frame} "])
    assert [row.ignored for row in service.duplicates.templates(PROJECT)] == [True]


def test_another_copy_is_suggested_when_the_kept_one_is_deleted(
    service: CurationService, add: AddDocument, sources: FakeSources
) -> None:
    kept = add("plan.pdf", words(1))
    first, second = add("plan copy 1.pdf", words(1)), add("plan copy.pdf", words(1))
    find(service)
    remove_suggested(service)
    assert service.duplicates.lost(PROJECT) == []

    sources.set_state(kept.id, DocumentState.DELETED)
    for look_again in (False, True):
        if look_again:
            find(service)
        (lost,) = service.duplicates.lost(PROJECT)
        assert lost.kept_document_id == kept.id
        assert set(lost.removed_document_ids) == {first.id, second.id}
    service.duplicates.keep(PROJECT, lost.suggested_document_id)
    assert service.duplicates.lost(PROJECT) == []
    other = ({first.id, second.id} - {lost.suggested_document_id}).pop()
    assert service.duplicates.removed(PROJECT) == {other}


def test_without_embeddings_the_first_two_steps_still_work(
    service: CurationService, add: AddDocument
) -> None:
    add("a.pdf", words(1)), add("b.pdf", words(1))
    add("c.pdf", words(2)), add("d.pdf", words(2) + " and one more thing")
    result = find(service)
    assert result == {"same_text": 1, "near": 1}
    report = service.duplicates.report(PROJECT)
    assert report is not None
    assert report.meaning is None
    assert report.meaning_skipped == "The embedding model is not on this computer."
    assert report.meaning_next_step == "Download it in Model catalogue."


# ---- Limits and the document to keep ----------------------------------------------------


def test_another_limit_shows_its_result_at_once(service: CurationService, add: AddDocument) -> None:
    text = words(1, 200).split()
    for changes in (0, 4, 12):
        spots = random.Random(changes).sample(range(200), changes)
        add(f"{changes}.pdf", " ".join("x" if n in spots else w for n, w in enumerate(text)))
    find(service)
    near, meaning = service.duplicates.effects(PROJECT)
    assert [effect.copies for effect in near] == sorted((e.copies for e in near), reverse=True)
    assert near[0].copies > near[-1].copies == 0
    today = next(effect for effect in near if effect.limit == 0.8)
    assert meaning[0].copies == today.copies == 1
    for effect in near:
        service.duplicates.save_settings(PROJECT, DuplicateSettings(near=effect.limit))
        assert sum(len(group) - 1 for group in groups(service)) == effect.copies
    with pytest.raises(InvalidError):
        service.duplicates.save_settings(PROJECT, DuplicateSettings(near=0.3))
    assert service.duplicates.removed(PROJECT) == set()


def test_a_person_can_choose_another_one_to_keep(
    service: CurationService, add: AddDocument
) -> None:
    good, copy = add("a.pdf", words(1)), add("a (copy).pdf", words(1))
    find(service)
    (cluster,) = service.duplicates.clusters(PROJECT, PageRequest()).items
    assert (cluster.kept_document_id, cluster.kept_because) == (good.id, KeepReason.NAME_SAYS_COPY)
    service.duplicates.keep(PROJECT, copy.id)
    find(service)
    (cluster,) = service.duplicates.clusters(PROJECT, PageRequest()).items
    assert (cluster.kept_document_id, cluster.kept_because) == (copy.id, KeepReason.BY_HAND)
    service.duplicates.keep_all(cluster.id)
    find(service)
    assert service.duplicates.clusters(PROJECT, PageRequest(), ClusterFilter.OPEN).items == []
    assert set(states(service).values()) == {MemberState.KEEP, MemberState.KEPT_BY_HAND}
    # They stay copies of each other for the split into training and test.
    assert len(service.duplicates.cluster_of([good.id, copy.id])) == 2


def test_the_one_with_a_category_stays(service: CurationService, add: AddDocument) -> None:
    service.categories.add(PROJECT, [NewCategory("One")])
    add("a.pdf", words(1))
    sorted_one = add("a (copy).pdf", words(1))
    category = service.categories.active(PROJECT)[0].id
    service.classification.assign(PROJECT, [sorted_one.id], category)
    find(service)
    (cluster,) = service.duplicates.clusters(PROJECT, PageRequest()).items
    assert (cluster.kept_document_id, cluster.kept_because) == (
        sorted_one.id,
        KeepReason.HAS_CATEGORY,
    )


def test_held_and_empty_documents_are_left_out(service: CurationService, add: AddDocument) -> None:
    for name in ("a.pdf", "b.pdf"):
        add(name, "Write to mara.beispiel@example.com.")
        add(f"empty {name}", "")
    rules = PrivacyRules(actions={**PrivacyRules().actions, "email": PrivacyAction.HOLD})
    service.screening.save_rules(PROJECT, rules, 0)
    assert find(service)["held"] == 2
    assert groups(service) == []


def test_letters_that_differ_only_in_personal_data_are_the_same(
    service: CurationService, add: AddDocument
) -> None:
    add("a.pdf", "Please write to mara.beispiel@example.com about your order from last week.")
    add("b.pdf", "Please write to paul.muster@example.org about your order from last week.")
    assert find(service)["same_text"] == 1


def test_every_decision_is_in_the_activity_log(service: CurationService, add: AddDocument) -> None:
    add("a.pdf", words(1)), add("b.pdf", words(1))
    find(service)
    step = remove_suggested(service)
    service.duplicates.undo(PROJECT, batch_id=step)
    (cluster,) = service.duplicates.clusters(PROJECT, PageRequest()).items
    service.duplicates.keep(PROJECT, cluster.kept_document_id)
    service.duplicates.keep_all(cluster.id)
    service.duplicates.ignore_templates(PROJECT, set(), ["A line"])
    security = registry.get(Security)
    assert isinstance(security, FakeSecurity)
    actions = {entry.action for entry in security.audit.entries}
    for action in (
        "duplicates_removed",
        "duplicates_brought_back",
        "duplicate_kept",
        "duplicates_all_kept",
        "template_parts_changed",
    ):
        assert f"curation.{action}" in actions


# ---- Planted copies ---------------------------------------------------------------------


def load_fixture(sources: FakeSources) -> dict[str, Document]:
    documents = {}
    for text in (FIXTURES / "documents.jsonl").read_text("utf-8").splitlines():
        item = json.loads(text)
        documents[item["id"]] = sources.add(
            item["name"],
            [Line(paragraph) for paragraph in item["paragraphs"]],
            folder=item["folder"],
            languages=(item["language"],),
        )
    return documents


def test_planted_copies_without_embeddings(service: CurationService, sources: FakeSources) -> None:
    """Every copy in the same words is found, and nothing else but the forms."""
    documents = load_fixture(sources)
    names = {document.id: key for key, document in documents.items()}
    find(service)
    planted = json.loads((FIXTURES / "pairs.json").read_text("utf-8"))
    cluster_of = service.duplicates.cluster_of(list(names))
    found_kinds = {"exact", "near", "number", "negation"}
    for pair in planted:
        one, two = documents[pair["one"]].id, documents[pair["two"]].id
        together = one in cluster_of and cluster_of.get(one) == cluster_of.get(two)
        if pair["kind"] in found_kinds:
            assert together, pair
        elif pair["kind"] in {"meaning", "translation"}:
            assert not together, pair
    now = {names[key]: state for key, state in states(service).items()}
    for name in ("travel-500", "press-not"):
        assert now[name] != MemberState.SUGGESTED
    assert {now["cooling"], now["cooling-2"]} == {MemberState.KEEP, MemberState.LOOK}
