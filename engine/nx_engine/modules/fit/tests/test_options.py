"""Prompts, the search for passages and the test of the cheaper options (#62).

The results of the stand-in for `evaluation` are made up.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Catalogue, LocalModel, ModelKind
from nx_engine.contracts.curation import Chunk, Curation
from nx_engine.contracts.datasets import Datasets, Message, NewRow, RowKind, RowOrigin, Split
from nx_engine.contracts.evaluation import (
    Evaluation,
    EvaluationRun,
    Subject,
    SubjectKind,
    SubjectNotUsableError,
)
from nx_engine.contracts.fit import Fit
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.pricing import Pricing
from nx_engine.contracts.security import AuditFilter, Security
from nx_engine.core import db, registry
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.curation import FakeCuration, make_chunk
from nx_engine.fakes.datasets import CHAT_VERSION_ID, DRAFT_VERSION_ID, FakeDatasets
from nx_engine.fakes.evaluation import (
    CLAIMS_TEST_SET_ID,
    SMALL_TEST_SET_ID,
    FakeEvaluation,
    make_score,
)
from nx_engine.fakes.llm import FakeCall, FakeLlm
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.fit.models import ComparisonRow
from nx_engine.modules.fit.options.passages import PassageSearch, words_of
from nx_engine.modules.fit.service import FitService

URL = "/api/v1/fit"


class ScriptedEvaluation(FakeEvaluation):
    """Gives each kind of subject its own result, not only each model."""

    def __init__(self) -> None:
        super().__init__()
        self.by_kind: dict[SubjectKind, tuple[int, int, int | None]] = {}
        """Cases that passed, cases without an answer, and the cost of 200 cases."""

    def _finished(self, run: EvaluationRun) -> EvaluationRun:
        done = super()._finished(run)
        passed, errors, cost = self.by_kind.get(run.subject.kind, (176, 0, 40_000))
        performance = replace(
            done.performance,
            cost_micros=cost,
            cost_per_1000_cases_micros=None if cost is None else cost * 5,
            currency=None if cost is None else "USD",
        )
        return replace(done, score=make_score(passed, 200, errors=errors), performance=performance)


class Options:
    """Does what the screen does."""

    def __init__(self, client: TestClient, evaluation: ScriptedEvaluation) -> None:
        self.client = client
        self.evaluation = evaluation

    def body(self, **changes: Any) -> dict[str, Any]:
        return {
            "line_id": CLAIMS_LINE_ID,
            "test_set_id": CLAIMS_TEST_SET_ID,
            "model_id": LOCAL,
            "small_models": [SMALL],
            **changes,
        }

    def prompt(self, text: str) -> str:
        answer = self.client.post(f"{URL}/prompts", json={"line_id": CLAIMS_LINE_ID, "text": text})
        assert answer.status_code == 201, answer.text
        return str(answer.json()["id"])

    def plan(self, **changes: Any) -> dict[str, Any]:
        answer = self.client.post(f"{URL}/options/plan", json=self.body(**changes))
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    def post(self, **changes: Any) -> Any:
        return self.client.post(f"{URL}/options", json=self.body(**{"seen_cost": None, **changes}))

    def start(self, **changes: Any) -> dict[str, Any]:
        answer = self.post(**changes)
        assert answer.status_code == 202, answer.text
        return dict(answer.json())

    def subjects(self) -> list[Subject]:
        return [run.subject for run in self.evaluation.runs.values()]


LOCAL, SMALL, HOSTED = "sample-local", "sample-small", "claude-opus-5-6"


class Here(FakeCatalogue):
    """The two open models are on this computer, unless a test takes their files away."""

    files = True

    def local_files(self, model_id: str, *, to_train: bool = False) -> LocalModel:
        if self.files and model_id in (LOCAL, SMALL):
            return cast(LocalModel, object())
        return super().local_files(model_id, to_train=to_train)


WATER = "A branch may approve water damage up to 5,000 euros."


def chunks(*texts: str, **changes: Any) -> list[Chunk]:
    return [
        make_chunk(text, project_id=CLAIMS_PROJECT_ID, document_id=f"document-{number}", **changes)
        for number, text in enumerate(texts)
    ]


@pytest.fixture
def options(client: TestClient) -> Options:
    """The module with made-up models on this computer, results by option, and four passages."""
    services = registry.current()
    evaluation = ScriptedEvaluation()
    models = (
        make_model(LOCAL, name="Sample Local 30B", parameters=30_000_000_000),
        make_model(SMALL, name="Sample Small 3B", parameters=3_000_000_000),
        make_model(HOSTED, name="Sample Hosted", kind=ModelKind.HOSTED, parameters=None),
        make_model("sample-unpriced", kind=ModelKind.HOSTED, parameters=None),
    )
    catalogue = Here(models)
    services.provide(Evaluation, evaluation)
    services.provide(Catalogue, catalogue)
    services.provide(
        Curation,
        FakeCuration(
            chunks(WATER, WATER, "Book trains in second class.", "領収書は三十日以内に提出します。")
        ),
    )
    services.provide(Llm, FakeLlm(catalogue, answer=lambda _: "Decide the claim in one word."))
    services.provide(Datasets, FakeDatasets())
    forget()
    return Options(client, evaluation)


def forget() -> FitService:
    """The service takes its neighbours once. Let it take the ones of the test."""
    service = cast(FitService, registry.get(Fit))
    for name in ("comparisons", "prompts"):
        vars(service).pop(name, None)
    return service


# --- the acceptance criteria


def test_every_option_uses_the_same_version_of_the_test_set(options: Options) -> None:
    current, better = options.prompt("Decide the claim."), options.prompt("Decide it in one word.")
    found = options.start(prompt_id=current, improved_prompt_id=better)
    assert (found["test_set_name"], found["test_set_version"]) == (
        "Sample: Claims triage cases",
        2,
    )
    runs = list(options.evaluation.runs.values())
    assert [run.subject.kind for run in runs] == [
        SubjectKind.PROMPT,
        SubjectKind.PROMPT,
        SubjectKind.STOCK_MODEL,
        SubjectKind.RETRIEVAL,
    ]
    assert {(run.test_set_id, run.test_set_version) for run in runs} == {(CLAIMS_TEST_SET_ID, 2)}
    assert not any(run.included_blind for run in runs)
    assert [run.subject.prompt for run in runs] == [
        "Decide the claim.",
        "Decide it in one word.",
        "Decide it in one word.",
        "Decide the claim.",
    ]
    assert found["newer_test_set"] is None

    test_set = options.evaluation.test_sets[CLAIMS_TEST_SET_ID]
    options.evaluation.test_sets[CLAIMS_TEST_SET_ID] = replace(test_set, version=3)
    again = options.client.get(f"{URL}/options/{found['id']}").json()
    assert (again["test_set_version"], again["newer_test_set"]) == (2, 3)


def test_the_result_can_be_read_without_a_manual_step(options: Options) -> None:
    options.evaluation.by_kind = {
        SubjectKind.PROMPT: (190, 0, 90_000),
        SubjectKind.STOCK_MODEL: (186, 0, 4_000),
        SubjectKind.RETRIEVAL: (100, 0, 90_000),
    }
    options.start(improved_prompt_id=options.prompt("Decide it in one word."))
    found = cast(FitService, registry.get(Fit)).comparisons.latest(CLAIMS_LINE_ID)
    assert found is not None
    assert not found.is_running
    assert found.finding.suggested == f"small_model:{SMALL}"
    assert found.finding.headline == "Sample Small 3B is good enough, with 186 of 200 cases."
    passed = {one.option.kind: one.assessment.passed for one in found.results if one.assessment}
    assert passed == {
        "current_prompt": True,
        "improved_prompt": True,
        "small_model": True,
        "retrieval": False,
    }


def test_the_improver_cannot_read_the_test_set(
    options: Options, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test rows and rows that became test cases hold a word that must not get out."""
    datasets = cast(FakeDatasets, registry.get(Datasets))
    draft = datasets.create_draft(
        project_id=CLAIMS_PROJECT_ID, name="Sample: Canary", line_id=CLAIMS_LINE_ID
    )
    sources = {Split.TRAIN: "fine", Split.VALIDATION: "canary-check", Split.TEST: "canary-test"}
    rows = [
        NewRow(
            kind=RowKind.CHAT,
            origin=RowOrigin.PERSON,
            messages=(
                Message(role="user", content=f"Question {number} {word}"),
                Message(role="assistant", content=f"Answer {number} {word}"),
            ),
            split=split,
            category=f"Category {number % 3}",
        )
        for split, word in sources.items()
        for number in range(6)
    ]
    datasets.add_rows(draft.id, rows)
    datasets.freeze(draft.id)
    train = list(datasets.iter_rows(draft.id, split=Split.TRAIN))
    # two training rows are test cases now, so they are hidden as well
    options.evaluation.hidden_rows = {train[0].row_id, train[1].row_id}
    hidden = [str(row.messages[0].content) for row in train[:2]]
    old = options.prompt("Decide the claim.")
    read: list[Split | None] = []
    rows_of = datasets.iter_rows

    def watched(version_id: str, *, split: Split | None = None, **more: Any) -> Any:
        read.append(split)
        return rows_of(version_id, split=split, **more)

    monkeypatch.setattr(datasets, "iter_rows", watched)

    for model_id in (None, LOCAL):
        answer = options.client.post(
            f"{URL}/prompts/{old}/improve",
            json={"dataset_version_id": draft.id, "examples": 20, "model_id": model_id},
        )
        assert answer.status_code == 201, answer.text
        text = answer.json()["text"]
        assert text.count("Question: ") == 4
        sent = "".join(call.request.messages[-1].content or "" for call in llm_calls())
        for secret in ("canary", *hidden):
            assert secret not in text
            assert secret not in sent
    assert len(llm_calls()) == 1
    assert read == [Split.TRAIN, Split.TRAIN]


def llm_calls() -> list[FakeCall]:
    return cast(FakeLlm, registry.get(Llm)).calls


# --- the corner cases


def test_without_a_prompt_it_starts_from_a_plain_one_and_says_so(options: Options) -> None:
    plan = options.plan()
    assert plan["starts_plain"] is True
    assert plan["prompt"].startswith("Your task: ")
    assert options.client.get(f"{URL}/prompts", params={"line_id": CLAIMS_LINE_ID}).json() == []
    options.start()
    [saved] = options.client.get(f"{URL}/prompts", params={"line_id": CLAIMS_LINE_ID}).json()
    assert (saved["source"], saved["number"]) == ("plain", 1)
    assert saved["text"] == plan["prompt"] == options.subjects()[0].prompt
    assert "there was no prompt" in saved["note"]


def test_without_documents_retrieval_is_skipped_with_the_reason(options: Options) -> None:
    registry.current().provide(Curation, FakeCuration([]))
    forget()
    found = options.start()
    skipped = found["results"][-1]
    assert skipped["option"]["kind"] == "retrieval"
    assert skipped["option"]["not_tested"].startswith("There are no documents for retrieval.")
    assert (skipped["state"], skipped["score"]) == (None, None)
    assert not options.client.get(
        f"{URL}/options/setup", params={"line_id": CLAIMS_LINE_ID}
    ).json()["has_passages"]


def test_without_a_small_model_it_lists_what_to_download(options: Options) -> None:
    cast(Here, registry.get(Catalogue)).files = False
    plan = options.plan(small_models=[], model_id=HOSTED, question_tokens=100)
    small = next(one for one in plan["options"] if one["kind"] == "small_model")
    assert "None is on this computer. Download one" in small["not_tested"]
    assert small["downloads"] == [{"id": SMALL, "name": "Sample Small 3B", "bytes": "6000000000"}]


def test_an_option_can_be_switched_off_only_with_a_reason(options: Options) -> None:
    refused = options.post(off={"retrieval": " "})
    assert (refused.status_code, refused.json()["code"]) == (422, "fit.option_reason_needed")
    found = options.start(off={"retrieval": "The documents are out of date."})
    switched = found["results"][-1]["option"]
    assert switched["switched_off"] is True
    assert switched["not_tested"] == "The documents are out of date."
    assert SubjectKind.RETRIEVAL not in {one.kind for one in options.subjects()}
    everything = dict.fromkeys(
        ("current_prompt", "improved_prompt", "small_model", "retrieval"), "Not now."
    )
    assert options.post(off=everything).json()["code"] == "fit.nothing_to_test"


def test_a_provider_that_costs_money_needs_a_look_at_the_cost_first(options: Options) -> None:
    asked = {"model_id": HOSTED, "question_tokens": 1_000}
    plan = options.plan(**asked)
    assert int(plan["most_cost"]["amount_micros"]) > 0
    assert plan["most_cost"]["currency"] == "USD"
    assert "if every answer has the full length" in plan["cost_note"]
    refused = options.post(**asked)
    assert (refused.status_code, refused.json()["code"]) == (409, "fit.cost_not_seen")
    assert options.evaluation.runs == {}
    options.start(**asked, seen_cost=plan["most_cost"])
    assert len(options.evaluation.runs) == 3


def test_the_highest_cost_is_never_too_low(options: Options) -> None:
    """Rebuilt by hand: every character of the prompt counts as a token."""
    price = registry.get(Pricing).paths(HOSTED, datetime.now(UTC))[0]
    prompt = options.prompt("x" * 500)
    off = dict.fromkeys(("improved_prompt", "retrieval", "small_model"), "Not now.")
    plan = options.plan(model_id=HOSTED, prompt_id=prompt, question_tokens=1_000, off=off)
    rate = price.rates[0]
    expected = 200 * (1_500 * rate.input_micros + 5_120 * rate.output_micros) / 1_000_000
    assert int(plan["most_cost"]["amount_micros"]) == round(expected)


def test_models_on_this_computer_cost_nothing_at_a_provider(options: Options) -> None:
    plan = options.plan()
    assert plan["most_cost"] == {"amount_micros": "0", "currency": "USD"}
    assert plan["cost_note"] == "Nothing is sent to a provider."


def test_an_unknown_price_is_not_shown_as_zero(options: Options) -> None:
    plan = options.plan(model_id="sample-unpriced", question_tokens=100)
    assert plan["most_cost"] is None
    assert "has no price for" in plan["cost_note"]
    plan = options.plan(model_id=HOSTED)
    assert plan["most_cost"] is None
    assert "Enter how long a question is" in plan["cost_note"]


def test_the_budget_applies(options: Options) -> None:
    budget = {"name": "Sample", "scope": "project", "scope_id": CLAIMS_PROJECT_ID}
    saved = options.client.post(
        "/api/v1/cost/budgets", json={**budget, "limit": "1", "currency": "USD"}
    )
    assert saved.status_code < 300, saved.text
    asked = {"model_id": HOSTED, "question_tokens": 100_000}
    plan = options.plan(**asked)
    assert plan["allowed"] is False
    assert plan["budget_reason"]
    refused = options.post(**asked, seen_cost=plan["most_cost"])
    assert refused.json()["code"] == "fit.budget"
    assert options.evaluation.runs == {}


def test_cases_without_an_answer_count_as_wrong_and_are_shown(options: Options) -> None:
    options.evaluation.by_kind = {SubjectKind.STOCK_MODEL: (150, 30, 4_000)}
    found = options.start()
    small = next(one for one in found["results"] if one["option"]["kind"] == "small_model")
    assert small["score"] | {"low": 0, "high": 0} == {
        "cases": 200,
        "passed": 150,
        "errors": 30,
        "rate": 0.75,
        "low": 0,
        "high": 0,
    }
    assert small["passes"] is False


def test_an_option_that_cannot_start_says_why_and_the_others_go_on(
    options: Options, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = options.evaluation.run

    def broken(test_set_id: str, subject: Subject, **more: Any) -> EvaluationRun:
        if subject.model_id == SMALL:
            raise SubjectNotUsableError("The server of this model does not start.")
        return run(test_set_id, subject, **more)

    monkeypatch.setattr(options.evaluation, "run", broken)
    found = options.start()
    small = next(one for one in found["results"] if one["option"]["kind"] == "small_model")
    assert "The server of this model does not start." in small["option"]["not_tested"]
    assert found["headline"].startswith("Sample Local 30B")


def test_running_options_can_be_stopped(options: Options) -> None:
    options.evaluation.finish_at_once = False
    found = options.start()
    assert (found["running"], found["headline"]) == (True, "No option has a result yet.")
    first = found["results"][0]["run_id"]
    options.evaluation.finish(first)
    stopped = options.client.post(f"{URL}/options/{found['id']}/cancel").json()
    assert stopped["running"] is False
    assert stopped["cancelled_at"] is not None
    states = [one["state"] for one in stopped["results"] if one["state"]]
    assert states == ["succeeded", "cancelled", "cancelled"]


def test_a_restart_goes_on_without_a_second_run(options: Options) -> None:
    options.evaluation.finish_at_once = False
    found = options.start()
    runs = set(options.evaluation.runs)
    with db.session() as session:  # as if the app had stopped before it kept the runs
        row = session.get(ComparisonRow, found["id"])
        assert row is not None
        row.options = [one | {"run_id": None} for one in row.options]
    options.evaluation.providers.clear()
    forget().start()
    assert set(options.evaluation.runs) == runs
    again = options.client.get(f"{URL}/options/{found['id']}").json()
    assert [one["run_id"] for one in again["results"]] == [
        one["run_id"] for one in found["results"]
    ]
    assert list(options.evaluation.providers) == [f"fit:{CLAIMS_PROJECT_ID}"]


def test_the_test_set_has_to_belong_to_the_line(options: Options) -> None:
    test_set = options.evaluation.test_sets[SMALL_TEST_SET_ID]
    options.evaluation.test_sets[SMALL_TEST_SET_ID] = replace(test_set, line_id="another")
    refused = options.post(test_set_id=SMALL_TEST_SET_ID)
    assert refused.json()["code"] == "fit.test_set_of_another_line"


def test_every_change_is_in_the_activity_log(options: Options) -> None:
    options.evaluation.finish_at_once = False
    found = options.start()
    options.client.post(f"{URL}/options/{found['id']}/cancel")
    logged = registry.get(Security).audit.search(AuditFilter()).entries
    actions = [entry.action for entry in logged if entry.action.startswith("fit.")]
    assert sorted(actions) == [
        "fit.comparison_cancelled",
        "fit.comparison_started",
        "fit.prompt_saved",
    ]


# --- prompts


def test_a_prompt_never_changes_and_the_same_text_is_kept_once(options: Options) -> None:
    first = options.prompt("Decide the claim.")
    second = options.prompt("Decide the claim quickly.")
    assert options.prompt("  Decide the claim.\n") == first != second
    found = options.client.get(f"{URL}/prompts", params={"line_id": CLAIMS_LINE_ID}).json()
    assert [(one["number"], one["text"]) for one in found] == [
        (2, "Decide the claim quickly."),
        (1, "Decide the claim."),
    ]
    empty = options.client.post(f"{URL}/prompts", json={"line_id": CLAIMS_LINE_ID, "text": " "})
    assert empty.json()["code"] == "fit.prompt_empty"


def test_improving_twice_adds_the_examples_once(options: Options) -> None:
    old = options.prompt("Decide the claim.")
    for _ in range(2):
        better = options.client.post(
            f"{URL}/prompts/{old}/improve", json={"dataset_version_id": CHAT_VERSION_ID}
        ).json()
        old = better["id"]
    assert better["text"].count("Examples of correct answers:") == 1
    assert better["text"].count("Question: ") == 5
    assert better["number"] == 2  # nothing changed the second time
    assert "No test case was used." in better["note"]


def test_a_draft_cannot_improve_a_prompt(options: Options) -> None:
    old = options.prompt("Decide the claim.")
    refused = options.client.post(
        f"{URL}/prompts/{old}/improve", json={"dataset_version_id": DRAFT_VERSION_ID}
    )
    assert (refused.status_code, refused.json()["code"]) == (409, "fit.dataset_not_frozen")


# --- the search


def test_the_search_finds_the_passage_and_leaves_out_copies() -> None:
    search = PassageSearch(CLAIMS_PROJECT_ID, FakeCuration(chunks(WATER, WATER, "Book trains.")))
    assert search.passages("Who approves WATER damage?") == (WATER,)
    assert search.passages('") OR 1=1 -- "trains*"') == ("Book trains.",)
    assert search.passages("?!") == ()
    assert search.passages("nothing of this kind") == ()


def test_the_search_works_without_spaces_between_words() -> None:
    receipt = "領収書は三十日以内に提出します。"
    search = PassageSearch(CLAIMS_PROJECT_ID, FakeCuration(chunks(WATER, receipt)))
    assert search.passages("領収書はいつ提出しますか") == (receipt,)
    assert words_of("Straße 領収書 2x") == ["strasse", "領収", "収書", "2x"]


def test_the_search_uses_the_newest_chunks() -> None:
    curation = FakeCuration(chunks("Old rule about water.", chunk_set_id="set-1"))
    search = PassageSearch(CLAIMS_PROJECT_ID, curation)
    assert search.passages("water") == ("Old rule about water.",)
    newer = FakeCuration(chunks("New rule about water.", chunk_set_id="set-2"))
    search._curation = newer
    assert search.passages("water") == ("New rule about water.",)


def test_the_search_goes_through_every_page() -> None:
    many = [f"Rule {number} about item{number}." for number in range(450)]
    search = PassageSearch(CLAIMS_PROJECT_ID, FakeCuration(chunks(*many)))
    assert search.passages("item449") == ("Rule 449 about item449.",)
    assert len(search.passages("rule about")) == 5
