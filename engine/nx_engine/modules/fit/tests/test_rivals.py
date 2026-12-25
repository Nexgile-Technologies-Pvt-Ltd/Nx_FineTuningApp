"""The break-even volume against every model that passes the test (#65). The results are made up."""

from __future__ import annotations

from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Catalogue, ModelKind
from nx_engine.contracts.evaluation import Evaluation, PassageProvider, Subject
from nx_engine.core import registry
from nx_engine.fakes.catalogue import make_model
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID, FakeEvaluation
from nx_engine.fakes.projects import CLAIMS_LINE_ID
from nx_engine.modules.fit.tests.test_estimate import BILLION, H100, HAIKU, inputs, usd
from nx_engine.modules.fit.tests.world import LOCAL, URL, Here, forget

OPUS, SONNET, OSS = "claude-opus-5-6", "claude-sonnet-5-6", "openai/gpt-oss-120b"
#: The example of docs/requirements.md: two H100, and nobody has measured their speed.
EXAMPLE: dict[str, Any] = {"serving": {**H100, "tokens_per_second": None}, "volume": None}


class Rivals:
    def __init__(self, client: TestClient, evaluation: FakeEvaluation) -> None:
        self.client = client
        self.evaluation = evaluation

    def test(self, model_id: str, passed: int = 190) -> None:
        self.evaluation.set_result(model_id, passed=passed)
        self.evaluation.run(CLAIMS_TEST_SET_ID, Subject.hosted_model(model_id))

    def compare(self, **changes: Any) -> dict[str, Any]:
        body = {"line_id": CLAIMS_LINE_ID, "inputs": inputs(**changes)}
        answer = self.client.post(f"{URL}/estimates/rivals", json=body)
        assert answer.status_code == 200, answer.text
        return dict(answer.json())


@pytest.fixture
def rivals(client: TestClient) -> Rivals:
    services, evaluation = registry.current(), FakeEvaluation()
    hosted = {
        OPUS: "Claude Opus 5.6",
        SONNET: "Claude Sonnet 5.6",
        OSS: "gpt-oss-120B",
        HAIKU["model"]: "Claude Haiku 5.5",
        "sample-unpriced": "Sample Unpriced",
    }
    services.provide(Evaluation, evaluation)
    services.provide(
        Catalogue,
        Here(
            [
                *(
                    make_model(key, name=name, kind=ModelKind.HOSTED)
                    for key, name in hosted.items()
                ),
                make_model(LOCAL, name="Sample Local"),
            ]
        ),
    )
    forget()
    return Rivals(client, evaluation)


def bars(found: dict[str, Any]) -> list[tuple[str, str]]:
    return [(one["name"], one["break_even"]["text"]) for one in found["rivals"]]


def test_the_chart_shows_the_four_values_of_the_requirements(rivals: Rivals) -> None:
    for model in (OPUS, SONNET, OSS, HAIKU["model"]):
        rivals.test(model)
    found = rivals.compare(**EXAMPLE)
    # the values and the prices of "Do not tune when a cheap model already passes"
    assert bars(found) == [
        ("Claude Haiku 5.5", "34.8 billion tokens a month, with 2 GPUs"),
        ("gpt-oss-120B", "26.1 billion tokens a month, with 2 GPUs"),
        ("Claude Sonnet 5.6", "1.74 billion tokens a month, with 2 GPUs"),
        ("Claude Opus 5.6", "870 million tokens a month, with 2 GPUs"),
    ]
    assert [one["price"]["amount"] for one in found["rivals"]] == [
        usd(0.18),
        usd(0.24),
        usd(3.6),
        usd(7.2),
    ]
    assert found["test_set"] == "“Sample: Claims triage cases”, version 2"
    assert all(one["price"]["source_url"] for one in found["rivals"])


def test_the_headline_uses_the_cheapest_model_that_passes(rivals: Rivals) -> None:
    rivals.test(OPUS)
    found = rivals.compare(volume=str(2 * BILLION))
    assert (found["outcome"], found["action"]) == ("pays", None)
    assert found["headline"].startswith("Claude Opus 5.6 is the hardest to beat")
    rivals.test(OSS)
    rivals.test(HAIKU["model"])
    found = rivals.compare(volume=str(2 * BILLION))
    assert found["headline"] == (
        "Claude Haiku 5.5 is the hardest to beat: own GPUs cost no more from 34.8 billion tokens "
        "a month"
    )
    assert found["outcome"] == "below"
    assert found["action"] == "Do not tune to save money. This task has 2 billion."
    assert rivals.compare(volume=None)["outcome"] == "volume_unknown"


def test_only_models_that_passed_have_a_bar(rivals: Rivals) -> None:
    rivals.test(OPUS)
    rivals.test(HAIKU["model"], passed=120)
    rivals.test(LOCAL)
    rivals.test("sample-unpriced")
    found = rivals.compare()
    assert [name for name, _ in bars(found)] == ["Claude Opus 5.6"]
    left_out = {one["name"]: (one["passes"], one["reason"]) for one in found["left_out"]}
    assert left_out == {
        "Claude Haiku 5.5": (False, "It has 120 of 200 cases. Sample: too many cases failed."),
        "Sample Local": (
            True,
            "It runs on this computer, so it has no price for each token. It needs GPUs just like "
            "a tuned model.",
        ),
        # a price that is unknown is never drawn at zero
        "Sample Unpriced": (True, "The price book has no price for it. Add one with its source."),
    }


def test_a_model_passes_when_one_of_its_prompts_does(rivals: Rivals) -> None:
    rivals.test(OPUS, passed=100)
    assert rivals.compare()["rivals"] == []
    rivals.test(OPUS, passed=190)
    rivals.test(OPUS, passed=110)
    [bar] = rivals.compare()["rivals"]
    assert bar["tested"] == "190 of 200 cases"


def test_a_model_that_passes_only_with_documents_has_no_bar(rivals: Rivals) -> None:
    rivals.evaluation.set_result(OPUS, passed=190)
    rivals.evaluation.register_passage_provider("sample", cast(PassageProvider, object()))
    rivals.evaluation.run(
        CLAIMS_TEST_SET_ID, Subject.with_retrieval(OPUS, "sample", label="Sample")
    )
    found = rivals.compare()
    assert found["rivals"] == []
    [one] = found["left_out"]
    assert one["reason"].startswith("It passes only with your documents, with 190 of 200 cases.")


def test_no_model_passes_or_was_tested(rivals: Rivals) -> None:
    found = rivals.compare()
    assert (found["outcome"], found["rivals"]) == ("nothing_to_compare", [])
    assert found["headline"] == "No model has been tested yet"
    rivals.test(OPUS, passed=100)
    found = rivals.compare()
    assert found["headline"] == "No model passes the test yet"
    assert "the task or the test may be the problem" in found["action"]
    rivals.test("sample-unpriced")
    assert rivals.compare()["headline"] == "The models that pass have no price to compare with"


def test_a_model_that_is_cheaper_at_every_volume_says_never(rivals: Rivals) -> None:
    rivals.test(OPUS)
    rivals.test(HAIKU["model"])
    # 100 tokens a second at a third of the load: one GPU carries 87.6 million tokens a month
    slow = {**H100, "tokens_per_second": "100"}
    found = rivals.compare(serving=slow)
    assert found["outcome"] == "never"
    assert found["headline"].startswith("Claude Haiku 5.5 is cheaper at every volume")
    never = found["rivals"][0]["break_even"]
    assert never == {
        "tokens": None,
        "gpus": None,
        "text": "Never. Each GPU costs more than it can save.",
    }


def test_the_bar_shows_when_more_gpus_are_needed(rivals: Rivals) -> None:
    rivals.test(OPUS)
    rivals.test(OSS)
    # one GPU carries 17.52 billion tokens a month, and two of them 35.04 billion
    fast = {**H100, "at_least": 1, "tokens_per_second": "20000", "peak_factor": "3"}
    found = rivals.compare(serving=fast)
    shown = {one["name"]: (one["break_even"]["gpus"], one["more_gpus"]) for one in found["rivals"]}
    assert shown == {"gpt-oss-120B": (1, False), "Claude Opus 5.6": (1, False)}
    slower = {**fast, "tokens_per_second": "16000", "other_per_month": usd(1_000)}
    found = rivals.compare(serving=slower)
    shown = {one["name"]: (one["break_even"]["gpus"], one["more_gpus"]) for one in found["rivals"]}
    assert shown["Claude Opus 5.6"] == (1, False)
    assert shown["gpt-oss-120B"][1] is True
    assert shown["gpt-oss-120B"][0] > 1


def test_an_unknown_gpu_price_is_asked_for(rivals: Rivals) -> None:
    rivals.test(OPUS)
    found = rivals.compare(serving={"gpu": None, "path": None})
    assert (found["outcome"], found["headline"]) == (
        "gpu_price_unknown",
        "What does one GPU cost in an hour?",
    )
    assert found["rivals"] == []
    free = rivals.compare(serving={"gpu": None, "path": None, "own_hourly": usd(0)})
    assert free["outcome"] == "pays"
    assert free["headline"].startswith("Own GPUs pay from the first token")


def test_cheaper_models_that_nobody_tested_are_named(rivals: Rivals) -> None:
    rivals.test(OPUS)
    assert rivals.compare()["notes"][-1] == (
        "These cost even less and were not tested on this test set: Claude Haiku 5.5, "
        "gpt-oss-120B, Claude Sonnet 5.6."
    )
    rivals.test(HAIKU["model"])
    assert "not tested" not in rivals.compare()["notes"][-1]


def test_a_test_on_an_older_version_does_not_count(rivals: Rivals) -> None:
    from dataclasses import replace

    rivals.test(OPUS)
    sets = rivals.evaluation.test_sets
    sets[CLAIMS_TEST_SET_ID] = replace(sets[CLAIMS_TEST_SET_ID], version=3)
    found = rivals.compare()
    assert found["rivals"] == []
    assert found["left_out"][0]["reason"] == (
        "It was tested on version 2 of the test set, and version 3 is in use now."
    )


def test_a_saving_against_the_dearest_model_is_no_payback_when_a_cheaper_one_passes(
    rivals: Rivals,
) -> None:
    rivals.test(OPUS)
    body = {"line_id": CLAIMS_LINE_ID, "inputs": inputs()}
    saved = rivals.client.post(f"{URL}/estimates", json=body).json()
    assert saved["result"]["outcome"] == "pays"

    def saving() -> dict[str, Any]:
        ask = {"line_id": CLAIMS_LINE_ID, "answers": {}}
        found = rivals.client.post(f"{URL}/verdicts", json=ask).json()
        [one] = [one for one in found["findings"] if one["rule"] == "saving_is_positive"]
        return dict(one)

    assert saving()["outcome"] == "passed"
    rivals.test(HAIKU["model"])
    found = saving()
    assert (found["outcome"], found["points_to"]) == ("failed", "no_payback")
    assert found["detail"] == (
        "Claude Haiku 5.5 passes too, and costs 0.18 USD for 1M tokens. Against it, own GPUs cost "
        "no more from 34.8 billion tokens a month, and this task has 2 billion tokens a month."
    )
    assert (found["value"], found["limit"]) == (
        "2 billion tokens a month",
        "34.8 billion tokens a month",
    )
