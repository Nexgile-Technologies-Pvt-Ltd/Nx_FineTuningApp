"""Old versions in the database: suggestions, decisions of the owner, and what they change."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.curation import DatasetUse, StaleReason
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.sources import DocumentState, PassageKind
from nx_engine.core import registry
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError
from nx_engine.fakes.sources import FakeSources, Line
from nx_engine.modules.curation.duplicates import LookReason
from nx_engine.modules.curation.old_versions import (
    DocumentVersionState,
    Family,
    FamilyFilter,
    Member,
    VersionDecisionKind,
    VersionsShownAreOldError,
)
from nx_engine.modules.curation.runs import RunKind
from nx_engine.modules.curation.service import CurationService
from nx_engine.modules.curation.versions.order import VersionQuestionKind

from .conftest import PROJECT, AddDocument, logged
from .test_chunks import chunks_of, cut_all, sort_all
from .test_duplicates import NoEmbeddings, find, groups, words

FIXTURES = Path(__file__).parents[5] / "fixtures" / "curation" / "versions"
OWNER = "SAMPLE Olga Owner"


@pytest.fixture(autouse=True)
def the_day(service: CurationService) -> None:
    service.old_versions.today = lambda: date(2026, 12, 25)


def look(service: CurationService) -> Mapping[str, int]:
    return service.runs.now(RunKind.VERSIONS, PROJECT).counts


def families(service: CurationService) -> list[Family]:
    return service.old_versions.families(PROJECT)


def members(service: CurationService) -> dict[str, Member]:
    return {member.id: member for family in families(service) for member in family.members}


def retire(service: CurationService, document_id: str) -> None:
    """Confirm what the app suggests."""
    now = members(service)[document_id].judgement
    assert now.successor_id and now.replaced_from
    service.old_versions.retire(
        PROJECT,
        document_id,
        successor_id=now.successor_id,
        retired_from=now.replaced_from,
        owner_name=OWNER,
    )


@pytest.fixture
def two(service: CurationService, add: AddDocument) -> tuple[str, str]:
    """Two versions of one policy. The second one applies since 1 June 2025."""
    ids = (
        add("Travel policy v1.pdf", "Effective from 1 January 2024.", words(1, 40)).id,
        add("Travel policy v2.pdf", "Effective from 1 June 2025.", words(2, 40)).id,
    )
    sort_all(service, ids)
    look(service)
    cut_all(service)
    return ids


def test_planted_versions(service: CurationService, sources: FakeSources) -> None:
    """Chains, areas that overlap, days in the future, and four languages."""
    ids = {}
    for line in (FIXTURES / "documents.jsonl").read_text("utf-8").splitlines():
        item = json.loads(line)
        first, *rest = item["paragraphs"]
        ids[item["id"]] = sources.add(
            item["name"],
            [Line(first, PassageKind.TITLE), *map(Line, rest)],
            folder=item["folder"],
            languages=(item["language"],),
        ).id
    expected = json.loads((FIXTURES / "expected.json").read_text("utf-8"))
    assert expected["today"] == service.old_versions.today().isoformat()
    # Also after a look for copies, which finds that all of them are nearly the same.
    registry.current().provide(Llm, NoEmbeddings())
    find(service)
    look(service)
    names = {document_id: key for key, document_id in ids.items()}
    found: dict[str, dict[str, Any]] = {
        names[document_id]: {
            "state": member.state,
            "successor": names.get(member.successor_id or ""),
            "questions": list(member.judgement.questions),
            "elsewhere": [names[key] for key in member.judgement.elsewhere],
            "partly": [names[key] for key in member.judgement.partly_replaced_by],
        }
        for document_id, member in members(service).items()
    }
    wanted = {key: row for key, row in expected["documents"].items() if row["state"]}
    assert found == wanted


def test_nothing_is_retired_by_similarity_alone(service: CurationService, add: AddDocument) -> None:
    """Nearly the same text, and the newer file even says so in its name. That is not enough."""
    registry.current().provide(Llm, NoEmbeddings())
    text = words(1, 200)
    old = add("Return rules.pdf", text)
    new = add("Return rules new.pdf", text + " One more sentence.")
    sort_all(service, [old.id, new.id])
    assert find(service)["near"] == 1
    look(service)
    assert families(service) == []

    # With version numbers the app asks for the date. It still suggests nothing.
    old = add("Return rules v1.pdf", text, document_id=old.id)
    new = add("Return rules v2.pdf", text + " One more sentence.", document_id=new.id)
    look(service)
    now = members(service)
    assert now[old.id].state is DocumentVersionState.IN_FORCE
    assert now[new.id].judgement.questions == (VersionQuestionKind.DATE_MISSING,)
    with pytest.raises(VersionsShownAreOldError):
        service.old_versions.retire(
            PROJECT,
            old.id,
            successor_id=new.id,
            retired_from=date(2026, 1, 1),
            owner_name=OWNER,
        )
    assert service.old_versions.retired(PROJECT) == set()

    # The search for copies does not suggest to remove one of two versions either.
    find(service)
    ((_, other),) = groups(service)
    assert other.look_because == LookReason.VERSIONS


def test_the_date_is_asked_and_not_guessed(service: CurationService, add: AddDocument) -> None:
    old = add("Price list v1.pdf", "Valid from 2025-01-01.", words(1, 30))
    new = add("Price list v2.pdf", "Valid from 03/04/2026.", words(2, 30))
    look(service)
    assert members(service)[new.id].judgement.questions == (VersionQuestionKind.DATE_UNCLEAR,)
    say(service, new.id, effective_from=date(2026, 4, 3))
    now = members(service)
    assert (now[old.id].state, now[old.id].successor_id) == (DocumentVersionState.REPLACED, new.id)
    assert now[new.id].state is DocumentVersionState.IN_FORCE
    # Empty again means: as it was read.
    say(service, new.id)
    assert members(service)[new.id].state is DocumentVersionState.ASK
    # An answer is about the file that the person saw.
    say(service, new.id, effective_from=date(2026, 4, 3))
    add("Price list v2.pdf", "Valid from 05/06/2026.", words(3, 30), document_id=new.id)
    assert members(service)[new.id].judgement.questions == (VersionQuestionKind.CHANGED,)
    assert service.old_versions.not_read(PROJECT) == 1
    assert look(service) == {"kept": 1, "read": 1}
    assert members(service)[new.id].judgement.questions == (VersionQuestionKind.DATE_UNCLEAR,)


def say(
    service: CurationService,
    document_id: str,
    *,
    effective_from: date | None = None,
    version: str | None = None,
    typed_regions: list[str] | None = None,
) -> None:
    service.old_versions.answer(
        PROJECT,
        document_id,
        effective_from=effective_from,
        version=version,
        typed_regions=typed_regions,
    )


def test_an_answer_has_to_make_sense(service: CurationService, two: tuple[str, str]) -> None:
    with pytest.raises(InvalidError, match="too far away"):
        say(service, two[0], effective_from=date(202, 6, 1))
    with pytest.raises(InvalidError, match="no number"):
        say(service, two[0], version="final")
    with pytest.raises(NotFoundError):
        say(service, "01900000-0000-7000-8000-00000000dead", version="2")


def test_two_versions_for_two_areas_both_stay(
    service: CurationService, two: tuple[str, str]
) -> None:
    old, new = two
    assert members(service)[old].state is DocumentVersionState.REPLACED
    say(service, old, typed_regions=["Germany"])
    assert members(service)[old].judgement.questions == (VersionQuestionKind.AREA_MISSING,)
    say(service, new, typed_regions=["austria", " Switzerland "])
    now = members(service)
    assert {now[key].state for key in two} == {DocumentVersionState.IN_FORCE}
    assert now[old].judgement.elsewhere == (new,)
    assert now[new].version.regions == ("AT", "CH")
    assert {chunk.document_id for chunk in chunks_of(service)} == set(two)
    with pytest.raises(VersionsShownAreOldError):
        service.old_versions.retire(
            PROJECT, old, successor_id=new, retired_from=date(2025, 6, 1), owner_name=OWNER
        )


def test_a_retired_document_gives_no_chunks_and_stays_in_the_history(
    service: CurationService, two: tuple[str, str]
) -> None:
    old, new = two
    before = [chunk.id for chunk in chunks_of(service, old)]
    service.record_use(DatasetUse("version-1", "SAMPLE rules v1", tuple(before)))
    retire(service, old)
    assert members(service)[old].state is DocumentVersionState.RETIRED

    # At once, and also after the next run.
    assert {chunk.document_id for chunk in chunks_of(service)} == {new}
    assert cut_all(service)["retired"] == 1
    assert {chunk.document_id for chunk in chunks_of(service)} == {new}
    # What was made from it can still be read, and is known.
    assert [service.get_chunk(key).document_id for key in before] == [old] * len(before)
    assert service.get_stale_chunks(before) == dict.fromkeys(
        before, (StaleReason.DOCUMENT_WITHDRAWN,)
    )
    (used,) = service.chunks.used_in([old, new])[old]
    assert (used.name, used.chunks) == ("SAMPLE rules v1", len(before))

    (decision,) = service.old_versions.history([old])[old]
    assert (decision.kind, decision.owner_name) == (VersionDecisionKind.RETIRED, OWNER)
    assert decision.entered_by == "Local user"
    assert (decision.successor_id, decision.retired_from) == (new, date(2025, 6, 1))
    assert decision.evidence["document"]["date_quotes"] == ["Effective from 1 January 2024"]
    assert decision.evidence["successor"]["effective_from"] == "2025-06-01"
    assert decision.evidence["successor_name"] == "Travel policy v2.pdf"

    # Only once.
    with pytest.raises(VersionsShownAreOldError):
        service.old_versions.retire(
            PROJECT, old, successor_id=new, retired_from=date(2025, 6, 1), owner_name=OWNER
        )


def test_it_needs_the_name_of_the_owner(service: CurationService, two: tuple[str, str]) -> None:
    with pytest.raises(InvalidError, match="name of the owner"):
        service.old_versions.retire(
            PROJECT,
            two[0],
            successor_id=two[1],
            retired_from=date(2025, 6, 1),
            owner_name="  ",
        )
    assert service.old_versions.retired(PROJECT) == set()


def test_the_old_version_stays_until_the_new_one_starts(
    service: CurationService, two: tuple[str, str]
) -> None:
    old, new = two
    say(service, new, effective_from=date(2027, 3, 1))
    assert members(service)[old].state is DocumentVersionState.REPLACED_LATER
    retire(service, old)
    assert members(service)[old].state is DocumentVersionState.RETIRES_LATER
    service.old_versions.today = lambda: date(2027, 2, 28)
    assert {chunk.document_id for chunk in chunks_of(service)} == {old, new}
    # On that day nobody has to do anything.
    service.old_versions.today = lambda: date(2027, 3, 1)
    assert {chunk.document_id for chunk in chunks_of(service)} == {new}
    assert members(service)[old].state is DocumentVersionState.RETIRED


def test_a_retired_document_can_be_brought_back_with_a_reason(
    service: CurationService, two: tuple[str, str]
) -> None:
    old, _ = two
    back = service.old_versions.bring_back
    with pytest.raises(ConflictError, match="in use already"):
        back(PROJECT, old, owner_name=OWNER, reason="Old cases")
    retire(service, old)
    with pytest.raises(InvalidError, match="no reason"):
        back(PROJECT, old, owner_name=OWNER, reason=" ")
    back(PROJECT, old, owner_name=OWNER, reason="Cases from 2024 are still open")
    assert old in {chunk.document_id for chunk in chunks_of(service)}
    # The app does not suggest it again, and both decisions are there.
    assert members(service)[old].state is DocumentVersionState.KEPT
    newest, first = service.old_versions.history([old])[old]
    assert (newest.kind, first.kind) == (
        VersionDecisionKind.BROUGHT_BACK,
        VersionDecisionKind.RETIRED,
    )
    assert newest.reason == "Cases from 2024 are still open"
    # The owner can retire it again.
    retire(service, old)
    assert service.old_versions.retired(PROJECT) == {old}


def test_the_owner_can_keep_both_and_is_asked_again_only_about_a_new_version(
    service: CurationService, two: tuple[str, str], add: AddDocument
) -> None:
    old, new = two
    service.old_versions.keep(PROJECT, [old, new], owner_name=OWNER, reason="")
    now = members(service)
    assert (now[old].state, now[new].state) == (
        DocumentVersionState.KEPT,
        DocumentVersionState.IN_FORCE,
    )
    assert not families(service)[0].matches(FamilyFilter.OPEN)
    # Another version takes the place of the second one. That is no new question for the first.
    add("Travel policy v3.pdf", "Effective from 1 June 2026.", words(3, 40))
    look(service)
    now = members(service)
    assert (now[old].state, now[new].state) == (
        DocumentVersionState.KEPT,
        DocumentVersionState.REPLACED,
    )
    # One in between is.
    add("Travel policy v1.5.pdf", "Effective from 1 January 2025.", words(4, 40))
    look(service)
    assert members(service)[old].state is DocumentVersionState.REPLACED


def test_a_copy_that_was_removed_replaces_nothing(
    service: CurationService, add: AddDocument
) -> None:
    registry.current().provide(Llm, NoEmbeddings())
    text = words(1, 200)
    old = add("Travel policy v1.pdf", "Effective from 1 January 2024.", text)
    new = add("Travel policy v2.pdf", "Effective from 1 June 2025.", text)
    look(service)
    find(service)
    ((keep, other),) = groups(service)
    assert {keep.document_id, other.document_id} == {old.id, new.id}
    service.duplicates.keep(PROJECT, old.id)
    service.duplicates.remove(keep.cluster_id, old.id, [new.id])
    assert families(service) == []


def test_when_the_new_version_is_gone_the_screen_can_say_so(
    service: CurationService, two: tuple[str, str], sources: FakeSources
) -> None:
    old, new = two
    retire(service, old)
    sources.set_state(new, DocumentState.DELETED)
    ((member,),) = [family.members for family in families(service)]
    assert (member.id, member.state) == (old, DocumentVersionState.RETIRED)
    service.old_versions.bring_back(PROJECT, old, owner_name=OWNER, reason="Nothing replaces it")
    assert service.old_versions.retired(PROJECT) == set()


def test_a_person_can_say_that_two_documents_belong_together(
    service: CurationService, add: AddDocument
) -> None:
    old = add("Trips.pdf", "Effective from 1 January 2024.", words(1, 30))
    look(service)
    new = add("How we travel.pdf", "Effective from 1 June 2025.", words(2, 30))
    assert families(service) == []
    with pytest.raises(InvalidError, match="same document"):
        service.old_versions.link(PROJECT, old.id, old.id)
    service.old_versions.link(PROJECT, new.id, old.id)
    assert members(service)[old.id].successor_id == new.id


def test_a_new_name_is_found_by_the_title_when_the_text_is_nearly_the_same(
    service: CurationService, add: AddDocument
) -> None:
    registry.current().provide(Llm, NoEmbeddings())
    title, text = Line("Rules for parental leave", PassageKind.TITLE), words(1, 200)
    old = add("Parental leave.pdf", title, "Effective from 1 January 2024.", text)
    new = add("Family time.pdf", title, "Effective from 1 June 2025.", text)
    other = add("Press.pdf", title, "Effective from 1 June 2026.", words(5, 200))
    look(service)
    assert families(service) == []
    find(service)
    now = members(service)
    assert other.id not in now
    assert now[old.id].successor_id == new.id


def test_contracts_with_two_customers_are_no_versions_of_each_other(
    service: CurationService, add: AddDocument
) -> None:
    """After redaction both names are the same. The app compares the real ones."""
    add("Contract with Mr Paul Muster v1.pdf", "Effective from 1 January 2024.", words(1, 30))
    add("Contract with Ms Anna Beispiel v2.pdf", "Effective from 1 June 2025.", words(1, 30))
    look(service)
    assert families(service) == []


def test_documents_on_hold_and_deleted_originals(
    service: CurationService, two: tuple[str, str], add: AddDocument
) -> None:
    old, new = two
    # Nobody can read the original again, and its chunks are still in use.
    service.originals.delete(PROJECT, old)
    look(service)
    assert members(service)[old].state is DocumentVersionState.REPLACED
    retire(service, old)
    assert {chunk.document_id for chunk in chunks_of(service)} == {new}
    held = add("Travel policy v3.pdf", "Effective from 1 June 2026.", words(3, 40))
    service.screening.screen(held)
    service.screening.decide(held.id, release=False, seen=[])
    assert look(service)["held"] == 1
    assert held.id not in members(service)
    assert service.old_versions.not_read(PROJECT) == 0


def test_the_activity_log_names_no_text_and_no_owner(
    service: CurationService, two: tuple[str, str]
) -> None:
    old, new = two
    say(service, new, version="2.0")
    service.old_versions.link(PROJECT, old, new)
    service.old_versions.keep(PROJECT, [old], owner_name=OWNER, reason="A reason")
    retire(service, old)
    service.old_versions.bring_back(PROJECT, old, owner_name=OWNER, reason="A reason")
    entries = logged()
    assert {
        "curation.version_facts_changed",
        "curation.versions_linked",
        "curation.versions_kept",
        "curation.document_retired",
        "curation.document_brought_back",
    } <= {entry.action for entry in entries}
    assert OWNER not in str(entries)
    assert "A reason" not in str(entries)
    assert "Effective from" not in str(entries)
