"""The recommendation for every method: what fits the data, the settings of each method, and what
somebody should know before choosing one (TRN-11). The data is made up."""

from __future__ import annotations

from typing import Any

import pytest

from nx_engine.contracts.datasets import NewRow, RowKind
from nx_engine.contracts.training import (
    Adapter,
    AdapterType,
    DatasetRef,
    Method,
    RunSpec,
    Settings,
    Stage,
)
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID
from nx_engine.fakes.datasets import CHAT_VERSION_ID, PREFERENCE_VERSION_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.training import sample_spec

from ..data import Contents, Form
from ..facts import TEXT_LENGTH, DataShape, Part
from ..offers import Place
from ..rules import FACTS, Begin, Recommendation, recommend, unusual
from ..service import service
from ..starts import finished_adapters
from .conftest import Lab
from .test_prepare import PAIR, PLAIN, TALK, new_row, said
from .test_rules import GPU, model

KINDS = {
    Form.CONVERSATION: RowKind.CHAT,
    Form.TEXT: RowKind.CHAT,
    Form.PAIR: RowKind.PREFERENCE,
}


def shape(texts: tuple[int, ...] = (), **rows: int) -> DataShape:
    """Rows of each form, such as `conversation=500`. `texts` are the lengths of plain texts."""
    counts = {Form(name): count for name, count in rows.items()}
    if texts:
        counts[Form.TEXT] = len(texts)
    longest = dict.fromkeys(counts, 700) | ({Form.TEXT: max(texts)} if texts else {})
    kinds = tuple(sorted({KINDS[form] for form in counts}))
    return DataShape("v1", "Sample data, version 1", kinds, Contents(counts, longest, texts))


def offers(advice: Recommendation) -> dict[str, str | None]:
    """Each offer with the reason why it does not fit, or None when it fits."""
    return {one.value: one.reason for one in advice.offers}


def values(advice: Recommendation) -> dict[str, Any]:
    return {one.field: one.value for one in advice.settings}


def test_a_method_is_offered_only_when_the_data_fits() -> None:
    answers, pairs = shape(conversation=500), shape(pair=100)
    advice = recommend(
        [Part(Method.SFT, answers), Part(Method.DPO, pairs)], [model(0.5)], gpu_bytes=GPU
    )
    found = offers(advice)
    assert found["sft"] is None
    assert "no plain text" in (found["continued_pretraining"] or "")
    assert found["dpo"] is found["kto"] is found["orpo"] is None
    assert found["lora"] is found["dora"] is None
    assert "frozen copy" in (found["none"] or ""), "DPO is chosen, and needs a copy"

    texts = recommend([Part(Method.SFT, shape(texts=(500,) * 20))], [model()], gpu_bytes=GPU)
    assert "only plain text" in (offers(texts)["sft"] or "")
    assert offers(texts)["continued_pretraining"] is None

    only_good = recommend([Part(Method.KTO, answers)], [model()], gpu_bytes=GPU)
    assert "only good answers" in (offers(only_good)["kto"] or "")
    assert "no pairs" in (offers(only_good)["dpo"] or "")
    assert only_good.missing and only_good.missing.code == "training.only_good_answers"

    few = recommend([Part(Method.ORPO, shape(pair=9))], [model()], gpu_bytes=GPU)
    assert all("too few" in (offers(few)[name] or "") for name in ("dpo", "orpo"))
    assert offers(few)["kto"] is None, "9 pairs are 18 answers for KTO"


def test_every_offer_says_when_to_use_it_and_when_not() -> None:
    parts = [Part(Method.SFT, shape(conversation=500)), Part(Method.ORPO, shape(pair=100))]
    advice = recommend(parts, [model()], gpu_bytes=GPU)
    places = {one.place for one in advice.offers}
    assert places == {Place.FIRST, Place.PAIRS, Place.TUNING}
    assert len(advice.offers) == 3 + 3 + 3  # SFT, pretraining, GRPO; three for pairs; three tunings
    for one in advice.offers:
        assert one.when.endswith(".") and one.when_not.endswith(".")
        assert one.source.url.startswith("https://")
    experimental = [one.value for one in advice.offers if one.experimental]
    assert experimental == ["orpo"], "TRL 1.20.0 keeps ORPO in trl.experimental"
    assert [one.value for one in advice.offers if one.chosen] == ["sft", "orpo", "lora"]


def test_full_tuning_needs_memory_for_every_weight() -> None:
    answers = [Part(Method.SFT, shape(conversation=500))]
    found = offers(recommend(answers, [model(4)], gpu_bytes=GPU))
    assert "64 GB" in (found["none"] or "") and "24 GB" in (found["none"] or "")
    assert offers(recommend(answers, [model(0.5)], gpu_bytes=GPU))["none"] is None

    advice = recommend(answers, [model(0.5)], gpu_bytes=GPU, tuning=AdapterType.NONE)
    found_values = values(advice)
    assert found_values["precision.weights_bits"] == 16
    assert found_values["stages[0].settings.learning_rate"] == 2e-5
    assert not any(field.startswith("adapter.") for field in found_values)
    assert advice.adapter.type is AdapterType.NONE
    # DPO and KTO compare with a frozen copy, and that would be a second whole model.
    pairs = [*answers, Part(Method.DPO, shape(pair=100))]
    refused = recommend(pairs, [model(0.5)], gpu_bytes=GPU, tuning=AdapterType.NONE)
    assert refused.missing and refused.missing.code == "training.method_needs_adapter"
    assert offers(refused)["orpo"] is None
    assert "frozen copy" in (offers(refused)["kto"] or "")


def test_dora_has_the_settings_of_lora() -> None:
    answers = [Part(Method.SFT, shape(conversation=500))]
    lora = recommend(answers, [model()], gpu_bytes=GPU)
    dora = recommend(answers, [model()], gpu_bytes=GPU, tuning=AdapterType.DORA)
    assert dora.settings == lora.settings
    assert dora.adapter == lora.adapter.model_copy(update={"type": AdapterType.DORA})


def test_plain_text_learns_with_smaller_steps_and_a_warning_about_facts() -> None:
    long = shape(texts=(500,) * 30 + (5_000,))
    advice = recommend([Part(Method.CONTINUED_PRETRAINING, long)], [model()], gpu_bytes=GPU)
    assert advice.missing is None
    found = values(advice)
    assert found["stages[0].settings.learning_rate"] == 5e-5
    assert found["stages[0].settings.max_length"] == TEXT_LENGTH
    length = next(one for one in advice.settings if one.field.endswith("max_length"))
    assert "longer texts become several rows" in length.why
    [method] = advice.methods
    assert "about 33 rows" in method.why, "the long text makes three rows"
    [caution] = advice.cautions
    assert caution.warning == FACTS
    assert "19 to 31 points" in FACTS and "25.8%" in FACTS and "43.2%" in FACTS
    assert caution.source and caution.source.url == "https://arxiv.org/html/2312.05934v3"
    short = recommend([Part(Method.SFT, shape(conversation=500))], [model()], gpu_bytes=GPU)
    assert short.cautions == []
    few = recommend(
        [Part(Method.CONTINUED_PRETRAINING, shape(texts=(100,) * 3))], [], gpu_bytes=GPU
    )
    assert few.missing and few.missing.code == "training.too_little_text"


def test_pairs_alone_need_orpo_or_kto_or_an_adapter() -> None:
    pairs = shape(pair=200)
    dpo = recommend([Part(Method.DPO, pairs)], [model()], gpu_bytes=GPU)
    assert dpo.missing and dpo.missing.code == "training.needs_first_part"
    assert "ORPO or KTO" in dpo.missing.next_step
    assert "first part" in (offers(dpo)["dpo"] or "")

    orpo = recommend([Part(Method.ORPO, pairs)], [model()], gpu_bytes=GPU)
    assert orpo.missing is None
    assert [one.method for one in orpo.methods] == [Method.ORPO]
    assert "without a first part" in orpo.methods[0].why
    found = values(orpo)
    assert found["stages[0].settings.learning_rate"] == 8e-6
    assert found["stages[0].settings.beta"] == 0.1
    assert found["stages[0].settings.epochs"] == 3, "it learns the answers too"
    begin = Begin("Sample run", Adapter())
    after = recommend([Part(Method.DPO, pairs)], [model()], gpu_bytes=GPU, begin=begin)
    assert after.missing is None
    assert not any(one.place is Place.TUNING for one in after.offers), "the adapter stays"


def test_kto_has_its_own_settings_and_rows() -> None:
    pairs = shape(conversation=40, pair=100)
    alone = recommend([Part(Method.KTO, pairs)], [model()], gpu_bytes=GPU)
    found = values(alone)
    assert found["stages[0].settings.batch_size"] == 4, "TRL: at least 4"
    assert found["stages[0].settings.learning_rate"] == 1e-6
    assert "140 good and 100 bad answers" in alone.methods[0].why
    after = recommend(
        [Part(Method.SFT, shape(conversation=500)), Part(Method.KTO, pairs)],
        [model()],
        gpu_bytes=GPU,
    )
    first, second = after.stages
    assert (first.batch_size, second.batch_size) == (2, 4)
    assert second.batch_size * second.gradient_accumulation == 16
    assert second.max_length == first.max_length


def test_a_mac_offers_no_method_that_compares_answers() -> None:
    parts = [Part(Method.SFT, shape(conversation=500)), Part(Method.DPO, shape(pair=100))]
    found = offers(recommend(parts, [model()], gpu_bytes=GPU, on_a_mac=True))
    assert all("MLX-LM" in (found[name] or "") for name in ("dpo", "kto", "orpo"))
    assert found["sft"] is found["dora"] is None


@pytest.mark.parametrize(
    ("method", "kind", "rate", "unusual_too"),
    [
        (Method.KTO, AdapterType.LORA, 1e-5, True),
        (Method.ORPO, AdapterType.LORA, 1e-5, False),
        (Method.SFT, AdapterType.NONE, 2e-4, True),
        (Method.SFT, AdapterType.DORA, 2e-4, False),
    ],
)
def test_each_method_has_its_own_safe_range(
    method: Method, kind: AdapterType, rate: float, unusual_too: bool
) -> None:
    settings = Settings(learning_rate=rate, beta=0.1 if method.compares else None, batch_size=4)
    stage = Stage(
        method=method, dataset=DatasetRef(version_id="v", digest="0" * 64), settings=settings
    )
    spec = RunSpec.model_validate(
        sample_spec()
        .model_copy(update={"stages": (stage,), "adapter": Adapter(type=kind)})
        .model_dump(by_alias=True)
    )
    fields = [one.field for one in unusual(spec)]
    assert ("stages[0].settings.learning_rate" in fields) is unusual_too


# With the API


def version_with(lab: Lab, *rows: NewRow) -> str:
    draft = lab.datasets.create_draft(project_id=CLAIMS_PROJECT_ID, name="Sample rows")
    lab.datasets.add_rows(draft.id, list(rows))
    return lab.datasets.freeze(draft.id).id


def wish(**changes: Any) -> dict[str, Any]:
    return {
        "project_id": CLAIMS_PROJECT_ID,
        "line_id": CLAIMS_LINE_ID,
        "model_ids": [OPEN_STUDENT_ID],
    } | changes


def test_the_screen_gets_the_offers_and_the_method_that_fits(lab: Lab) -> None:
    advice = lab.post("/recommendation", wish(dataset_version_id=CHAT_VERSION_ID))
    assert [one["method"] for one in advice["methods"]] == ["sft"]
    texts = version_with(lab, *[PLAIN] * 12)
    advice = lab.post("/recommendation", wish(dataset_version_id=texts))
    assert [one["method"] for one in advice["methods"]] == ["continued_pretraining"]
    assert advice["cautions"][0]["warning"] == FACTS
    alone = lab.post("/recommendation", wish(preference_version_id=PREFERENCE_VERSION_ID))
    assert [one["method"] for one in alone["methods"]] == ["orpo"]
    kto = lab.post(
        "/recommendation",
        wish(
            dataset_version_id=CHAT_VERSION_ID,
            preference_version_id=PREFERENCE_VERSION_ID,
            preference_method="kto",
            adapter_type="dora",
        ),
    )
    assert [one["method"] for one in kto["methods"]] == ["sft", "kto"]
    assert kto["adapter"]["type"] == "dora"
    assert kto["stages"][1]["batch_size"] == 4


def test_the_plan_warns_about_facts_and_counts_the_rows_of_the_method(
    lab: Lab, choices: Any
) -> None:
    texts = version_with(lab, *[PLAIN] * 12, TALK)
    body = choices(OPEN_STUDENT_ID)
    body["stages"] = [{"method": "continued_pretraining", "dataset_version_id": texts}]
    plan = lab.post("/plan", body)
    assert FACTS in plan["warnings"]
    assert plan["train_rows"] == 12, "the conversation is not plain text"
    long = version_with(lab, new_row(said("assistant", "word " * 2_000)), *[PLAIN] * 11)
    body["stages"] = [{"method": "sft", "dataset_version_id": long}]
    candidate = lab.post("/plan", body)["candidates"][0]
    assert candidate["problems"][0]["code"] == "training.dataset_wrong_kind"
    body["stages"] = [{"method": "orpo", "dataset_version_id": version_with(lab, *[PAIR] * 12)}]
    plan = lab.post("/plan", body)
    assert plan["candidates"][0]["problems"] == []
    settings = plan["candidates"][0]["run_file"]
    assert "learning_rate: 8.0e-06" in settings or "learning_rate: 8e-06" in settings


# The result of full tuning


def test_full_tuning_gives_a_whole_model_that_no_run_goes_on_from(lab: Lab, choices: Any) -> None:
    from .worker_compute import TINY_ID

    # The stand-in of `compute` gives every model 4 billion parameters, so all weights do not fit.
    tiny = {"model_id": TINY_ID, "override_reason": "The tiny model has far fewer."}
    body = choices(
        TINY_ID, candidates=[tiny], adapter={"type": "none"}, precision={"weights_bits": 16}
    )
    plan = lab.post("/plan", body)
    [candidate] = plan["candidates"]
    assert candidate["can_start"], candidate["problems"]
    assert {part["name"] for part in candidate["memory"]} >= {"gradients", "optimiser"}
    [run] = lab.post(
        "/launches", {"choices": body, "confirmed": [candidate["digest"]]}, status=201
    )["runs"]
    ended = lab.wait(run["id"])
    assert ended["state"] == "succeeded"
    assert ended["has_result"] and not ended["has_adapter"]
    assert ended["method_name"] == "Full tuning"
    names = {file["name"] for file in service().row(run["id"]).result_files}
    assert {"model.safetensors", "config.json", "run.yaml"} <= names
    refused = lab.client.get(
        lab.api + "/options",
        params={
            "project_id": CLAIMS_PROJECT_ID,
            "line_id": CLAIMS_LINE_ID,
            "start_run_id": run["id"],
        },
    )
    assert refused.status_code == 404
    assert refused.json()["code"] == "training.adapter_not_found"

    # A run file that names the whole model as its start is refused too.
    files = service().files_of_project(CLAIMS_PROJECT_ID)
    [(result, _)] = finished_adapters(service().folder(run["id"]), files)
    start = {"run_id": run["id"], "adapter_digest": result.digest}
    again = choices(TINY_ID, start_from=start)
    refused = lab.client.post(lab.api + "/plan", json=again)
    assert refused.json()["code"] == "training.start_from_whole_model", refused.text


def test_a_search_of_full_tuning_cannot_change_the_rank(lab: Lab, choices: Any) -> None:
    from .worker_compute import TINY_ID

    launch = choices(TINY_ID, adapter={"type": "none"}, name="Sample search")
    body = {
        "launch": launch,
        "ranges": [{"field": "adapter.rank", "low": 8, "high": 32}],
        "hours": 10,
        "most_trials": 4,
    }
    plan = lab.post("/searches/plan", body)
    assert not plan["can_start"]
    assert "training.search_unknown_setting" in [one["code"] for one in plan["problems"]]


# Reinforcement tuning (#130)


def test_reinforcement_is_offered_for_questions_with_answers() -> None:
    advice = recommend([Part(Method.GRPO, shape(conversation=500))], [model()], gpu_bytes=GPU)
    offer = next(one for one in advice.offers if one.value == "grpo")
    assert offer.place is Place.FIRST and offer.fits and offer.chosen
    assert advice.missing is None
    assert advice.methods[0].method is Method.GRPO and "graders" in advice.methods[0].why
    settings = advice.stages[0]
    assert settings.learning_rate == 1e-6, "the default of TRL 1.20.0"
    assert (settings.batch_size * settings.gradient_accumulation) % 8 == 0, "groups of 8 answers"


def test_reinforcement_keeps_whole_groups_with_any_batch_size() -> None:
    parts = [Part(Method.GRPO, shape(conversation=500))]
    for batch in (1, 3, 6, 12):
        advice = recommend(
            parts, [model()], gpu_bytes=GPU, changed={"stages[0].settings.batch_size": batch}
        )
        accumulation = advice.stages[0].gradient_accumulation
        assert (batch * accumulation) % 8 == 0, batch


def test_reinforcement_is_not_offered_on_a_mac_or_for_plain_text() -> None:
    on_a_mac = recommend(
        [Part(Method.SFT, shape(conversation=500))], [model()], gpu_bytes=GPU, on_a_mac=True
    )
    offer = next(one for one in on_a_mac.offers if one.value == "grpo")
    assert not offer.fits and "NVIDIA" in (offer.reason or "")
    plain = recommend([Part(Method.GRPO, shape(texts=(400,)))], [model()], gpu_bytes=GPU)
    assert plain.missing is not None
