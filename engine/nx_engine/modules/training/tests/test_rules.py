"""The recommendation: the same facts give the same settings, and each one says why (TRN-3)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from nx_engine.contracts.datasets import DatasetRow, Message, RowKind, Split, ToolCall
from nx_engine.contracts.security import AuditFilter
from nx_engine.contracts.training import Method, Settings, load_run_file
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OTHER_STUDENT_ID
from nx_engine.fakes.datasets import CHAT_VERSION_ID, PREFERENCE_VERSION_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

from ..data import Contents, Form, tokens_of
from ..rules import DataShape, ModelShape, Part, Recommendation, recommend
from .conftest import Lab
from .worker_compute import TINY_ID, mac

Make = Callable[..., dict[str, Any]]
CHAT, PAIRS = (RowKind.CHAT,), (RowKind.PREFERENCE,)
GPU = 24_000_000_000


def data(rows: int, longest: int = 700, kinds: tuple[RowKind, ...] = CHAT) -> DataShape:
    form = Form.PAIR if kinds == PAIRS else Form.CONVERSATION
    contents = Contents({form: rows}, {form: longest}) if rows else Contents()
    return DataShape("v1", "Sample data, version 1", kinds, contents)


def advise(chat: DataShape | None, pairs: DataShape | None, models: Any, **options: Any) -> Any:
    """Answers first and pairs second, as most runs have them."""
    parts = []
    if chat is not None or pairs is None or options.get("begin") is None:
        parts.append(Part(Method.SFT, chat))
    if pairs is not None:
        parts.append(Part(Method.DPO, pairs))
    return recommend(parts, models, **options)


def model(billions: float | None = 4, context: int | None = 32_768) -> ModelShape:
    size = None if billions is None else int(billions * 1e9)
    return ModelShape("Sample model", size, context, None if size is None else size * 2)


def values(advice: Recommendation) -> dict[str, Any]:
    return {one.field.rpartition(".")[2]: one.value for one in advice.settings}


@pytest.mark.parametrize(
    ("what", "rows", "longest", "size", "expected"),
    [
        ("a first try with few examples", 50, 300, 4, (3, 2e-4, 2, 1, 512, 16, 32, 16)),
        ("a typical set of answers", 500, 900, 4, (3, 2e-4, 2, 8, 1024, 16, 32, 16)),
        ("answers for a model of 8B", 3_000, 1_500, 8, (2, 2e-4, 2, 8, 2048, 16, 32, 4)),
        ("a large set for a large model", 50_000, 9_000, 32, (1, 1e-4, 2, 8, 8192, 32, 64, 4)),
        ("a model of unknown size", 500, 900, None, (3, 1e-4, 1, 16, 1024, 16, 32, 4)),
    ],
)
def test_typical_datasets_and_their_settings(
    what: str, rows: int, longest: int, size: float | None, expected: tuple[float, ...]
) -> None:
    advice = advise(data(rows, longest), None, [model(size)], gpu_bytes=GPU)
    names = [
        "epochs",
        "learning_rate",
        "batch_size",
        "gradient_accumulation",
        "max_length",
        "rank",
        "alpha",
        "weights_bits",
    ]
    found = values(advice)
    assert tuple(found[name] for name in names) == expected, what
    assert [one.method for one in advice.methods] == [Method.SFT]
    again = advise(data(rows, longest), None, [model(size)], gpu_bytes=GPU)
    assert again == advice, "the same data always gives the same recommendation"


def test_each_setting_says_what_it_does_why_and_where_it_comes_from() -> None:
    pairs = data(200, kinds=PAIRS)
    for models in ([model()], [model(None)], [model(70)]):
        advice = advise(data(500), pairs, models, gpu_bytes=GPU)
        for one in advice.settings:
            assert one.what.endswith(".") and one.why.endswith("."), one.field
            assert one.source is None or one.source.url.startswith("https://")
        for method in advice.methods:
            assert method.why and method.source
    # Our own choices are marked by having no source. This list is also in E14.6.md.
    advice = advise(data(500), pairs, [model()], gpu_bytes=GPU)
    own = {one.field for one in advice.settings if one.source is None}
    assert own == {"stages[0].settings.max_length", "validation.patience", "seed"}


def test_every_recommended_value_is_inside_its_own_safe_range() -> None:
    for rows in (0, 10, 60, 999, 5_000, 1_000_000):
        for size in (None, 0.5, 8, 70):
            for context in (None, 512, 1_000_000):
                advice = advise(
                    data(rows), data(rows, kinds=PAIRS), [model(size, context)], gpu_bytes=GPU
                )
                for one in advice.settings:
                    if one.safe_low is not None and one.safe_high is not None:
                        assert not isinstance(one.value, str)
                        assert one.safe_low <= one.value <= one.safe_high, (one, rows, size)
                complete = advice.stages[0].model_dump()
                assert set(complete) == set(Settings.model_fields)


def test_preferences_follow_the_answers() -> None:
    advice = advise(data(500), data(200, 1_500, PAIRS), [model()], gpu_bytes=GPU)
    assert [one.method for one in advice.methods] == [Method.SFT, Method.DPO]
    first, second = advice.stages
    assert first.beta is None and second.beta == 0.1
    assert second.learning_rate < first.learning_rate
    assert first.max_length == second.max_length == 2048, "the longest row of both"
    assert first.batch_size == second.batch_size


@pytest.mark.parametrize(
    ("chat", "code", "words"),
    [
        (None, "training.no_dataset", "No dataset version"),
        (data(300, kinds=PAIRS), "training.only_preferences", "Conversations with an answer are"),
        (data(0, kinds=()), "training.nothing_to_learn", "needs conversations"),
        (data(0), "training.no_training_rows", "training part"),
        (data(9), "training.too_few_rows", "at least 10"),
    ],
)
def test_data_that_fits_no_method_says_what_is_missing(
    chat: DataShape | None, code: str, words: str
) -> None:
    advice = advise(chat, None, [model()], gpu_bytes=GPU)
    assert advice.missing and advice.missing.code == code
    assert words in advice.missing.detail and advice.missing.next_step
    assert not advice.methods
    assert advice.stages, "there are still values to begin with"


def test_an_unknown_model_gets_careful_settings_and_a_note() -> None:
    known = values(advise(data(500), None, [model()], gpu_bytes=GPU))
    advice = advise(data(500), None, [model(), model(None)], gpu_bytes=GPU)
    careful = values(advice)
    assert careful["learning_rate"] < known["learning_rate"]
    assert careful["batch_size"] < known["batch_size"]
    assert careful["weights_bits"] < known["weights_bits"]
    assert any("does not know how large Sample model is" in note for note in advice.notes)


def test_settings_that_depend_on_a_change_follow_it() -> None:
    changed = {"adapter.rank": 64, "stages[0].settings.batch_size": 4}
    found = values(advise(data(500), None, [model()], gpu_bytes=GPU, changed=changed))
    assert found["alpha"] == 128
    assert found["gradient_accumulation"] == 4, "still 16 rows for each step"
    assert found["rank"] == 16 and found["batch_size"] == 2, "the advice itself stays"


def test_no_model_reads_more_than_it_can() -> None:
    advice = advise(data(500, 5_000), None, [model(context=4_096), model()], gpu_bytes=GPU)
    assert values(advice)["max_length"] == 4_096
    assert "cannot read more" in next(o.why for o in advice.settings if "length" in o.field)


def test_a_target_without_a_gpu_gets_16_bits() -> None:
    assert values(advise(data(500), None, [model()], gpu_bytes=None))["weights_bits"] == 16


def test_the_guess_of_the_length() -> None:
    def row(*texts: str, **more: Any) -> DatasetRow:
        messages = tuple(Message(role="user", content=text) for text in texts)
        kind = RowKind.PREFERENCE if "chosen" in more else RowKind.CHAT
        return DatasetRow(
            row_id="r", position=1, kind=kind, messages=messages, content_digest="d", **more
        )

    assert tokens_of(row("a" * 300)) == 108
    assert tokens_of(row("保" * 300)) == 308, "one token for each character of other scripts"
    long, short = (Message(role="assistant", content="a" * size) for size in (600, 30))
    assert tokens_of(row("a" * 300, chosen=(short,), rejected=(long,))) == 316
    call = Message(
        role="assistant", content=None, tool_calls=(ToolCall(id="1", name="f", arguments="x" * 30),)
    )
    assert tokens_of(row("a" * 300, chosen=(call,), rejected=(call,), tools="t" * 30)) == 136


# With the API


def wish(**changes: Any) -> dict[str, Any]:
    return {
        "project_id": CLAIMS_PROJECT_ID,
        "line_id": CLAIMS_LINE_ID,
        "dataset_version_id": CHAT_VERSION_ID,
        "model_ids": [OPEN_STUDENT_ID],
    } | changes


def test_the_launch_screen_begins_with_the_recommendation(lab: Lab) -> None:
    options = lab.get("/options", project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    advice = lab.post("/recommendation", wish(model_ids=options["suggested"]))
    assert options["recommendation"] == advice
    assert advice["methods"][0]["dataset_version_id"] == CHAT_VERSION_ID
    assert any("A second part can learn from them" in note for note in advice["notes"])


def test_what_is_left_out_comes_from_the_recommendation(lab: Lab, choices: Make) -> None:
    advice = lab.post("/recommendation", wish())
    body = choices(OPEN_STUDENT_ID)
    spec = load_run_file(lab.post("/plan", body)["candidates"][0]["run_file"])
    assert spec.stages[0].settings.model_dump(mode="json") == advice["stages"][0]
    assert spec.adapter.model_dump(mode="json") == advice["adapter"]

    # One value of one's own. The settings that depend on it follow, and the others stay.
    body["adapter"] = {"rank": 64}
    body["stages"][0]["settings"] = {"epochs": 2}
    spec = load_run_file(lab.post("/plan", body)["candidates"][0]["run_file"])
    assert (spec.adapter.rank, spec.adapter.alpha) == (64, 128)
    assert spec.stages[0].settings.epochs == 2
    rest = {**advice["stages"][0], "epochs": 2.0}
    assert spec.stages[0].settings.model_dump(mode="json") == rest


def test_a_mac_gets_no_advice_to_learn_from_preferences(lab: Lab) -> None:
    lab.compute.machine = mac()
    advice = lab.post("/recommendation", wish())
    assert not any("second part" in note for note in advice["notes"])


def test_a_dataset_with_both_kinds_counts_each_of_them(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [
        *lab.datasets.iter_rows(CHAT_VERSION_ID, split=Split.TRAIN),
        *lab.datasets.iter_rows(PREFERENCE_VERSION_ID, split=Split.TRAIN),
    ]
    version = lab.datasets.get_version(CHAT_VERSION_ID)
    both = replace(version, id="both", digest="d-both", kinds=(RowKind.CHAT, RowKind.PREFERENCE))
    monkeypatch.setattr(lab.datasets, "get_version", lambda version_id: both)
    monkeypatch.setattr(lab.datasets, "iter_rows", lambda version_id, split: iter(rows))
    advice = lab.post(
        "/recommendation", wish(dataset_version_id="both", preference_version_id="both")
    )
    chats = sum(row.kind is RowKind.CHAT for row in rows)
    assert f"{chats} conversations" in advice["methods"][0]["why"]
    assert f"{len(rows) - chats} pairs" in advice["methods"][1]["why"]


def test_an_unusual_value_needs_a_confirmation(lab: Lab, choices: Make) -> None:
    body = choices(TINY_ID, OTHER_STUDENT_ID)
    body["stages"][0]["settings"] = {"epochs": 12, "learning_rate": 5e-3}
    body["adapter"] = {"rank": 16, "alpha": 64}
    plan = lab.post("/plan", body)
    strange = plan["candidates"][0]["unusual"]
    fields = ["adapter.alpha", "stages[0].settings.epochs", "stages[0].settings.learning_rate"]
    assert [one["field"] for one in strange] == fields
    assert strange[1]["safe_high"] == 5 and "by heart" in strange[1]["why"]

    launch = {"choices": body, "confirmed": [c["digest"] for c in plan["candidates"]]}
    refused = lab.post("/launches", launch, status=409)
    assert refused["code"] == "training.unusual_value"
    assert "Alpha (`adapter.alpha`) is 64" in refused["detail"]
    lab.post("/launches", launch | {"confirmed_unusual": fields[:2]}, status=409)
    assert lab.get("/runs", line_id=CLAIMS_LINE_ID) == [], "nothing was started"

    [run, _] = lab.post("/launches", launch | {"confirmed_unusual": fields}, status=201)["runs"]
    [entry] = [
        one
        for one in lab.security.audit.search(AuditFilter(object_id=run["id"])).entries
        if one.action == "training.run_started"
    ]
    assert entry.details["unusual_values"] == ", ".join(fields)


def test_a_run_file_and_a_fork_need_it_too(lab: Lab, choices: Make) -> None:
    body = choices(TINY_ID)
    body["stages"][0]["settings"] = {"warmup_ratio": 0.5}
    file = lab.post("/plan", body)["candidates"][0]["run_file"]
    new = {"project_id": CLAIMS_PROJECT_ID, "line_id": CLAIMS_LINE_ID, "run_file": file}
    assert lab.post("/runs/from-file", new, status=409)["code"] == "training.unusual_value"
    field = "stages[0].settings.warmup_ratio"
    run = lab.post("/runs/from-file", new | {"confirmed_unusual": [field]}, status=201)
    lab.wait(run["id"])

    point = lab.get(f"/runs/{run['id']}/checkpoints")["checkpoints"][0]
    epochs = "stages[0].settings.epochs"
    fork = {"stage": 0, "step": point["step"], "changes": {epochs: 30}}
    refused = lab.post(f"/runs/{run['id']}/fork", fork, status=409)
    assert epochs in refused["detail"] and field not in refused["detail"], "only what changes"
    lab.post(f"/runs/{run['id']}/fork", fork | {"confirmed_unusual": [epochs]}, status=201)


@pytest.mark.parametrize(
    ("given", "words"),
    [({"epochs": 0}, "epochs"), ({"learning_rate": 2}, "learning_rate"), ({"rank": 5}, "rank")],
)
def test_an_impossible_value_is_refused(
    lab: Lab, choices: Make, given: dict[str, float], words: str
) -> None:
    body = choices(TINY_ID)
    body["stages"][0]["settings"] = given
    assert words in str(lab.post("/plan", body, status=422))


def test_a_row_cannot_be_longer_than_what_the_model_reads(lab: Lab, choices: Make) -> None:
    most = lab.catalogue.get_model(TINY_ID).context_length.value
    assert most
    body = choices(TINY_ID)
    body["stages"][0]["settings"] = {"max_length": most + 1}
    candidate = lab.post("/plan", body)["candidates"][0]
    assert not candidate["can_start"]
    assert candidate["problems"][0]["code"] == "training.longer_than_the_model"


def test_an_old_run_keeps_the_settings_of_its_time(
    lab: Lab, choices: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = choices(TINY_ID)
    plan = lab.post("/plan", body)
    digest = plan["candidates"][0]["digest"]
    launch = lab.post("/launches", {"choices": body, "confirmed": [digest]}, status=201)
    [run] = launch["runs"]
    before = lab.get(f"/runs/{run['id']}/settings")
    lab.wait(run["id"])

    monkeypatch.setattr("nx_engine.modules.training.rules.ROWS_PER_STEP", 32)  # a later version
    monkeypatch.setattr("nx_engine.modules.training.rules.STEPS_PER_EPOCH", 1)
    assert lab.post("/plan", body)["candidates"][0]["digest"] != digest, "a new run has new ones"
    assert lab.get(f"/runs/{run['id']}/settings") == before
    fork = lab.get(f"/runs/{run['id']}/checkpoints")
    assert fork["stages"][0] == before["parts"][0]["settings"]
