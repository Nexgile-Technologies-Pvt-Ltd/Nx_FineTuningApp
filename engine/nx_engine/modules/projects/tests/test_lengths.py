"""How long the rows of a dataset are, and which would be cut. All rows and models are made up."""

from __future__ import annotations

import json
from collections.abc import Sequence
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.datasets import Datasets, Message, NewRow, RowKind, RowOrigin, Split
from nx_engine.core import jobs, registry
from nx_engine.fakes.catalogue import FakeCatalogue
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.modules.projects import lengths
from nx_engine.modules.projects.chat import ChatTokenizer, Refused, RowLength
from nx_engine.testing import run_job
from tokenizers import Tokenizer, models, pre_tokenizers

URL = "/api/v1/projects/token-lengths"
PROJECT = "01a00000-0000-7000-8000-000000000001"

TEMPLATE = (
    "{% for message in messages %}<|start|> {{ message.role }} {{ message.content }} <|end|>\n"
    "{% endfor %}{% if add_generation_prompt %}<|start|> assistant {% endif %}"
)
"""A row with a question of q words and an answer of a words has q + a + 6 tokens. The answer
starts after q + 5 of them."""


def put_model(folder: Path, template: str | None = TEMPLATE, **config: Any) -> Path:
    """A tokenizer that makes one token of each word."""
    folder.mkdir()
    tokenizer = Tokenizer(models.WordLevel({"[UNK]": 0}, unk_token="[UNK]"))
    tokenizer.add_special_tokens(["<|start|>", "<|end|>"])
    tokenizer.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
    tokenizer.enable_truncation(4)  # Some models ship with it. It must not count here.
    tokenizer.save(str(folder / "tokenizer.json"))
    (folder / "model.safetensors").write_bytes(b"made up")
    config |= {"chat_template": template} if template else {}
    (folder / "tokenizer_config.json").write_text(json.dumps(config), "utf-8")
    return folder


def words(count: int) -> str:
    return " ".join(["word"] * count)


def turns(*counts: int) -> tuple[Message, ...]:
    """Questions and answers in turn, each with this many words."""
    roles = ("user", "assistant")
    return tuple(
        Message(role=roles[at % 2], content=words(count)) for at, count in enumerate(counts)
    )


def chat(*counts: int, split: Split = Split.TRAIN) -> NewRow:
    return NewRow(kind=RowKind.CHAT, messages=turns(*counts), origin=RowOrigin.PERSON, split=split)


@pytest.fixture
def catalogue(workspace: object) -> FakeCatalogue:
    fake = FakeCatalogue()
    registry.current().provide(Catalogue, fake)
    return fake


@pytest.fixture
def datasets(workspace: object) -> FakeDatasets:
    fake = registry.get(Datasets)
    assert isinstance(fake, FakeDatasets)
    return fake


@pytest.fixture
def model_id(catalogue: FakeCatalogue, tmp_path: Path) -> str:
    model = sorted(catalogue.models)[0]
    catalogue.put_local_files(model, put_model(tmp_path / "model"))
    return model


def version_of(datasets: FakeDatasets, rows: Sequence[NewRow]) -> str:
    draft = datasets.create_draft(project_id=PROJECT, name="Sample: claims")
    datasets.add_rows(draft.id, rows)
    return draft.id


def ask(client: TestClient, version_id: str, model_id: str, limit: int = 2048) -> dict[str, Any]:
    question: dict[str, str | int] = {"version_id": version_id, "model_id": model_id}
    answer = client.get(URL, params=question | {"limit_tokens": limit})
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    return found


def count(version_id: str, model_id: str) -> None:
    run_job(lengths.KIND, {"version_id": version_id, "model_id": model_id})


def long(client: TestClient, version_id: str, model_id: str, **more: Any) -> dict[str, Any]:
    params = {"version_id": version_id, "model_id": model_id, **more}
    found: dict[str, Any] = client.get(f"{URL}/rows", params=params).json()
    return found


def test_counts_whole_rows_and_where_the_answers_start(
    client: TestClient, datasets: FakeDatasets, model_id: str
) -> None:
    rows = [
        chat(10, 5),  # 21 tokens, the answer starts after 15
        chat(10, 5, split=Split.VALIDATION),
        chat(20, 50),  # 76 and 25
        chat(100, 3),  # 109 and 105
        chat(500, 500, split=Split.TEST),  # The training never reads it.
    ]
    version_id = version_of(datasets, rows)
    before = ask(client, version_id, model_id)
    assert (before["count"], before["missing"], before["job_id"]) == (None, None, None)
    count(version_id, model_id)
    found = ask(client, version_id, model_id)["count"]
    assert (found["rows_total"], found["rows_counted"], found["step"]) == (4, 4, 1)
    assert (found["longest"], found["is_current"], found["is_exact"]) == (109, True, True)

    def fates(limit: int) -> tuple[int, int, int]:
        count = ask(client, version_id, model_id, limit)["count"]
        for group in count["groups"]:
            assert group["at_most"] <= limit or group["at_least"] > limit
        for fate in ("whole", "answer_cut", "no_answer"):
            assert sum(group["rows"][fate] for group in count["groups"]) == count["rows"][fate]
        rows = count["rows"]
        return rows["whole"], rows["answer_cut"], rows["no_answer"]

    assert fates(109) == (4, 0, 0)
    assert fates(106) == (3, 1, 0)  # One token of the answer is left.
    assert fates(105) == (3, 0, 1)
    assert fates(60) == (2, 1, 1)
    assert fates(15) == (0, 0, 4)


def test_groups_cover_all_rows_and_stay_few(
    client: TestClient, datasets: FakeDatasets, model_id: str
) -> None:
    rows = [chat(10, answer) for answer in range(1, 300)]
    version_id = version_of(datasets, [*rows, chat(10, 9000)])
    count(version_id, model_id)
    for limit in (8, 100, 257, 700, 2048, 1_048_576):
        groups = ask(client, version_id, model_id, limit)["count"]["groups"]
        assert 1 < len(groups) <= 24, limit
        assert groups[0]["at_least"] == 1
        assert groups[-1]["at_most"] >= 9016
        for one, following in pairwise(groups):
            assert following["at_least"] == one["at_most"] + 1
        assert sum(sum(group["rows"].values()) for group in groups) == 300
        # One very long row does not press all others into one group.
        assert limit < 100 or max(sum(group["rows"].values()) for group in groups) < 200


def test_lists_the_long_rows(client: TestClient, datasets: FakeDatasets, model_id: str) -> None:
    version_id = version_of(datasets, [chat(10, answer) for answer in range(1, 131)])
    count(version_id, model_id)
    first = long(client, version_id, model_id, at_least=20, limit=50)
    second = long(client, version_id, model_id, at_least=20, limit=50, cursor=first["next_cursor"])
    third = long(client, version_id, model_id, at_least=20, limit=50, cursor=second["next_cursor"])
    found = [row["tokens"] for page in (first, second, third) for row in page["items"]]
    assert found == list(range(146, 19, -1))
    assert third["next_cursor"] is None
    row = first["items"][0]
    assert (row["position"], row["answer_starts"]) == (129, 15)
    longest = list(datasets.iter_rows(version_id))[-1]
    assert row["row_id"] == longest.row_id
    assert row["row_id"] in row["screen_path"]
    assert "word" not in json.dumps(first)

    between = long(client, version_id, model_id, at_least=20, at_most=22)
    assert [row["tokens"] for row in between["items"]] == [22, 21, 20]
    lost = long(client, version_id, model_id, fate="no_answer", limit_tokens=15, limit=200)
    assert len(lost["items"]) == 130
    assert long(client, version_id, model_id, fate="no_answer", limit_tokens=16)["items"] == []
    cut = long(client, version_id, model_id, fate="answer_cut", limit_tokens=143)
    assert [row["tokens"] for row in cut["items"]] == [146, 145, 144]


def test_another_model_has_a_count_of_its_own(
    client: TestClient,
    datasets: FakeDatasets,
    catalogue: FakeCatalogue,
    model_id: str,
    tmp_path: Path,
) -> None:
    other = sorted(catalogue.models)[1]
    doubled = TEMPLATE.replace("<|end|>", "<|end|> <|end|>")
    catalogue.put_local_files(other, put_model(tmp_path / "other", doubled))
    version_id = version_of(datasets, [chat(10, 5)])
    count(version_id, model_id)
    assert ask(client, version_id, other)["count"] is None
    count(version_id, other)
    assert ask(client, version_id, model_id)["count"]["longest"] == 21
    assert ask(client, version_id, other)["count"]["longest"] == 23


def test_says_when_the_tokenizer_is_not_on_this_computer(
    client: TestClient, datasets: FakeDatasets, catalogue: FakeCatalogue
) -> None:
    version_id = version_of(datasets, [chat(10, 5)])
    model = sorted(catalogue.models)[0]
    missing = ask(client, version_id, model)["missing"]
    assert missing["code"] == "catalogue.model_not_on_this_computer"
    assert "download" in missing["next_step"]
    refused = client.post(URL, json={"version_id": version_id, "model_id": model})
    assert (refused.status_code, refused.json()["code"]) == (409, missing["code"])


def test_a_changed_dataset_or_tokenizer_makes_the_count_old(
    client: TestClient,
    datasets: FakeDatasets,
    catalogue: FakeCatalogue,
    model_id: str,
    tmp_path: Path,
) -> None:
    version_id = version_of(datasets, [chat(10, 5)])
    count(version_id, model_id)
    assert ask(client, version_id, model_id)["count"]["is_current"]
    datasets.add_rows(version_id, [chat(3, 3)])
    assert not ask(client, version_id, model_id)["count"]["is_current"]
    count(version_id, model_id)
    assert ask(client, version_id, model_id)["count"]["is_current"]
    catalogue.put_local_files(model_id, put_model(tmp_path / "newer", TEMPLATE + " "))
    assert not ask(client, version_id, model_id)["count"]["is_current"]


def test_a_large_dataset_is_counted_from_an_even_sample(
    client: TestClient, datasets: FakeDatasets, model_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lengths, "MOST", 10)
    version_id = version_of(datasets, [chat(10, answer) for answer in range(1, 36)])
    count(version_id, model_id)
    found = ask(client, version_id, model_id)["count"]
    assert (found["rows_total"], found["rows_counted"], found["step"]) == (35, 9, 4)
    assert (found["longest"], found["rows"]["whole"]) == (49, 9)


def test_rows_that_the_template_refuses_are_counted_with_the_reason(
    client: TestClient, datasets: FakeDatasets, catalogue: FakeCatalogue, tmp_path: Path
) -> None:
    strict = (
        "{% if messages[0].role != 'user' %}{{ raise_exception('Start with the user') }}{% endif %}"
    )
    model = sorted(catalogue.models)[0]
    catalogue.put_local_files(model, put_model(tmp_path / "strict", strict + TEMPLATE))
    system = Message(role="system", content="Be kind")
    refused = NewRow(kind=RowKind.CHAT, messages=(system, *turns(4, 4)), origin=RowOrigin.IMPORT)
    version_id = version_of(datasets, [chat(1, 1), refused, refused])
    count(version_id, model)
    found = ask(client, version_id, model)["count"]
    assert found["rows_counted"] == 3
    assert found["rows"]["whole"] == 1
    assert [(one["rows"], one["reason"]) for one in found["refused"]] == [
        (2, "The chat template does not accept it: Start with the user")
    ]


def test_a_preference_row_is_as_long_as_its_longer_side(tmp_path: Path) -> None:
    datasets = FakeDatasets()
    row = NewRow(
        kind=RowKind.PREFERENCE,
        messages=turns(10),
        chosen=(Message(role="assistant", content=words(4)),),
        rejected=(Message(role="assistant", content=words(9)),),
        origin=RowOrigin.PERSON,
    )
    version_id = version_of(datasets, [row])
    [(_, length)] = ChatTokenizer(put_model(tmp_path / "m")).measure(datasets.iter_rows(version_id))
    assert length == RowLength(tokens=25, answer_at=15)


def test_an_earlier_answer_counts_only_when_the_training_can_find_it(tmp_path: Path) -> None:
    datasets = FakeDatasets()
    version_id = version_of(datasets, [chat(10, 5, 3, 2)])

    def measure(name: str, template: str) -> RowLength | Refused:
        tokenizer = ChatTokenizer(put_model(tmp_path / name, template))
        return next(iter(tokenizer.measure(datasets.iter_rows(version_id))))[1]

    assert measure("plain", TEMPLATE) == RowLength(tokens=32, answer_at=15)
    # Some models write a mark into the last answer only, as Qwen3 does with its thoughts.
    marked = TEMPLATE.replace(
        "{{ message.content }}",
        "{% if loop.last and message.role == 'assistant' %}<think> {% endif %}{{ message.content }}",
    )
    assert measure("marked", marked) == RowLength(tokens=33, answer_at=29)


@pytest.mark.parametrize(
    "template",
    [
        "{{ messages.__class__.__mro__[1].__subclasses__() }}" + TEMPLATE,
        "{% set _ = messages.append(1) %}" + TEMPLATE,
    ],
)
def test_a_template_cannot_leave_its_sandbox(tmp_path: Path, template: str) -> None:
    datasets = FakeDatasets()
    version_id = version_of(datasets, [chat(1, 1)])
    tokenizer = ChatTokenizer(put_model(tmp_path / "bad", template))
    [(_, length)] = tokenizer.measure(datasets.iter_rows(version_id))
    assert isinstance(length, Refused)


def test_counts_in_a_job_of_its_own(
    client: TestClient, datasets: FakeDatasets, model_id: str
) -> None:
    version_id = version_of(datasets, [chat(10, 5)] * 450)
    question = {"version_id": version_id, "model_id": model_id}
    started = client.post(URL, json=question)
    assert started.status_code == 202
    job_id = started.json()["job_id"]
    again = client.post(URL, json=question).json()["job_id"]
    job = jobs.wait(job_id)
    assert again == job_id
    assert job.state is jobs.JobState.SUCCEEDED, job.reason
    assert job.title == "Count tokens of Sample: claims, version 1"
    found = ask(client, version_id, model_id)
    assert found["count"]["rows"]["whole"] == 450
    assert (found["job_id"], found["failed"]) == (None, None)


def test_says_why_a_count_failed(
    client: TestClient, datasets: FakeDatasets, catalogue: FakeCatalogue, tmp_path: Path
) -> None:
    model = sorted(catalogue.models)[0]
    catalogue.put_local_files(model, put_model(tmp_path / "base", template=None))
    version_id = version_of(datasets, [chat(10, 5)])
    job_id = client.post(URL, json={"version_id": version_id, "model_id": model}).json()["job_id"]
    assert jobs.wait(job_id).state is jobs.JobState.FAILED
    failed = ask(client, version_id, model)["failed"]
    assert failed["code"] == "projects.tokenizer_not_usable"
    assert "no chat template" in failed["detail"]


@pytest.mark.parametrize(
    ("limit", "longest", "usual", "first"),
    [
        (2048, 2944, 2800, 128),
        (600, 2944, 2800, 200),
        (2048, 9120, 2688, 128),
        (997, 2000, 1500, 90),
    ],
)
def test_the_borders_are_easy_to_read(limit: int, longest: int, usual: float, first: int) -> None:
    borders = lengths._borders(limit, longest, usual)
    assert borders[0] == first
    assert limit in borders
    assert borders[-1] >= longest
