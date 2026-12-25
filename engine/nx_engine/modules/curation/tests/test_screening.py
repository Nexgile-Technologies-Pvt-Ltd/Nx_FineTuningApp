"""Checking documents, holding them back, and the one way to their text."""

from __future__ import annotations

import re
import threading
from pathlib import Path

import pytest

from nx_engine.contracts.security import Security
from nx_engine.contracts.sources import DocumentState
from nx_engine.core import registry
from nx_engine.core.errors import ConflictError, NotFoundError
from nx_engine.core.types import PageRequest
from nx_engine.fakes.security import FakeSecurity
from nx_engine.fakes.sources import FakeSources
from nx_engine.modules.curation import screening as screening_module
from nx_engine.modules.curation.privacy.rules import (
    ExceptionWord,
    PrivacyAction,
    PrivacyRules,
    UnsupportedLanguage,
    WordList,
)
from nx_engine.modules.curation.runs import Progress, RunKind, RunState
from nx_engine.modules.curation.screening import (
    DocumentHeldError,
    PrivacyStatus,
    RulesChangedError,
)
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT, AddDocument

LETTER = "Dear Ms Mara Beispiel, please write to mara.beispiel@example.com about the claim."


def set_rules(service: CurationService, rules: PrivacyRules) -> None:
    number = service.screening.rules(PROJECT).number
    service.screening.save_rules(PROJECT, rules, number)


def check_all(service: CurationService) -> dict[str, int]:
    run = service.runs.wait(service.start_privacy_check(PROJECT).id)
    assert run.state == RunState.SUCCEEDED, run.error
    return dict(run.result)


def statuses(service: CurationService) -> dict[str, str]:
    page = service.screening.list(PROJECT, PageRequest(), status=None, type=None)
    return {row.document_id: row.status for row in page.items}


# ---- Redaction before every other step ------------------------------------------------


def test_clean_text_holds_no_value(service: CurationService, add: AddDocument) -> None:
    document = add("Letter to Mara_Beispiel.pdf", LETTER)
    clean = service.screening.clean(document.id)
    assert "Beispiel" not in clean.text
    assert "example.com" not in clean.text
    assert "[EMAIL]" in clean.text
    assert clean.name == "Letter to [PERSON].pdf"
    assert clean.redaction_version == service.screening.redaction_version(PROJECT)


def test_the_text_of_a_document_has_one_door() -> None:
    """Only two files may ask `sources` for text. The rest gets it redacted."""
    folder = Path(screening_module.__file__).parent
    allowed = {"screening.py", "samples.py", "api_privacy.py"}
    for file in folder.rglob("*.py"):
        if "tests" in file.parts or file.name in allowed:
            continue
        text = file.read_text(encoding="utf-8")
        assert not re.search(r"\.get_text\(|\.get_page\(", text), (
            f"{file.name} reads original text. Use Screening.clean instead."
        )


def test_a_find_is_stored_as_a_place_and_never_as_a_value(
    service: CurationService, add: AddDocument, workspace: object
) -> None:
    add("Letter.pdf", LETTER)
    check_all(service)
    row = service.screening.list(PROJECT, PageRequest(), status=None, type=None).items[0]
    stored = repr([row.findings, row.counts, row.hold_reasons])
    assert "Beispiel" not in stored
    assert "example.com" not in stored


# ---- Checks of a project --------------------------------------------------------------


def test_checks_every_document_once(
    service: CurationService, add: AddDocument, sources: FakeSources
) -> None:
    letter = add("Letter.pdf", LETTER)
    plain = add("Rules.pdf", "The deadline is thirty days after the damage was reported.")
    faded = add("Faded.pdf", "The")
    sources.set_state(faded.id, DocumentState.NEEDS_REVIEW, "The scan is faded.")
    assert check_all(service) == {"redacted": 1, "nothing_found": 1}
    assert statuses(service) == {letter.id: "redacted", plain.id: "nothing_found"}

    before = service.screening.current(letter.id).id
    assert check_all(service) == {"redacted": 1, "nothing_found": 1}
    assert service.screening.current(letter.id).id == before


def test_totals_count_values_and_documents(service: CurationService, add: AddDocument) -> None:
    add("A.pdf", LETTER)
    add("B.pdf", "Write to a.sample@example.com or b.sample@example.com about the claim.")
    check_all(service)
    totals = service.screening.totals(PROJECT)
    assert totals.by_type["email"] == (3, 2)
    assert totals.by_status == {"redacted": 2}
    assert totals.outdated == 0


def test_new_rules_make_old_results_out_of_date(service: CurationService, add: AddDocument) -> None:
    document = add("A.pdf", "Project Nordwind starts in May and ends in the autumn.")
    check_all(service)
    set_rules(service, PrivacyRules(word_lists=(WordList("project", ("Nordwind",)),)))
    assert service.screening.totals(PROJECT).outdated == 1
    assert service.screening.totals(PROJECT).by_status == {}
    # Nobody has to start the check again: the text is redacted with the new rules anyway.
    assert "[PROJECT]" in service.screening.clean(document.id).text
    assert service.screening.totals(PROJECT).outdated == 0


def test_a_document_that_is_gone_leaves_the_list(
    service: CurationService, add: AddDocument, sources: FakeSources
) -> None:
    gone, stays = add("A.pdf", LETTER), add("B.pdf", LETTER)
    check_all(service)
    sources.set_state(gone.id, DocumentState.DELETED, "Gone at the source.")
    check_all(service)
    assert list(statuses(service)) == [stays.id]


def test_reading_an_old_version_does_not_bring_it_back(
    service: CurationService, add: AddDocument
) -> None:
    document = add("A.pdf", LETTER)
    check_all(service)
    add("A.pdf", "Nothing personal stands in the second version.", document_id=document.id)
    check_all(service)
    assert "[EMAIL]" in service.screening.clean(document.id, version=1).text
    row = service.screening.current(document.id)
    assert (row.document_version, row.status) == (2, "nothing_found")


# ---- Holding documents back -----------------------------------------------------------

HOLD_EMAIL = PrivacyRules(actions={"email": PrivacyAction.HOLD})


def test_a_held_document_gives_no_text_until_it_is_released(
    service: CurationService, add: AddDocument
) -> None:
    document = add("A.pdf", LETTER)
    set_rules(service, HOLD_EMAIL)
    with pytest.raises(DocumentHeldError) as error:
        service.screening.clean(document.id)
    assert error.value.reasons == ("email",)

    row = service.screening.decide(document.id, release=True, seen=["email"])
    assert row.status == PrivacyStatus.RELEASED
    clean = service.screening.clean(document.id)
    assert "[EMAIL]" in clean.text
    assert "example.com" not in clean.text


def test_a_release_holds_only_for_what_the_person_saw(
    service: CurationService, add: AddDocument
) -> None:
    document = add("A.pdf", LETTER)
    set_rules(service, HOLD_EMAIL)
    service.screening.screen(document)
    service.screening.decide(document.id, release=True, seen=["email"])

    # A change that brings no new reason keeps the release.
    set_rules(
        service, PrivacyRules({"email": PrivacyAction.HOLD}, exceptions=(ExceptionWord("Kiel"),))
    )
    assert service.screening.screen(document).status == PrivacyStatus.RELEASED
    # A new reason needs a new look.
    set_rules(service, PrivacyRules({"email": PrivacyAction.HOLD, "person": PrivacyAction.HOLD}))
    assert service.screening.screen(document).status == PrivacyStatus.HELD
    with pytest.raises(ConflictError, match="something new"):
        service.screening.decide(document.id, release=True, seen=["email"])
    # So does a new version of the document.
    set_rules(service, HOLD_EMAIL)
    assert service.screening.screen(document).status == PrivacyStatus.RELEASED
    newer = add("A.pdf", LETTER, "One more line.", document_id=document.id)
    assert service.screening.screen(newer).status == PrivacyStatus.HELD


def test_a_person_can_keep_a_document_out_for_good(
    service: CurationService, add: AddDocument
) -> None:
    document = add("A.pdf", "Nothing personal stands in this text about deadlines.")
    service.screening.screen(document)
    service.screening.decide(document.id, release=False, seen=())
    newer = add("A.pdf", "Nothing personal here either.", document_id=document.id)
    assert service.screening.screen(newer).status == PrivacyStatus.HELD
    with pytest.raises(DocumentHeldError):
        service.screening.clean(document.id)
    service.screening.decide(document.id, release=True, seen=())
    assert service.screening.clean(document.id).text.startswith("Nothing personal")


def test_only_a_held_document_can_be_released(service: CurationService, add: AddDocument) -> None:
    document = add("A.pdf", LETTER)
    with pytest.raises(NotFoundError):
        service.screening.decide(document.id, release=True, seen=())
    service.screening.screen(document)
    with pytest.raises(ConflictError):
        service.screening.decide(document.id, release=True, seen=())


def test_a_language_without_support_is_held_and_named(
    service: CurationService, add: AddDocument
) -> None:
    document = add("A.pdf", "出張は事前に承認を受けてください。領収書は提出します。", language="ja")
    row = service.screening.screen(document)
    assert (row.status, row.hold_reasons) == ("held", ["unsupported_language"])
    assert row.unchecked_languages == ["ja"]
    assert service.screening.totals(PROJECT).unchecked_languages == {"ja": 1}

    set_rules(service, PrivacyRules(unsupported_language=UnsupportedLanguage.ALLOW))
    clean = service.screening.clean(document.id)
    assert clean.unchecked_languages == ("ja",)


# ---- Stand-ins ------------------------------------------------------------------------


def test_the_same_person_has_the_same_stand_in_in_every_document(
    service: CurationService, add: AddDocument
) -> None:
    set_rules(service, PrivacyRules(actions={"person": PrivacyAction.STAND_IN}))
    first = add("A.pdf", "Ms Mara Beispiel reported the damage on Monday.")
    second = add("B.pdf", "The surveyor met Mara Beispiel and Mr Jonas Muster there.")
    one = re.findall(r"\[PERSON (\w{8})\]", service.screening.clean(first.id).text)
    two = re.findall(r"\[PERSON (\w{8})\]", service.screening.clean(second.id).text)
    assert len(one) == 1
    assert len(two) == 2
    assert one[0] == two[0] != two[1]


def test_a_lost_key_gives_a_new_redaction_version(
    service: CurationService, add: AddDocument
) -> None:
    set_rules(service, PrivacyRules(actions={"person": PrivacyAction.STAND_IN}))
    document = add("A.pdf", "Ms Mara Beispiel reported the damage on Monday.")
    before = service.screening.clean(document.id)
    store = registry.get(Security).secrets
    store.delete(f"curation/{PROJECT}/stand_in_key")
    after = service.screening.clean(document.id)
    assert before.text != after.text
    assert before.redaction_version != after.redaction_version


def test_no_key_is_made_when_no_rule_needs_one(service: CurationService, add: AddDocument) -> None:
    service.screening.clean(add("A.pdf", LETTER).id)
    assert list(registry.get(Security).secrets.list()) == []


# ---- Rules ----------------------------------------------------------------------------


def test_two_people_cannot_overwrite_each_other(service: CurationService) -> None:
    service.screening.save_rules(PROJECT, HOLD_EMAIL, 0)
    with pytest.raises(RulesChangedError):
        service.screening.save_rules(PROJECT, PrivacyRules(), 0)
    assert service.screening.rules(PROJECT).number == 1
    same = service.screening.save_rules(PROJECT, HOLD_EMAIL, 1)
    assert same.number == 1


def test_changes_are_in_the_activity_log(service: CurationService, add: AddDocument) -> None:
    set_rules(service, HOLD_EMAIL)
    document = add("A.pdf", LETTER)
    check_all(service)
    service.screening.decide(document.id, release=True, seen=["email"])
    security = registry.get(Security)
    assert isinstance(security, FakeSecurity)
    actions = security.audit.actions()
    assert "curation.privacy_rules_changed" in actions
    assert "curation.documents_checked" in actions
    assert "curation.document_released" in actions


# ---- Runs -----------------------------------------------------------------------------


def test_a_run_can_be_stopped_and_only_one_runs_at_a_time(service: CurationService) -> None:
    go_on = threading.Event()

    def work(progress: Progress) -> None:
        progress.total = 3
        progress.step()
        progress.counts["held"] = 1
        go_on.wait(10)
        progress.step()

    run = service.runs.start(RunKind.PRIVACY, PROJECT, work)
    with pytest.raises(ConflictError):
        service.runs.start(RunKind.PRIVACY, PROJECT, work)
    service.runs.cancel(run.id)
    go_on.set()
    ended = service.runs.wait(run.id)
    assert (ended.state, ended.done, ended.total) == ("cancelled", 2, 3)
    assert ended.result == {"held": 1}
    assert ended.finished_at is not None


def test_a_run_that_the_app_did_not_finish_says_so(service: CurationService) -> None:
    release = threading.Event()

    def work(_: Progress) -> None:
        release.wait(10)

    run = service.runs.start(RunKind.PRIVACY, PROJECT, work)
    restarted = CurationService()
    ended = restarted.runs.get(run.id)
    assert ended.state == RunState.FAILED
    assert ended.error_next_step
    release.set()
    service.runs.wait(run.id)


def test_a_failed_run_carries_a_reason(service: CurationService) -> None:
    def fails(_: Progress) -> None:
        raise ConflictError("The disk is full.", next_step="Free some space.")

    ended = service.runs.wait(service.runs.start(RunKind.PRIVACY, PROJECT, fails).id)
    assert (ended.state, ended.error, ended.error_next_step) == (
        "failed",
        "The disk is full.",
        "Free some space.",
    )
