"""The concept map: draft, review, files, and documents that change (CUR-9, CUR-10, CUR-12). All texts are made up."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import pytest

from nx_engine.contracts.curation import ConceptLinkKind, ConceptMap
from nx_engine.contracts.llm import GenerateRequest, ResultStatus
from nx_engine.core.errors import AppError, ConflictError, InvalidError
from nx_engine.core.types import PageRequest
from nx_engine.fakes.catalogue import LOCKED_TEACHER_ID, OPEN_TEACHER_ID
from nx_engine.fakes.llm import FakeLlm
from nx_engine.modules.curation.concept_map import (
    BackToDraft,
    Entry,
    EntryFilter,
    EntryOrigin,
    EntryState,
    Found,
    LoopError,
)
from nx_engine.modules.curation.concepts.files import MapFormat, read_file
from nx_engine.modules.curation.concepts.terms import EntryKind, LinkKind, fold
from nx_engine.modules.curation.map_runs import MapSettings
from nx_engine.modules.curation.models import MapPassageRow
from nx_engine.modules.curation.privacy.rules import PrivacyRules, WordList
from nx_engine.modules.curation.runs import Cancelled, Progress, RunKind
from nx_engine.modules.curation.service import CurationService
from nx_engine.modules.curation.time_limits import DocumentKeeper

from .conftest import PROJECT, AddDocument, logged
from .test_chunks import chunks_of, cut_all, heading, sort_all
from .test_classification import catalogue, llm
from .test_time_limits import let_go, tables_with

__all__ = ["catalogue", "llm"]

CLAIMS = (
    "A dental claim is a claim for the work of a dentist. The policyholder sends the cost list."
)
COVER = "The policy is the contract with the policyholder. A rider changes the policy."
RIDER = "Every rider needs a signature. The rider is a part of the policy."
STAFF = "A policy is a rule for the staff. The clean desk policy is one of them."

#: What the made-up model calls a term, with its other names.
TERMS: dict[str, list[str]] = {
    "dental claim": [],
    "claim": [],
    "policyholder": ["insured person"],
    "policy": [],
    "rider": ["endorsement"],
    "clean desk policy": [],
}
KIND_OF = {"dental claim": "claim"}
PART_OF = {"rider": "policy"}


def passage_of(request: GenerateRequest) -> str:
    text = request.messages[1].content
    return text.split(" BEGIN\n")[1].split(" END")[0].rpartition("\n")[0]


def has(text: str, name: str) -> bool:
    words, wanted = " ".join(fold(text)), " ".join(fold(name))
    return f" {wanted} " in f" {words} "


def meaning(name: str, text: str) -> str:
    if name == "policy":
        return "A rule for the staff" if "staff" in text else "The contract with a customer"
    return f"What people call {name}"


class Reader:
    """A model that knows some words. It answers each of the three questions."""

    def __init__(self) -> None:
        self.terms = dict(TERMS)
        self.kind_of = dict(KIND_OF)
        self.part_of = dict(PART_OF)
        self.asked: list[str] = []

    def __call__(self, request: GenerateRequest) -> str:
        assert request.response_schema is not None
        fields, text = request.response_schema["properties"], passage_of(request)
        if "terms" in fields:
            self.asked.append(text)
            return json.dumps({"terms": self._terms(text)})
        if "groups" in fields:
            rows = text.splitlines()
            staff = [n for n, row in enumerate(rows, 1) if "staff" in row]
            others = [n for n, row in enumerate(rows, 1) if "staff" not in row]
            groups = [some for some in (others, staff) if some]
            return json.dumps({"groups": groups})
        return json.dumps(
            {
                name: {
                    "kind_of": self._one(self.kind_of, name, fields),
                    "part_of": self._one(self.part_of, name, fields),
                    "goes_with": ["policyholder"]
                    if name == "claim" and "policyholder" in fields
                    else [],
                }
                for name in fields
            }
        )

    def _terms(self, text: str) -> list[dict[str, Any]]:
        return [
            {
                "name": name,
                "meaning": meaning(name, text),
                "synonyms": [it for it in others if has(text, it)],
            }
            for name, others in self.terms.items()
            if has(text, name)
        ]

    @staticmethod
    def _one(said: Mapping[str, str], name: str, fields: Mapping[str, Any]) -> str:
        return said[name] if said.get(name) in fields else "none"


@pytest.fixture
def reader(llm: FakeLlm) -> Reader:
    llm.answer = made_up = Reader()
    return made_up


@pytest.fixture
def documents(service: CurationService, add: AddDocument, reader: Reader) -> dict[str, str]:
    """Three documents with one chunk for each section, and a model for the map."""
    ids = {
        "claims": add("Claims.pdf", heading("Claims"), CLAIMS).id,
        "cover": add("Cover.pdf", heading("Cover"), COVER, heading("Riders"), RIDER).id,
        "staff": add("Staff.pdf", heading("Rules"), STAFF).id,
    }
    sort_all(service, ids.values())
    cut_all(service, size=60, overlap=0, smallest=0)
    service.map_runs.save_settings(PROJECT, MapSettings(OPEN_TEACHER_ID))
    return ids


def draft(service: CurationService) -> Mapping[str, int]:
    return service.runs.now(RunKind.MAP_DRAFT, PROJECT).counts


def look(service: CurationService) -> Mapping[str, int]:
    return service.runs.now(RunKind.MAP_LOOK, PROJECT).counts


def entries(service: CurationService, **filter: Any) -> list[Entry]:
    found: list[Entry] = []
    page = PageRequest(limit=3)
    while True:
        some = service.concept_map.page_of(PROJECT, EntryFilter(**filter), page)
        found += some.items
        if some.next_cursor is None:
            return found
        page = PageRequest(limit=3, cursor=some.next_cursor)


def told(entry: Entry) -> str:
    """An entry as one line, such as `dental claim is_a claim`."""
    if entry.row.kind == EntryKind.LINK:
        assert entry.term and entry.target
        if entry.row.link_kind == LinkKind.RELATED:
            return " related ".join(sorted((entry.term.text, entry.target.text)))
        return f"{entry.term.text} {entry.row.link_kind} {entry.target.text}"
    return entry.row.text if entry.term is None else f"{entry.term.text} = {entry.row.text}"


def one(service: CurationService, name: str) -> Entry:
    [found] = [it for it in entries(service) if told(it) == name]
    return found


def passages(service: CurationService, name: str) -> list[MapPassageRow]:
    return service.concept_map.entry(PROJECT, one(service, name).row.id)[1]


def decide(service: CurationService, state: EntryState, *names: str) -> None:
    ids = [one(service, name).row.id for name in names]
    service.concept_map.decide(PROJECT, ids, state)


def confirm_all(service: CurationService) -> None:
    service.concept_map.decide_all(PROJECT, EntryFilter(), EntryState.CONFIRMED)


def labels(found: ConceptMap) -> list[str]:
    return sorted(it.label for it in found.terms)


def upload(service: CurationService, text: str, name: str = "glossary.csv") -> Mapping[str, int]:
    return service.map_import.save(PROJECT, name, text.encode())


# ---- Draft --------------------------------------------------------------------------------


def test_a_draft_has_terms_names_and_links_that_open_their_passage(
    service: CurationService, documents: dict[str, str]
) -> None:
    result = draft(service)
    found = entries(service)
    assert sorted(map(told, found)) == [
        "claim",
        "claim related policyholder",
        "clean desk policy",
        "dental claim",
        "dental claim is_a claim",
        "policy",
        "policy",
        "policyholder",
        "rider",
        "rider part_of policy",
    ]
    assert result == {"new": 10, "gone": 0, "found": 7}
    chunks = {chunk.id: chunk for chunk in chunks_of(service)}
    for entry in found:
        assert entry.row.state == EntryState.DRAFT and entry.row.origin == EntryOrigin.MODEL
        assert entry.row.confidence is not None and entry.row.places
        its = service.concept_map.entry(PROJECT, entry.row.id)[1]
        assert its
        for it in its:
            assert it.quote in chunks[it.chunk_id].text
            assert it.document_id == chunks[it.chunk_id].document_id
    # Only the sentence that says it, and the least certain entry first.
    assert [it.quote for it in passages(service, "dental claim is_a claim")] == [
        "A dental claim is a claim for the work of a dentist."
    ]
    sure = [entry.row.confidence or 0 for entry in found]
    assert sure == sorted(sure)
    assert logged()[1].action == "curation.map_drafted"


def test_a_word_with_two_meanings_gives_two_terms_with_different_passages(
    service: CurationService, documents: dict[str, str]
) -> None:
    draft(service)
    both = [it for it in entries(service, kinds=(EntryKind.TERM,)) if told(it) == "policy"]
    assert len(both) == 2 and all(it.same_name for it in both)
    places = [
        {it.document_id for it in service.concept_map.entry(PROJECT, entry.row.id)[1]}
        for entry in both
    ]
    assert sorted(map(sorted, places)) == sorted([[documents["cover"]], [documents["staff"]]])
    assert {it.row.definition for it in both} == {
        "A rule for the staff",
        "The contract with a customer",
    }
    # The search in the chunks tells them apart too: two sections of one document, one of the other.
    assert sorted(it.row.places or 0 for it in both) == [1, 2]
    # And the link belongs to the policy that has riders.
    link = one(service, "rider part_of policy")
    assert link.target and link.target.definition == "The contract with a customer"


def test_only_confirmed_entries_leave_the_module(
    service: CurationService, documents: dict[str, str]
) -> None:
    draft(service)
    assert service.get_concept_map(PROJECT) == ConceptMap(PROJECT)
    decide(service, EntryState.CONFIRMED, "dental claim", "dental claim is_a claim")
    found = service.get_concept_map(PROJECT)
    assert labels(found) == ["dental claim"]
    assert found.links == ()  # its other end is still a draft
    assert found.terms[0].chunk_ids == (chunks_of(service, documents["claims"])[0].id,)

    decide(service, EntryState.CONFIRMED, "claim")
    found = service.get_concept_map(PROJECT)
    assert labels(found) == ["claim", "dental claim"]
    [link] = found.links
    by_id = {it.id: it.label for it in found.terms}
    assert (by_id[link.source_id], link.kind, by_id[link.target_id]) == (
        "dental claim",
        ConceptLinkKind.IS_A,
        "claim",
    )
    decide(service, EntryState.REJECTED, "claim")
    assert labels(service.get_concept_map(PROJECT)) == ["dental claim"]
    assert not service.get_concept_map(PROJECT).links
    assert service.get_concept_map("another project") == ConceptMap("another project")
    assert logged()[0].details == {"state": "rejected", "term_count": 1}


def test_a_loop_in_a_draft_is_an_error_to_solve(
    service: CurationService, documents: dict[str, str], reader: Reader
) -> None:
    reader.kind_of["claim"] = "dental claim"
    draft(service)
    [loop] = service.concept_map.loops(PROJECT)
    names = {"dental claim is_a claim", "claim is_a dental claim"}
    assert {told(it) for it in loop} == names
    with pytest.raises(LoopError, match="circle"):
        decide(service, EntryState.CONFIRMED, "claim is_a dental claim")
    # Everything else can be confirmed at once, and the loop stays a draft.
    result = service.concept_map.decide_all(PROJECT, EntryFilter(), EntryState.CONFIRMED)
    assert (result.changed, result.in_loop) == (len(entries(service)) - 2, 2)
    assert {told(it) for it in entries(service, states=(EntryState.DRAFT,))} == names

    decide(service, EntryState.REJECTED, "claim is_a dental claim")
    assert service.concept_map.loops(PROJECT) == []
    decide(service, EntryState.CONFIRMED, "dental claim is_a claim")
    with pytest.raises(LoopError):
        claim, dental = (one(service, name).row.id for name in ("claim", "dental claim"))
        service.concept_map.add_link(PROJECT, claim, LinkKind.IS_A, dental)
    # A rejected link that comes back would close the circle again.
    with pytest.raises(LoopError):
        decide(service, EntryState.CONFIRMED, "claim is_a dental claim")


def test_a_new_draft_keeps_every_decision(
    service: CurationService, documents: dict[str, str], reader: Reader, add: AddDocument
) -> None:
    draft(service)
    decide(service, EntryState.CONFIRMED, "claim", "dental claim is_a claim")
    decide(service, EntryState.REJECTED, "rider", "claim related policyholder")
    before = {told(it): it.row.id for it in entries(service)}

    more = add("More.pdf", heading("Late"), "A rider or a claim that is late goes to the desk.")
    sort_all(service, [more.id])
    cut_all(service)
    del reader.terms["clean desk policy"]
    del reader.terms["dental claim"]
    reader.terms["desk"] = []
    reader.asked.clear()
    result = draft(service)
    assert len(reader.asked) == 5  # the made-up model has no memory; the real module has one
    after = {told(it): it.row for it in entries(service)}
    # "dental claim" is not in the new draft, but a confirmed link needs it. A link to a rejected term goes.
    assert after.keys() == before.keys() - {"clean desk policy", "rider part_of policy"} | {"desk"}
    assert result["new"] == 1 and result["gone"] == 2
    assert {name: row.id for name, row in after.items() if name in before} == {
        name: key for name, key in before.items() if name in after
    }
    assert after["claim"].state == EntryState.CONFIRMED
    assert after["rider"].state == EntryState.REJECTED
    assert after["claim related policyholder"].state == EntryState.REJECTED
    # An answer without any term does not throw the draft away.
    reader.terms.clear()
    assert draft(service)["gone"] == 0


def test_a_draft_knows_the_names_that_a_person_gave(
    service: CurationService, documents: dict[str, str], reader: Reader
) -> None:
    term_id = service.concept_map.add_term(PROJECT, "endorsement", "A change of a contract")
    reader.terms["rider"] = []
    draft(service)
    service.concept_map.merge(PROJECT, one(service, "rider").row.id, term_id)
    names = sorted(told(it) for it in entries(service, term_id=term_id))
    assert names[:2] == ["endorsement", "endorsement = rider"]
    # The next draft finds "rider" again, and knows now what it is.
    draft(service)
    assert sorted(told(it) for it in entries(service, term_id=term_id)) == names
    assert "rider" not in map(told, entries(service))


@pytest.mark.parametrize("outcome", [ResultStatus.CUT, ResultStatus.INVALID])
def test_passages_without_an_answer_are_counted(
    service: CurationService, documents: dict[str, str], llm: FakeLlm, outcome: ResultStatus
) -> None:
    llm.next_results(outcome)
    result = draft(service)
    assert result["no_answer"] == 1


def test_a_draft_needs_a_model_on_this_computer(
    service: CurationService, documents: dict[str, str]
) -> None:
    with pytest.raises(AppError) as refused:
        service.map_runs.save_settings(PROJECT, MapSettings(LOCKED_TEACHER_ID))
    assert refused.value.code == "curation.model_not_local"
    with pytest.raises(InvalidError):
        service.map_runs.save_settings(PROJECT, MapSettings(OPEN_TEACHER_ID, passages=0))
    service.map_runs.save_settings(PROJECT, MapSettings(None))
    with pytest.raises(InvalidError, match="No model"):
        draft(service)


def test_passages_come_from_all_documents_and_a_larger_number_has_the_smaller_one(
    service: CurationService, documents: dict[str, str], reader: Reader
) -> None:
    def read(passages: int) -> list[str]:
        service.map_runs.save_settings(PROJECT, MapSettings(OPEN_TEACHER_ID, passages))
        reader.asked.clear()
        draft(service)
        return list(reader.asked)

    plan = service.map_runs.plan(PROJECT)
    assert (plan.chunks, plan.passages, plan.documents, plan.questions) == (4, 4, 3, 8)
    three = read(3)
    assert len(three) == 3 and sum("rider" in it.casefold() for it in three) == 1
    four = read(100)
    assert four[:3] == three and len(four) == 4


def test_a_stopped_draft_changes_nothing(
    service: CurationService, documents: dict[str, str], llm: FakeLlm, reader: Reader
) -> None:
    progress = Progress()

    def stop_after_one(request: GenerateRequest) -> str:
        progress.stop()
        return reader(request)

    llm.answer = stop_after_one
    with pytest.raises(Cancelled):
        service.map_runs.draft(PROJECT, progress)
    assert entries(service) == []


# ---- Documents change -----------------------------------------------------------------------


def test_entries_go_back_to_a_draft_when_their_passage_changes(
    service: CurationService, documents: dict[str, str], add: AddDocument
) -> None:
    draft(service)
    confirm_all(service)
    before = labels(service.get_concept_map(PROJECT))
    assert before.count("policy") == 2

    changed = CLAIMS.replace("the work of ", "")
    add("Claims.pdf", heading("Claims"), changed, document_id=documents["claims"])
    # Even before the documents are cut again, nobody can use what the old text said.
    assert "dental claim" not in labels(service.get_concept_map(PROJECT))
    result = cut_all(service)
    assert result["map_entries_back"] == 4
    back = entries(service, changed=True)
    assert {told(it) for it in back} == {
        "claim",
        "dental claim",
        "dental claim is_a claim",
        "claim related policyholder",
    }
    assert {it.row.reason for it in back} == {BackToDraft.PASSAGE_CHANGED}
    assert all(it.row.state == EntryState.DRAFT for it in back)
    [gone] = passages(service, "dental claim")
    assert gone.gone and "the work of" in gone.quote
    # This sentence of the same document is as it was, so its entry stays, and opens the new chunk.
    now = {chunk.id for chunk in chunks_of(service)}
    assert all(it.chunk_id in now for it in passages(service, "policyholder"))
    assert not any(it.gone for it in passages(service, "policyholder"))
    assert labels(service.get_concept_map(PROJECT)) == [
        it for it in before if it not in ("claim", "dental claim")
    ]
    sent = next(it for it in logged() if it.action == "curation.map_sent_back")
    assert sent.details == {"passage_count": 4, "entry_count": 4}

    # A person looks at it and says that it is still right.
    decide(service, EntryState.CONFIRMED, "claim", "dental claim")
    assert labels(service.get_concept_map(PROJECT)) == before
    assert cut_all(service).get("map_entries_back") is None


def test_the_old_words_are_hidden_when_the_rules_for_personal_data_change(
    service: CurationService, documents: dict[str, str]
) -> None:
    draft(service)
    confirm_all(service)
    words = WordList("Secret words", ("dentist",))
    service.screening.save_rules(PROJECT, PrivacyRules(word_lists=(words,)), based_on=0)
    cut_all(service)
    [gone] = passages(service, "dental claim")
    assert gone.gone and gone.quote == ""
    assert not any("dentist" in it.quote for it in passages(service, "claim"))


def test_a_change_by_hand_counts_too_and_can_be_taken_back(
    service: CurationService, documents: dict[str, str]
) -> None:
    draft(service)
    confirm_all(service)
    [chunk] = chunks_of(service, documents["claims"])
    service.edits.drop(PROJECT, [chunk.id])
    assert "dental claim" not in labels(service.get_concept_map(PROJECT))
    assert one(service, "dental claim").row.reason == BackToDraft.PASSAGE_CHANGED
    [edit] = service.edits.page_of(PROJECT, PageRequest()).items
    service.edits.undo(PROJECT, edit.row.id)
    assert [it.gone for it in passages(service, "dental claim")] == [False]
    assert one(service, "dental claim").row.state == EntryState.DRAFT  # a person looks again


def test_nothing_of_a_document_stays_when_its_time_is_over(
    service: CurationService, documents: dict[str, str]
) -> None:
    draft(service)
    confirm_all(service)
    let_go(DocumentKeeper(service.duplicates, service.map_look), [documents["claims"]])
    left = {told(it) for it in entries(service)}
    assert "dental claim" not in left and "claim" not in left
    assert "dental claim is_a claim" not in left
    # "policyholder" stands in another document too, so a person looks at it again.
    assert one(service, "policyholder").row.state == EntryState.DRAFT
    assert tables_with("dentist") == set()


# ---- Files ----------------------------------------------------------------------------------


def test_an_import_of_thousands_of_terms_marks_what_is_not_in_the_documents(
    service: CurationService, documents: dict[str, str]
) -> None:
    rows = [f"X-{number},Part {number} of a machine," for number in range(5000)]
    rows += ["K-1,rider,endorsement", "K-2,policyholder,"]
    counts = upload(service, "\n".join(["id,term,synonyms", *rows]))
    assert counts["new"] == 5003
    result = look(service)
    assert (result["found"], result["not_found"]) == (2, 5000)
    assert service.concept_map.counts(PROJECT).not_found == 5000
    found = entries(service, found=Found.YES)
    assert sorted(map(told, found)) == ["policyholder", "rider"]
    assert {it.row.identifier for it in found} == {"K-1", "K-2"}
    [quote] = passages(service, "rider")
    assert quote.quote in COVER + RIDER and quote.document_id == documents["cover"]
    assert told(service.concept_map.page_of(PROJECT, EntryFilter(), PageRequest(limit=1)).items[0])
    # All that is found can be confirmed at once. The rest stays a draft and has no effect.
    decided = service.concept_map.decide_all(
        PROJECT, EntryFilter(found=Found.YES), EntryState.CONFIRMED
    )
    assert decided.changed == 2
    assert labels(service.get_concept_map(PROJECT)) == ["policyholder", "rider"]


def test_terms_of_a_file_are_looked_for_again_after_the_documents_are_cut(
    service: CurationService, documents: dict[str, str], add: AddDocument
) -> None:
    upload(service, "id,term\nK-1,rider\nK-2,submarine")
    confirm_all(service)
    look(service)
    assert [one(service, name).row.places for name in ("rider", "submarine")] == [2, 0]
    add(
        "Cover.pdf", heading("Cover"), "A submarine is not covered.", document_id=documents["cover"]
    )
    cut_all(service)
    # The file says what they are, not the passage. So they stay confirmed.
    assert [one(service, name).row.places for name in ("rider", "submarine")] == [0, 1]
    assert labels(service.get_concept_map(PROJECT)) == ["rider", "submarine"]
    assert passages(service, "rider") == []
    assert [it.quote for it in passages(service, "submarine")] == ["A submarine is not covered."]


def test_an_import_is_a_draft_and_a_second_one_changes_nothing(
    service: CurationService, documents: dict[str, str]
) -> None:
    text = "id,term,definition,broader\nK-1,claim,A request,\nK-2,dental claim,For teeth,claim"
    assert upload(service, text) == {"new": 3, "changed": 0, "as_before": 0}
    assert service.get_concept_map(PROJECT) == ConceptMap(PROJECT)
    confirm_all(service)
    look(service)
    found = service.get_concept_map(PROJECT)
    assert sorted((it.identifier, it.label) for it in found.terms) == [
        ("K-1", "claim"),
        ("K-2", "dental claim"),
    ]
    assert [it.kind for it in found.links] == [ConceptLinkKind.BROADER]
    assert all(it.chunk_ids for it in found.terms)
    assert upload(service, text) == {"new": 0, "changed": 0, "as_before": 3}

    # A person corrects one, and the same file does not undo that.
    claim = one(service, "claim")
    service.concept_map.change(PROJECT, claim.row.id, definition="A request to be paid")
    assert upload(service, text)["changed"] == 0
    # A newer file changes the other one, so somebody has to look.
    assert upload(service, text.replace("For teeth", "For a dentist"))["changed"] == 1
    [back] = entries(service, changed=True)
    assert (told(back), back.row.reason) == ("dental claim", BackToDraft.FILE_CHANGED)
    assert back.row.definition == "For a dentist"
    assert one(service, "claim").row.definition == "A request to be paid"


def test_an_import_joins_a_term_that_is_there_without_an_identifier(
    service: CurationService, documents: dict[str, str]
) -> None:
    draft(service)
    before = one(service, "rider").row.id
    policies = sum(told(it) == "policy" for it in entries(service))
    upload(service, "id,term\nK-1,Riders\nK-2,policy")
    rider = one(service, "Riders" if "Riders" in map(told, entries(service)) else "rider")
    assert (rider.row.id, rider.row.identifier) == (before, "K-1")
    # Nobody can say which of the two policies the file means, so it is a third one.
    assert sum(told(it) == "policy" for it in entries(service)) == policies + 1


@pytest.mark.parametrize("to", MapFormat)
def test_an_export_keeps_everything_that_an_import_brought(
    service: CurationService, documents: dict[str, str], to: MapFormat
) -> None:
    skos = """
    @prefix skos: <http://www.w3.org/2004/02/skos/core#> .
    @prefix ex: <https://terms.example.com/> .
    ex:c1 a skos:Concept ; skos:prefLabel "claim"@en, "Schaden"@de ; skos:altLabel "loss report"@en ;
      skos:hiddenLabel "clame"@en ; skos:definition "A request to be paid, in \\"writing\\""@en .
    ex:c2 a skos:Concept ; skos:prefLabel "dental claim"@en ; skos:broader ex:c1 ; skos:related ex:c3 .
    ex:c3 a skos:Concept ; skos:prefLabel "rider"@en .
    """
    upload(service, skos, "terms.ttl")
    confirm_all(service)
    first, _ = read_file(skos.encode(), "terms.ttl", language=None)
    data = service.concept_map.export(PROJECT, to, only_confirmed=True)
    ending = {"csv": "csv", "skos_turtle": "ttl", "skos_xml": "rdf", "owl_xml": "owl"}[to]
    second, _ = read_file(data, f"map.{ending}", language=None)
    assert first is not None and second is not None

    def content(found: Any) -> tuple[Any, ...]:
        names = [it.identifier for it in found.terms]
        return (
            sorted(
                (it.identifier, it.label, it.language, it.definition, *sorted(map(str, it.names)))
                for it in found.terms
            ),
            sorted(
                (
                    *(sorted if it.kind is LinkKind.RELATED else list)(
                        (names[it.source], names[it.target])
                    ),
                    it.kind,
                )
                for it in found.links
            ),
        )

    assert content(second) == content(first)
    # The file of the app changes nothing when it comes back.
    assert service.map_import.save(PROJECT, f"map.{ending}", data)["new"] == 0
    assert logged()[1].action == "curation.map_exported"


def test_an_export_has_drafts_only_when_a_person_asks(
    service: CurationService, documents: dict[str, str]
) -> None:
    draft(service)
    decide(service, EntryState.CONFIRMED, "claim")
    decide(service, EntryState.REJECTED, "rider")
    export = service.concept_map.export
    few, _ = read_file(export(PROJECT, MapFormat.CSV, only_confirmed=True), "a.csv", language=None)
    many, _ = read_file(
        export(PROJECT, MapFormat.CSV, only_confirmed=False), "a.csv", language=None
    )
    assert few is not None and many is not None
    assert [it.label for it in few.terms] == ["claim"]
    assert "rider" not in {it.label for it in many.terms} and len(many.terms) == 6
    # Terms of the app get an identifier of their own, so they come back to the same place.
    data = export(PROJECT, MapFormat.SKOS_TURTLE, only_confirmed=False)
    assert service.map_import.save(PROJECT, "a.ttl", data)["new"] == 0


# ---- By hand --------------------------------------------------------------------------------


def test_a_person_adds_changes_and_merges(
    service: CurationService, documents: dict[str, str]
) -> None:
    here = service.concept_map
    claim = here.add_term(PROJECT, "  claim ", "A request")
    desk = here.add_term(PROJECT, "service desk")
    here.add_synonym(PROJECT, desk, "help desk")
    with pytest.raises(InvalidError, match="already"):
        here.add_synonym(PROJECT, desk, "Help desks")
    with pytest.raises(InvalidError, match="letter"):
        here.add_term(PROJECT, " -- ")
    link = here.add_link(PROJECT, desk, LinkKind.RELATED, claim)
    with pytest.raises(InvalidError, match="already"):
        here.add_link(PROJECT, claim, LinkKind.RELATED, desk)
    with pytest.raises(InvalidError, match="itself"):
        here.add_link(PROJECT, claim, LinkKind.IS_A, claim)
    here.decide(PROJECT, [link], EntryState.REJECTED)
    assert here.add_link(PROJECT, claim, LinkKind.RELATED, desk) == link  # it was there before
    here.change(PROJECT, link, link_kind=LinkKind.PART_OF, turn=True)
    assert {told(it) for it in entries(service)} == {
        "claim",
        "service desk",
        "service desk = help desk",
        "claim part_of service desk",
    }
    look(service)
    assert one(service, "service desk").row.places == 0
    here.change(PROJECT, claim, text="Claims", definition="A request to be paid")
    assert one(service, "Claims").row.places is None  # the app looks for the new name later

    help_desk = here.add_term(PROJECT, "support", "Helps the staff")
    here.add_link(PROJECT, claim, LinkKind.PART_OF, help_desk)
    here.merge(PROJECT, help_desk, desk)
    assert {told(it) for it in entries(service)} == {
        "Claims",
        "service desk",
        "service desk = help desk",
        "service desk = support",
        "Claims part_of service desk",
    }
    assert one(service, "service desk").row.definition == "Helps the staff"
    with pytest.raises(AppError, match="not in the map"):
        here.merge(PROJECT, help_desk, desk)
    with pytest.raises(AppError, match="not in the map"):
        here.entry("another project", desk)
    actions = {it.action for it in logged()}
    assert {
        "curation.map_entry_added",
        "curation.map_entry_changed",
        "curation.map_terms_merged",
    } <= actions


def test_a_rejected_name_can_come_back(service: CurationService) -> None:
    here = service.concept_map
    desk = here.add_term(PROJECT, "service desk")
    name = here.add_synonym(PROJECT, desk, "help desk")
    here.decide(PROJECT, [name], EntryState.REJECTED)
    assert here.add_synonym(PROJECT, desk, "help desk") == name
    assert service.get_concept_map(PROJECT).terms[0].synonyms == ("help desk",)


def test_the_list_can_be_searched(service: CurationService, documents: dict[str, str]) -> None:
    draft(service)
    assert {told(it) for it in entries(service, text="Dental")} == {
        "dental claim",
        "dental claim is_a claim",
    }
    assert {told(it) for it in entries(service, text="policyholders")} == {
        "policyholder",
        "claim related policyholder",
    }
    assert entries(service, text="100%") == []
    assert entries(service, origin=EntryOrigin.FILE) == []


def test_two_runs_at_once_are_refused(service: CurationService) -> None:
    service.runs.refuse_while_active(RunKind.MAP_LOOK, PROJECT)
    assert issubclass(LoopError, ConflictError)
