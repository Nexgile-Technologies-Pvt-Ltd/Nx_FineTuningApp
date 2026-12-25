"""One set of checks that the fake and the real client both have to pass.

Subclass `LlmContractSuite` and provide the fixtures `llm`, `open_id` (allowed for every
purpose) and `locked_id` (a hosted model that needs an approval as teacher).
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.llm import (
    CallContext,
    CallRefusedError,
    CancelToken,
    GenerateRequest,
    LicenceRefusedError,
    Llm,
    LlmCallFailedError,
    Message,
    Place,
    PurposeRequiredError,
    ResultStatus,
    TextTooLongError,
)

SCHEMA = {
    "type": "object",
    "properties": {"label": {"enum": ["a", "b"]}, "score": {"type": "integer", "minimum": 0}},
    "required": ["label", "score"],
}


def ask(model_id: str, text: str = "Hello", **changes: Any) -> GenerateRequest:
    return GenerateRequest(
        model_id=model_id, messages=(Message(role="user", content=text),), **changes
    )


class LlmContractSuite:
    def test_offers_every_call(self, llm: Llm) -> None:
        assert isinstance(llm, Llm)

    def test_answer_carries_what_every_row_has_to_store(self, llm: Llm, open_id: str) -> None:
        request = ask(open_id, context=CallContext(prompt_version="pairs/3"))
        result = llm.generate(request, Purpose.TEACHER).require_complete()
        assert result.text
        assert result.usage.input_tokens > 0
        assert result.usage.output_tokens > 0
        provenance = result.provenance
        assert provenance.model_id == open_id
        assert provenance.model_version
        assert provenance.provider
        assert provenance.terms_name
        assert provenance.terms_version
        assert provenance.purpose is Purpose.TEACHER
        assert provenance.prompt_version == "pairs/3"

    @pytest.mark.parametrize("purpose", [None, "", "training"])
    def test_no_call_without_a_purpose(self, llm: Llm, open_id: str, purpose: object) -> None:
        with pytest.raises(PurposeRequiredError) as error:
            llm.generate(ask(open_id), cast(Purpose, purpose))
        assert error.value.next_step

    @pytest.mark.parametrize("purpose", [Purpose.TEACHER, Purpose.JUDGE_SHAPING])
    def test_locked_model_is_refused(self, llm: Llm, locked_id: str, purpose: Purpose) -> None:
        with pytest.raises(LicenceRefusedError) as error:
            llm.generate(ask(locked_id), purpose)
        assert error.value.decision.purpose is purpose
        assert error.value.next_step

    def test_unknown_model_is_refused(self, llm: Llm) -> None:
        with pytest.raises(LicenceRefusedError):
            llm.generate(ask("no-such-model"), Purpose.JUDGE_REPORTING)

    def test_long_text_is_refused_and_never_cut(self, llm: Llm, open_id: str) -> None:
        with pytest.raises(TextTooLongError) as error:
            llm.generate(ask(open_id, "word " * 1_000_000), Purpose.TEACHER)
        assert error.value.tokens > error.value.limit

    def test_says_where_a_model_answers_and_asks_nobody(self, llm: Llm, open_id: str) -> None:
        route = llm.find_route(open_id)
        assert route.place in (Place.THIS_COMPUTER, Place.CONNECTION)
        assert route.detail
        assert route.price_path
        assert route.parallel >= 1

    def test_schema_answer_arrives_parsed(self, llm: Llm, open_id: str) -> None:
        result = llm.generate(ask(open_id, response_schema=SCHEMA), Purpose.JUDGE_REPORTING)
        assert result.require_complete().data["label"] in ("a", "b")

    def test_many_gives_every_position_once(self, llm: Llm, open_id: str) -> None:
        requests = [ask(open_id, f"Prompt {n}") for n in range(12)]
        requests.insert(5, ask("no-such-model"))
        outcomes = dict(llm.generate_many(requests, Purpose.TEACHER))
        assert sorted(outcomes) == list(range(13))
        assert isinstance(outcomes[5], CallRefusedError)
        assert sum(isinstance(o, CallRefusedError) for o in outcomes.values()) == 1

    def test_stream_ends_with_the_result(self, llm: Llm, open_id: str) -> None:
        pieces = list(llm.stream(ask(open_id), Purpose.JUDGE_REPORTING))
        result = pieces[-1].result
        assert result is not None
        assert "".join(piece.text for piece in pieces) == result.text
        assert all(piece.result is None for piece in pieces[:-1])

    def test_cancelled_call_is_not_an_answer(self, llm: Llm, open_id: str) -> None:
        cancel = CancelToken()
        cancel.cancel()
        result = llm.generate(ask(open_id), Purpose.TEACHER, cancel=cancel)
        assert result.status is ResultStatus.CANCELLED
        with pytest.raises(LlmCallFailedError):
            result.require_complete()

    def test_embed_gives_one_vector_for_each_text(self, llm: Llm) -> None:
        result = llm.embed(["one", "two", "one"])
        assert len(result.vectors) == 3
        assert {len(vector) for vector in result.vectors} == {result.dimensions}
        assert result.vectors[0] == pytest.approx(result.vectors[2])
        assert llm.embed([]).vectors == ()
