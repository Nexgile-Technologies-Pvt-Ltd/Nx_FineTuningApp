"""The fake gives fixed answers, so tests that use it always give the same result."""

from __future__ import annotations

import pytest

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.llm import (
    BudgetRefusedError,
    CancelToken,
    LlmCallFailedError,
    LocalOnlyError,
    ResultStatus,
)
from nx_engine.fakes.catalogue import LOCKED_TEACHER_ID, OPEN_TEACHER_ID, FakeCatalogue
from nx_engine.fakes.llm import FakeLlm, sample_for_schema

from .contract_suite import LlmContractSuite, ask


class TestFakeLlm(LlmContractSuite):
    @pytest.fixture
    def llm(self) -> FakeLlm:
        return FakeLlm()

    @pytest.fixture
    def open_id(self) -> str:
        return OPEN_TEACHER_ID

    @pytest.fixture
    def locked_id(self) -> str:
        return LOCKED_TEACHER_ID


def test_same_request_same_answer() -> None:
    first = FakeLlm().generate(ask(OPEN_TEACHER_ID), Purpose.TEACHER)
    assert first == FakeLlm().generate(ask(OPEN_TEACHER_ID), Purpose.TEACHER)
    assert first.sample_data
    assert first.text.startswith("SAMPLE ANSWER")
    other = FakeLlm().generate(ask(OPEN_TEACHER_ID, sample=1), Purpose.TEACHER)
    assert other.text != first.text


def test_own_answers_and_recorded_calls() -> None:
    llm = FakeLlm(answer=lambda request: request.messages[-1].content.upper())
    assert llm.generate(ask(OPEN_TEACHER_ID, "yes"), Purpose.TEACHER).text == "YES"
    assert [call.purpose for call in llm.calls] == [Purpose.TEACHER]


def test_texts_that_have_to_stay_here() -> None:
    llm = FakeLlm()
    assert llm.generate(ask(OPEN_TEACHER_ID, local_only=True), Purpose.TEACHER).text
    with pytest.raises(LocalOnlyError):
        llm.generate(ask(LOCKED_TEACHER_ID, local_only=True), Purpose.JUDGE_REPORTING)


def test_trouble_on_demand() -> None:
    llm = FakeLlm()
    llm.next_results(ResultStatus.CUT, ResultStatus.EMPTY, ResultStatus.ERROR)
    results = [llm.generate(ask(OPEN_TEACHER_ID), Purpose.TEACHER) for _ in range(4)]
    assert [result.status for result in results] == ["cut", "empty", "error", "complete"]
    assert results[0].text
    assert not results[1].text
    assert results[2].error is not None
    with pytest.raises(LlmCallFailedError):
        results[2].require_complete()


def test_refusal_on_demand() -> None:
    llm = FakeLlm()
    llm.next_results(BudgetRefusedError("The sample budget is used up.", "Raise it."))
    with pytest.raises(BudgetRefusedError):
        llm.generate(ask(OPEN_TEACHER_ID), Purpose.TEACHER)
    assert llm.calls == []


def test_answer_that_is_not_json_is_invalid() -> None:
    llm = FakeLlm(answer=lambda _: "not json")
    request = ask(OPEN_TEACHER_ID, response_schema={"type": "object"})
    assert llm.generate(request, Purpose.TEACHER).status is ResultStatus.INVALID


def test_approved_teacher_is_named_in_the_provenance() -> None:
    catalogue = FakeCatalogue()
    catalogue.approve(LOCKED_TEACHER_ID)
    result = FakeLlm(catalogue).generate(ask(LOCKED_TEACHER_ID), Purpose.TEACHER)
    assert result.provenance.approval_id
    assert result.provenance.approved_by


def test_sample_values_fit_common_schemas() -> None:
    schema = {
        "$defs": {"tag": {"type": "string", "minLength": 9, "maxLength": 12}},
        "type": "object",
        "properties": {
            "tags": {"type": "array", "items": {"$ref": "#/$defs/tag"}, "minItems": 2},
            "ok": {"type": "boolean"},
            "note": {"anyOf": [{"type": "null"}, {"type": "string"}]},
            "optional": {"type": "string"},
        },
        "required": ["tags", "ok", "note"],
    }
    value = sample_for_schema(schema, seed="ab")
    assert set(value) == {"tags", "ok", "note"}
    assert len(value["tags"]) == 2
    assert all(9 <= len(tag) <= 12 for tag in value["tags"])
    assert value["ok"] is True
    assert value["note"] is None


def test_cancel_token_calls_back_once() -> None:
    seen: list[str] = []
    token = CancelToken()
    undo = token.on_cancel(lambda: seen.append("undone"))
    token.on_cancel(lambda: seen.append("open call"))
    undo()
    token.cancel()
    token.cancel()
    token.on_cancel(lambda: seen.append("late"))
    assert seen == ["open call", "late"]
    assert token.wait(0)
