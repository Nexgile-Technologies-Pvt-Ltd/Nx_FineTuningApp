"""Texts go when their document is withdrawn or a person has to be forgotten (MON-9).

Every name and text here is made up."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest

from nx_engine.contracts.distill import DistillError
from nx_engine.contracts.security import AuditFilter, DataKind, Security, StoredItem
from nx_engine.contracts.sources import Sources
from nx_engine.core import registry
from nx_engine.core.types import utc_now
from nx_engine.fakes.projects import CLAIMS_PROJECT_ID
from nx_engine.fakes.sources import FakeSources
from nx_engine.modules.distill.service import service
from nx_engine.modules.distill.withdrawn import TAKEN_OUT, PromptKeeper

from .conftest import Bench, Make, codes
from .test_answers import frozen, planted, prompts_from, question_row


def ended(bench: Bench, choices: Make, prompt_set: str) -> str:
    run = bench.start(choices(prompt_set, answers_per_prompt=2))
    bench.jobs.run_all()
    if not service().get_run(run["id"]).state.is_final:
        bench.post(f"/runs/{run['id']}/cancel")
    return str(run["id"])


def texts(bench: Bench, run_id: str) -> list[tuple[str, str]]:
    page = bench.get(f"/runs/{run_id}/answers/list", limit=100)
    return [(one["prompt"], one["answer"]) for one in page["items"]]


def test_a_withdrawn_document_takes_its_prompts_and_answers_along(
    bench: Bench, choices: Make
) -> None:
    prompt_set = planted(bench)
    run_id = ended(bench, choices, prompt_set)
    document = bench.curation._chunks[0].document_id
    prompts = [one for _, one in service().prompts.page(prompt_set, after=None, limit=100)]
    cite_it = {
        i for i, one in enumerate(prompts) if document in {c.document_id for c in one.citations}
    }
    assert 0 < len(cite_it) < len(prompts)
    before, costs = bench.get(f"/runs/{run_id}/answers"), service().answers.counts(run_id)

    gone = service().forget_texts(CLAIMS_PROJECT_ID, [document], reason="A sample removal")
    assert gone.prompts == len(cite_it)
    assert gone.answers > 0
    after = [one for _, one in service().prompts.page(prompt_set, after=None, limit=100)]
    for place, prompt in enumerate(after):
        if place in cite_it:
            assert (prompt.messages[-1].content, prompt.citations) == (TAKEN_OUT, ())
        else:
            assert prompt == prompts[place]
    for one in bench.get(f"/runs/{run_id}/answers/list", limit=100)["items"]:
        is_gone = one["number"] - 1 in cite_it
        assert (one["prompt"] == TAKEN_OUT) == is_gone
        assert not one["answer"] or (one["answer"] == TAKEN_OUT) == is_gone
    # What was counted and paid stays as it was.
    assert bench.get(f"/runs/{run_id}/answers") == before
    assert service().answers.counts(run_id).cost_micros == costs.cost_micros

    again = service().forget_texts(CLAIMS_PROJECT_ID, [document], reason="A sample removal")
    assert (again.prompts, again.answers) == (0, 0)
    (entry,) = (
        registry.get(Security).audit.search(AuditFilter(action="distill.texts_deleted")).entries
    )
    assert entry.details["prompts"] == gone.prompts


def test_a_name_goes_from_questions_and_from_answers(bench: Bench, choices: Make) -> None:
    rows = [
        question_row("Who handles claim 11?", "An older answer."),
        question_row("What does Quirina Sample decide?", "An older answer."),
        question_row("How long does a claim take?", "An older answer."),
    ]
    bench.llm.answer = lambda request: (
        "Quirina Sample handles it." if "11" in request.messages[-1].content else "Two weeks."
    )
    prompt_set = prompts_from(bench, frozen(bench, rows))
    run_id = ended(bench, choices, prompt_set)
    assert len(texts(bench, run_id)) == 6

    name = re.compile(r"Quirina\s+Sample", re.IGNORECASE)
    gone = service().forget_texts(CLAIMS_PROJECT_ID, [], name, reason="A sample removal")
    assert (gone.prompts, gone.answers) == (1, 4)
    left = texts(bench, run_id)
    assert not any(name.search(text) for pair in left for text in pair)
    assert ("Who handles claim 11?", TAKEN_OUT) in left
    assert ("How long does a claim take?", "Two weeks.") in left


def test_a_run_that_still_works_is_not_disturbed(bench: Bench, choices: Make) -> None:
    prompt_set = planted(bench)
    run = bench.start(choices(prompt_set, answers_per_prompt=2))
    document = bench.curation._chunks[0].document_id
    with pytest.raises(DistillError) as error:
        service().forget_texts(CLAIMS_PROJECT_ID, [document], reason="A sample removal")
    assert error.value.code == "distill.run_needs_texts"
    assert "cancel it" in error.value.next_step
    for _, prompt in service().prompts.page(prompt_set, after=None, limit=100):
        assert prompt.messages[-1].content != TAKEN_OUT
    bench.post(f"/runs/{run['id']}/cancel")
    assert service().forget_texts(CLAIMS_PROJECT_ID, [document], reason="Again").prompts


def test_prompts_without_their_text_start_no_new_run(bench: Bench, choices: Make) -> None:
    prompt_set = planted(bench)
    assert "distill.prompts_taken_out" not in codes(bench.plan(choices(prompt_set)))
    document = bench.curation._chunks[0].document_id
    service().forget_texts(CLAIMS_PROJECT_ID, [document], reason="A sample removal")
    assert "distill.prompts_taken_out" in codes(bench.plan(choices(prompt_set)))


def with_documents(bench: Bench) -> str:
    """The passages come from documents that `sources` knows."""
    sources = registry.get(Sources)
    assert isinstance(sources, FakeSources)
    for document_id in {chunk.document_id for chunk in bench.curation._chunks}:
        sources.add(
            f"SAMPLE {document_id}.pdf", [], document_id=document_id, project_id=CLAIMS_PROJECT_ID
        )
    return planted(bench)


def due(project_id: str | None = CLAIMS_PROJECT_ID) -> list[StoredItem]:
    tomorrow = utc_now() + timedelta(days=1)
    return list(PromptKeeper().older_than(DataKind.DOCUMENT, tomorrow, project_id=project_id))


def test_a_time_limit_for_documents_takes_the_texts_along(bench: Bench, choices: Make) -> None:
    prompt_set = with_documents(bench)
    run = bench.start(choices(prompt_set, answers_per_prompt=2))
    assert due() == [], "a run that still works needs its prompts"
    bench.post(f"/runs/{run['id']}/cancel")
    items = due()
    assert items
    assert all(item.kind is DataKind.DOCUMENT for item in items)
    keeper = PromptKeeper()
    for item in items:
        assert "of a distillation" in keeper.left_of(item)[0]
        keeper.delete(item)
        assert not keeper.left_of(item)
        keeper.delete(item)  # A second time is no error.
    assert due() == []
    assert due(None) == []


def test_what_nobody_can_delete_yet_says_why(bench: Bench, choices: Make) -> None:
    prompt_set = with_documents(bench)
    run = bench.start(choices(prompt_set, answers_per_prompt=2))
    bench.post(f"/runs/{run['id']}/cancel")
    (item, *_) = due()
    bench.start(choices(prompt_set, answers_per_prompt=2))
    with pytest.raises(DistillError) as error:
        PromptKeeper().delete(item, although_in_use=True)
    assert error.value.code == "distill.run_needs_texts"


def test_other_projects_keep_theirs(bench: Bench) -> None:
    planted(bench)
    document = bench.curation._chunks[0].document_id
    gone = service().forget_texts("another-project", [document], reason="A sample removal")
    assert (gone.prompts, gone.answers) == (0, 0)
