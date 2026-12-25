"""The run file `nx.run/v1` (TRN-8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from nx_engine.contracts import training as contract
from nx_engine.contracts.training import (
    Method,
    RunFileError,
    RunSpec,
    dump_run_file,
    load_run_file,
    parse_run_spec,
    run_file_schema,
)
from nx_engine.fakes.training import sample_spec

SCHEMA_FILE = Path(__file__).parents[1] / "schema" / "nx.run.v1.schema.json"


def choices() -> dict[str, object]:
    """What a screen sends: only the fields that somebody chose."""
    return {
        "schema": "nx.run/v1",
        "name": "Schäden 2026, first try",
        "base_model": {"id": "sample/model", "commit": "a" * 40},
        "stages": [
            {
                "method": "sft",
                "dataset": {"version_id": "v1", "digest": "sha256:" + "0" * 64},
                "settings": {"epochs": 3, "learning_rate": 0.0002},
            }
        ],
        "target": {"kind": "local_nvidia"},
    }


SCORES: dict[str, object] = {"model": {"id": "sample/teacher", "commit": "b" * 40}}


def problems(data: object) -> dict[str, str]:
    with pytest.raises(RunFileError) as caught:
        parse_run_spec(data)
    return {problem.field: problem.problem for problem in caught.value.problems}


def test_the_screen_and_the_api_give_identical_files() -> None:
    # JavaScript sends 3 where Python sends 3.0, and the fields come in any order.
    from_screen = json.loads(json.dumps(choices()))
    from_api = dict(reversed(choices().items()))
    from_api["stages"][0]["settings"] = {"learning_rate": 2e-4, "epochs": 3.0}  # type: ignore[index]

    first, second = parse_run_spec(from_screen), parse_run_spec(from_api)

    assert dump_run_file(first).encode() == dump_run_file(second).encode()
    assert first.digest == second.digest


def test_a_file_survives_the_round_trip_byte_for_byte() -> None:
    for spec in (parse_run_spec(choices()), sample_spec(preferences=True)):
        text = dump_run_file(spec)
        assert load_run_file(text) == spec
        assert dump_run_file(load_run_file(text)) == text


def test_the_file_holds_every_setting_and_not_only_the_chosen_ones() -> None:
    # Otherwise a later change of a default would change an old run.
    written = yaml.safe_load(dump_run_file(parse_run_spec(choices())))
    # `script` is written only for a custom script (TRN-16), so older files keep their digest.
    assert set(written) == {"schema", *(set(RunSpec.model_fields) - {"schema_", "script"})}
    assert set(written["stages"][0]["settings"]) == set(contract.Settings.model_fields)


def test_a_custom_script_is_kept_in_the_file_and_changes_the_digest() -> None:
    plain = parse_run_spec(choices())
    data = choices()
    data["script"] = {"name": "Sample trainer", "digest": "sha256:" + "a" * 64, "gpus": 2}
    custom = parse_run_spec(data)
    assert custom.script is not None and custom.script.gpus == 2
    assert load_run_file(dump_run_file(custom)).script == custom.script
    assert custom.digest != plain.digest
    assert "script" not in yaml.safe_load(dump_run_file(plain))


def test_a_script_may_not_ask_for_more_than_eight_gpus() -> None:
    data = choices()
    data["script"] = {"name": "Big", "digest": "sha256:" + "a" * 64, "gpus": 9}
    assert set(problems(data)) == {"script.gpus"}


def test_layout_and_comments_do_not_change_the_digest() -> None:
    spec = sample_spec()
    text = dump_run_file(spec)
    edited = "\ufeff# my notes\n" + text.replace("\n", "\r\n")
    assert load_run_file(edited.encode()).digest == spec.digest


def test_numbers_written_without_a_point_are_read_as_numbers() -> None:
    # YAML 1.1 reads `1e-5` as text.
    text = dump_run_file(sample_spec()).replace("learning_rate: 0.0002", "learning_rate: 1e-5")
    assert load_run_file(text).stages[0].settings.learning_rate == 1e-5


def test_an_unknown_field_is_refused_with_its_name() -> None:
    data = choices()
    data["stages"][0]["settings"]["epoch"] = 3  # type: ignore[index]
    assert problems(data) == {"stages[0].settings.epoch": "is not a known field"}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("epochs", 0),
        ("epochs", True),
        ("epochs", float("nan")),
        ("learning_rate", -1),
        ("learning_rate", "fast"),
        ("batch_size", 2.5),
        ("batch_size", "2"),
        ("scheduler", "zigzag"),
        ("gradient_checkpointing", "yes"),
    ],
)
def test_a_wrong_value_is_refused_with_the_name_of_the_field(field: str, value: object) -> None:
    data = choices()
    data["stages"][0]["settings"] = {field: value}  # type: ignore[index]
    assert list(problems(data)) == [f"stages[0].settings.{field}"]


def test_all_wrong_fields_are_named_at_once() -> None:
    data = choices()
    data["seed"] = -1
    data["precision"] = {"weights_bits": 2}
    del data["target"]
    assert set(problems(data)) == {"seed", "precision.weights_bits", "target"}


def test_a_branch_name_is_not_a_commit() -> None:
    data = choices()
    data["base_model"] = {"id": "sample/model", "commit": "main"}
    assert "not a branch" in problems(data)["base_model.commit"]


def test_a_digest_has_one_spelling() -> None:
    # `datasets` writes the bare digits.
    data = choices()
    data["stages"][0]["dataset"] = {"version_id": "v1", "digest": "0" * 64}  # type: ignore[index]
    assert parse_run_spec(data) == parse_run_spec(choices())


def test_beta_belongs_to_preference_tuning_only() -> None:
    data = choices()
    data["stages"][0]["settings"] = {"beta": 0.1}  # type: ignore[index]
    assert "no meaning" in problems(data)["stages[0]"]
    data["stages"][0] = {**data["stages"][0], "method": Method.DPO.value, "settings": {}}  # type: ignore[index]
    assert "is needed" in problems(data)["stages[0]"]


GRADER = {"test_set_id": "sample-graders", "test_set_version": 2, "test_id": "sample-test"}


def with_stage(method: str, settings: dict[str, object], **others: object) -> dict[str, object]:
    data = choices() | others
    stage = {**data["stages"][0], "method": method, "settings": settings}  # type: ignore[index]
    if method == "grpo":
        stage |= {"grader": GRADER, "reinforcement": {}}
    data["stages"] = [stage]
    return data


def test_every_method_has_a_run_file_that_can_be_read_again() -> None:
    for method in Method:
        settings: dict[str, object] = {"beta": 0.1, "batch_size": 4} if method.compares else {}
        data = with_stage(method.value, settings)
        if method is Method.DISTIL_ON_POLICY:
            data["stages"][0]["teacher"] = SCORES  # type: ignore[index]
        spec = parse_run_spec(data)
        assert load_run_file(dump_run_file(spec)) == spec


def test_a_teacher_belongs_to_on_policy_distillation() -> None:
    data = with_stage("distil_on_policy", {"max_length": 1024})
    assert "teacher is needed" in problems(data)["stages[0]"]
    data["stages"][0]["teacher"] = SCORES  # type: ignore[index]
    spec = parse_run_spec(data)
    teacher = spec.stages[0].teacher
    assert teacher is not None and spec.teachers == (teacher.model,)
    assert (teacher.divergence.value, teacher.temperature, teacher.longest_answer) == (
        "reverse_kl",
        1.0,
        512,
    )
    data["stages"][0]["teacher"] = SCORES | {"longest_answer": 1024}  # type: ignore[index]
    assert "the question needs room" in problems(data)["stages[0]"]
    data["stages"][0]["teacher"] = SCORES | {"model": {"id": "/home/x", "commit": "b" * 40}}  # type: ignore[index]
    assert problems(data), "a place on this computer is no model"
    scripted = with_stage("distil_on_policy", {"max_length": 1024})
    scripted["stages"][0]["teacher"] = SCORES  # type: ignore[index]
    scripted["script"] = {"name": "Sample", "digest": "sha256:" + "a" * 64}
    assert "a script gets no teacher" in " ".join(problems(scripted).values())
    learns = with_stage("sft", {})
    learns["stages"][0]["teacher"] = SCORES  # type: ignore[index]
    assert "teacher" in problems(learns)["stages[0]"]


def test_older_run_files_keep_their_digest() -> None:
    """The field for a teacher is not written into a file that has none."""
    assert "teacher" not in dump_run_file(parse_run_spec(choices()))


def test_kto_needs_two_rows_in_a_batch() -> None:
    found = problems(with_stage("kto", {"beta": 0.1, "batch_size": 1}))
    assert "at least 2" in found["stages[0]"]


def test_what_a_whole_model_cannot_do_is_refused() -> None:
    whole = {"adapter": {"type": "none"}, "precision": {"weights_bits": 16}}
    good = parse_run_spec(with_stage("orpo", {"beta": 0.1}, **whole))
    assert good.tuning_name == "Full tuning"
    cases: list[tuple[dict[str, object], str]] = [
        (with_stage("sft", {}, adapter={"type": "none"}, precision={"weights_bits": 4}), "16"),
        (with_stage("dpo", {"beta": 0.1}, **whole), "frozen copy"),
        (with_stage("kto", {"beta": 0.1}, **whole), "frozen copy"),
        (
            with_stage(
                "sft",
                {},
                start_from={"run_id": "r", "adapter_digest": "sha256:" + "0" * 64},
                **whole,
            ),
            "start_from",
        ),
    ]
    for data, word in cases:
        assert word in " ".join(problems(data).values())


@pytest.mark.parametrize(
    ("kind", "bits", "name"),
    [("lora", 16, "LoRA"), ("lora", 4, "QLoRA"), ("dora", 16, "DoRA"), ("dora", 8, "QDoRA")],
)
def test_the_name_of_what_is_trained(kind: str, bits: int, name: str) -> None:
    data = choices() | {"adapter": {"type": kind}, "precision": {"weights_bits": bits}}
    assert parse_run_spec(data).tuning_name == name


# Corner case: the file comes from an older version


def test_an_older_file_is_upgraded(monkeypatch: pytest.MonkeyPatch) -> None:
    # There is no older version yet, so the test brings its own.
    def from_v0(data: dict[str, object]) -> dict[str, object]:
        return {**data, "schema": "nx.run/v1", "name": data["name"]}

    monkeypatch.setitem(contract._UPGRADES, "nx.run/v0", from_v0)
    old = choices() | {"schema": "nx.run/v0"}
    assert parse_run_spec(old) == parse_run_spec(choices())


@pytest.mark.parametrize("schema", ["nx.run/v2", "nx.run/v0", None, 1])
def test_an_unknown_version_is_refused_with_a_reason(schema: object) -> None:
    data = choices()
    if schema is None:
        del data["schema"]
    else:
        data["schema"] = schema
    with pytest.raises(RunFileError) as caught:
        parse_run_spec(data)
    assert caught.value.problems[0].field == "schema"
    assert "nx.run/v1" in caught.value.detail


# Corner case: the file contains a path or a secret


@pytest.mark.parametrize(
    "path",
    ["/home/anna/model", "C:\\models\\a", "D:/models", "\\\\server\\share", "~/model", "../model"],
)
def test_a_path_on_one_computer_is_refused(path: str) -> None:
    data = choices()
    data["name"] = path
    assert "path on one computer" in problems(data)[""]
    data = choices()
    data["base_model"] = {"id": path, "commit": "a" * 40}
    assert "base_model.id" in problems(data)


SECRETS = [  # Made up. None of them ever worked.
    "hf_" + "a1B2" * 8,
    "sk-" + "a1B2" * 8,
    "AKIA" + "A1B2" * 4,
    "ghp_" + "a1B2" * 9,
    "https://anna:" + "pass@example.com/model",
    "-----BEGIN RSA PRIVATE KEY-----",
]


@pytest.mark.parametrize("secret", SECRETS)
def test_a_secret_is_refused_and_not_repeated(secret: str) -> None:
    data = choices()
    data["name"] = f"run {secret}"
    with pytest.raises(RunFileError) as in_field:
        parse_run_spec(data)
    # A comment is part of the file too, although YAML drops it.
    with pytest.raises(RunFileError) as in_comment:
        load_run_file(f"# {secret}\n" + dump_run_file(sample_spec()))
    assert in_comment.value.code == "training.run_file_secret"
    for error in (in_field.value, in_comment.value):
        assert "password or a key" in error.detail
        assert secret not in str(error)


# Files that are not run files at all


@pytest.mark.parametrize(
    "text",
    [
        "",
        "just text",
        "- a\n- b\n",
        "name: [unclosed",
        "name: a\nname: b\n",
        "a: &x [1]\nb: *x\n",
        "!!python/object/apply:os.system ['true']",
        "a: " + "[" * 5000,
        "x: 2026-99-99",
    ],
)
def test_anything_else_is_refused_without_a_crash(text: str) -> None:
    with pytest.raises(RunFileError):
        load_run_file(text)


def test_bytes_that_are_not_text_and_huge_files_are_refused(tmp_path: Path) -> None:
    file = tmp_path / "run.yaml"
    file.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(RunFileError, match="UTF-8"):
        load_run_file(file)
    file.write_bytes(b"#" * (contract.MAX_RUN_FILE_BYTES + 1))
    with pytest.raises(RunFileError, match="too large"):
        load_run_file(file)


def test_the_published_schema_is_up_to_date() -> None:
    """After a change: python -m nx_engine.modules.training.schema"""
    assert json.loads(SCHEMA_FILE.read_text(encoding="utf-8")) == run_file_schema()


# A run file of a distillation (#14, dev12)

TEACHER = {"teacher": {"model_id": "sample/teacher"}, "prompts": {"count": 3}}


def test_a_file_that_waits_for_a_teacher_says_where_to_open_it() -> None:
    data = choices() | {"distillation": TEACHER}
    data["stages"] = [{"method": "sft", "settings": {"epochs": 3}}]
    with pytest.raises(RunFileError) as caught:
        parse_run_spec(data)
    assert caught.value.code == "training.run_file_waits_for_a_teacher"
    assert "Distillation" in (caught.value.next_step or "")
    assert "stages[0].dataset" in [problem.field for problem in caught.value.problems]
    # Without a teacher the same file is only missing its dataset.
    del data["distillation"]
    assert problems(data) == {"stages[0].dataset": "is missing"}


# The cluster of the team server (#141, dev223)


def test_a_run_in_the_cluster_names_it_with_its_id() -> None:
    data = choices() | {"target": {"kind": "cluster", "id": "cluster"}}
    spec = parse_run_spec(data)
    assert spec.target.kind is contract.TargetKind.CLUSTER
    assert "kind: cluster" in dump_run_file(spec)
    assert set(problems(choices() | {"target": {"kind": "cluster"}})) == {"target"}


def test_a_run_in_the_cluster_is_paid_like_one_on_a_gpu_server() -> None:
    from types import SimpleNamespace
    from typing import Any, cast

    from ..money import ledger_item

    row = cast(Any, SimpleNamespace(target_id="cluster"))
    for kind in ("cluster", "ssh"):
        spec = parse_run_spec(choices() | {"target": {"kind": kind, "id": "cluster"}})
        assert ledger_item(row, spec, None)[1] == "own_gpu:cluster"
    from nx_engine.contracts.cost import THIS_COMPUTER

    on_a_laptop = cast(Any, SimpleNamespace(target_id="the-saved-server"))
    assert ledger_item(on_a_laptop, parse_run_spec(choices()), None)[1] == THIS_COMPUTER


# Reinforcement tuning (#130)


def test_reinforcement_names_its_graders_and_keeps_them_in_the_digest() -> None:
    spec = parse_run_spec(with_stage("grpo", {}))
    stage = spec.stages[0]
    assert stage.grader is not None and stage.grader.test_id == "sample-test"
    assert stage.reinforcement is not None and stage.reinforcement.answers_per_question == 8
    text = dump_run_file(spec)
    assert "test_set_version: 2" in text and "max_answer_tokens: 512" in text
    assert "grader" not in dump_run_file(parse_run_spec(choices())), "old files keep their digest"


def test_only_reinforcement_may_have_graders() -> None:
    no_grader = with_stage("grpo", {})
    del no_grader["stages"][0]["grader"]  # type: ignore[index]
    del no_grader["stages"][0]["reinforcement"]  # type: ignore[index]
    # It can be written before the graders are tested. The engine refuses to start it.
    (stage,) = parse_run_spec(no_grader).stages
    assert stage.grader is None and stage.reinforcement_settings is not None
    sft = with_stage("sft", {})
    sft["stages"][0]["grader"] = GRADER  # type: ignore[index]
    assert "only for the method 'grpo'" in problems(sft)["stages[0]"]


# Tool-using agents (#131)

TOOLS = {"tool_set_id": "sample-tools", "digest": "sha256:" + "2" * 64}


def test_an_agent_names_its_simulated_tools_and_a_turn_limit() -> None:
    data = with_stage("grpo", {})
    data["stages"][0]["tools"] = TOOLS  # type: ignore[index]
    spec = parse_run_spec(data)
    tools = spec.stages[0].tools
    assert tools is not None and tools.max_turns == 6
    assert load_run_file(dump_run_file(spec)) == spec
    assert "tools" not in dump_run_file(parse_run_spec(choices())), "old files keep their digest"
    data["stages"][0]["tools"] = TOOLS | {"max_turns": 0}  # type: ignore[index]
    assert "greater than or equal to 1" in problems(data)["stages[0].tools.max_turns"]


def test_only_reinforcement_may_have_tools() -> None:
    sft = with_stage("sft", {})
    sft["stages"][0]["tools"] = TOOLS  # type: ignore[index]
    assert "tools is only for the method 'grpo'" in problems(sft)["stages[0]"]


def test_the_answers_to_one_question_fit_into_one_step() -> None:
    data = with_stage("grpo", {"batch_size": 2, "gradient_accumulation": 3})
    assert "multiple of reinforcement.answers_per_question (8)" in problems(data)["stages[0]"]
