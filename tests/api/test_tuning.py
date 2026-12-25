"""Scripts for the tuning jobs of OpenAI, with the official client, against a real engine. The models, the graphics
card and the program that trains are stand-ins, see `live.py`."""

from __future__ import annotations

import io
import json
import os
import secrets
import shutil
import time
from collections.abc import Callable, Iterator
from importlib.metadata import version
from pathlib import Path
from typing import Any, cast

import httpx
import openai
import pytest
from nx_engine.contracts.training import Settings, load_run_file
from nx_engine.fakes.catalogue import LOCKED_TEACHER_ID
from nx_engine.fakes.compute import FakeCompute
from openai import OpenAI

from .conftest import ROOT
from .live import Engine, QuickCompute, door_for_scripts, running
from .test_examples import call, overrule_the_fit_check
from .test_sdk import Script

GUIDE = ROOT / "docs/api/openai.md"
EXAMPLES = ROOT / "docs/api/examples"
NAME = "gpt-4.1-mini-2025-04-14"
"""A name that no model here has."""


@pytest.fixture(scope="module")
def engine(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Engine]:
    with running(tmp_path_factory.mktemp("engine")) as found:
        yield found


@pytest.fixture(scope="module")
def door(engine: Engine) -> Engine:
    return door_for_scripts(engine)


@pytest.fixture
def line(engine: Engine) -> dict[str, Any]:
    """A project and a model line, made by a person."""
    made = {
        "name": f"SAMPLE Claims {secrets.token_hex(3)}",
        "business_unit": "Sample unit",
        "owner_name": "Sample Owner",
    }
    project = call(engine, "POST", "/projects", json=made)["id"]
    body = {
        "name": "Claims",
        "task_description": "Say which kind of cost a claim is",
        "owner_name": "Sample Owner",
    }
    found: dict[str, Any] = call(engine, "POST", f"/projects/{project}/lines", json=body)
    overrule_the_fit_check(engine, found["id"])
    return found


def model_here(engine: Engine, line: dict[str, Any]) -> str:
    query = {"project_id": line["project_id"], "line_id": line["id"]}
    options = call(engine, "GET", "/training/options", params=query)
    return str(options["suggested"][0])


def choose(engine: Engine, line: dict[str, Any], **other: Any) -> dict[str, Any]:
    """What a person does on the page “Tuning jobs”."""
    choices = {
        "names": {NAME: model_here(engine, line)},
        "written_by": "people",
        "licence": "Our own data",
    }
    found: dict[str, Any] = call(
        engine, "PUT", f"/api/lines/{line['id']}/tuning", json=choices | other
    )
    return found


def overview(engine: Engine, line: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = call(engine, "GET", f"/api/lines/{line['id']}/tuning")
    return found


def address(door: Engine, line: dict[str, Any]) -> str:
    return f"{door.url}/api/v1/api/openai/{line['id']}"


@pytest.fixture
def client(door: Engine, line: dict[str, Any]) -> Iterator[OpenAI]:
    with OpenAI(base_url=address(door, line), api_key=door.token, max_retries=0) as found:
        yield found


def rows(count: int = 12, **more: Any) -> io.BytesIO:
    lines = [
        {
            "messages": [
                {"role": "user", "content": f"SAMPLE claim {n}: a train ride. Which kind is it?"},
                {"role": "assistant", "content": "travel"},
            ],
            **more,
        }
        for n in range(count)
    ]
    return io.BytesIO("\n".join(json.dumps(it) for it in lines).encode())


def send(client: OpenAI, content: io.BytesIO | None = None, name: str = "claims.jsonl") -> str:
    return client.files.create(file=(name, content or rows()), purpose="fine-tune").id


def open_gate(engine: Engine, line: dict[str, Any]) -> dict[str, Any]:
    query = {"project_id": line["project_id"], "state": "open"}
    [gate] = until(lambda: call(engine, "GET", "/registry/gates", params=query)["items"])
    return dict(call(engine, "GET", f"/registry/gates/{gate['id']}"))


def decide(engine: Engine, line: dict[str, Any], *, approve: bool, reason: str) -> None:
    gate = open_gate(engine, line)
    body = {"approve": approve, "reason": reason, "seen": gate["seen"]}
    call(engine, "POST", f"/registry/gates/{gate['id']}/decision", json=body)


def until[T](look: Callable[[], T], seconds: float = 60) -> T:
    end = time.monotonic() + seconds
    while not (found := look()):
        assert time.monotonic() < end, "it took too long"
        time.sleep(0.2)
    return found


# --- A script moves over ---


def test_a_script_needs_another_address_and_key_and_a_name_that_a_person_chose(
    engine: Engine, door: Engine, line: dict[str, Any], tmp_path: Path
) -> None:
    folder = Path(shutil.copytree(EXAMPLES, tmp_path / "work"))
    env = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT") if name in os.environ}
    env |= {"OPENAI_BASE_URL": address(door, line), "OPENAI_API_KEY": door.token}
    choose(engine, line)

    command = ["openai_tuning.py", "sample-claims.jsonl", NAME]
    script = Script(command, folder, env | {"PYTHONUNBUFFERED": "1"})
    job_id = script.until(r"JOB_ID (\S+)\n")[1]
    script.until("The job waits for a person")
    decide(engine, line, approve=True, reason="Made-up data for a test")
    assert script.ended() == 0, script.said
    assert "Status: succeeded" in script.said
    assert "training loss=" in script.said

    # What it made is a candidate like any other: nobody has released it.
    version_id = script.until(r"MODEL (\S+)")[1]
    made = call(engine, "GET", f"/registry/versions/{version_id}")
    assert made["status"] == "candidate", made["status"]
    page = overview(engine, line)
    [job] = page["jobs"]
    assert (page["address"], page["is_on"]) == (address(door, line), True)
    assert (job["id"], job["version_id"], job["status"]) == (job_id, version_id, "succeeded")
    assert used(engine, job).epochs == 2


# --- The rules of the app hold ---


def test_a_name_that_nobody_chose_a_model_for_is_refused(
    engine: Engine, client: OpenAI, line: dict[str, Any]
) -> None:
    file = send(client)
    choose(engine, line, names={})
    with pytest.raises(openai.BadRequestError) as refused:
        client.fine_tuning.jobs.create(training_file=file, model=NAME)
    assert (refused.value.param, refused.value.code) == ("model", "model_not_found")
    assert "page “Tuning jobs”" in str(refused.value)

    # The ID of a model of the app needs no such choice. A model that was tuned before is no base.
    client.fine_tuning.jobs.create(training_file=file, model=model_here(engine, line))
    with pytest.raises(openai.BadRequestError, match="begins with a base model"):
        client.fine_tuning.jobs.create(training_file=file, model=f"ft:{NAME}:sample::abc")


def test_nothing_starts_before_somebody_says_where_the_data_comes_from(
    engine: Engine, client: OpenAI, line: dict[str, Any]
) -> None:
    settings = choose(engine, line, written_by=None, licence=" ")
    assert len(settings["missing"]) == 2
    file = send(client)
    with pytest.raises(openai.BadRequestError, match="who wrote the answers in the files and what"):
        client.fine_tuning.jobs.create(training_file=file, model=NAME)
    assert client.fine_tuning.jobs.list().data == []


def test_the_licence_gate_decides_about_answers_of_a_model(
    engine: Engine, client: OpenAI, line: dict[str, Any]
) -> None:
    choose(engine, line, written_by="model", writer_model_id=LOCKED_TEACHER_ID)
    job = client.fine_tuning.jobs.create(training_file=send(client), model=NAME)
    [waiting] = overview(engine, line)["jobs"]
    assert waiting["waits_for"], job
    assert waiting["run_id"] is None


def test_a_person_can_say_no_to_the_data(
    engine: Engine, client: OpenAI, line: dict[str, Any]
) -> None:
    choose(engine, line)
    job = client.fine_tuning.jobs.create(training_file=send(client), model=NAME)
    assert job.status in ("validating_files", "queued")
    decide(engine, line, approve=False, reason="These rows are wrong")
    until(lambda: client.fine_tuning.jobs.retrieve(job.id).status == "failed")
    ended = client.fine_tuning.jobs.retrieve(job.id)
    assert ended.error and ended.error.code == "dataset_refused"
    assert "These rows are wrong" in ended.error.message
    assert ended.finished_at and not ended.fine_tuned_model


def test_a_copy_of_a_test_case_stops_the_job(
    engine: Engine, client: OpenAI, line: dict[str, Any]
) -> None:
    question = "SAMPLE claim 3: a train ride. Which kind is it?"
    case = {"question": question, "reference": "travel"}
    body = {"line_id": line["id"], "name": "SAMPLE test", "cases": [case]}
    call(engine, "POST", "/evaluation/test-sets", json=body)
    choose(engine, line)
    client.fine_tuning.jobs.create(training_file=send(client), model=NAME)
    [job] = until(lambda: [it for it in overview(engine, line)["jobs"] if it["waits_for"]])
    assert "test" in job["waits_for"], job
    assert job["place"] == f"/datasets/versions/{job['dataset_version_id']}"


def test_the_app_goes_on_when_no_script_asks(
    engine: Engine, client: OpenAI, line: dict[str, Any]
) -> None:
    """Many scripts end after they have made the job."""
    choose(engine, line)
    client.fine_tuning.jobs.create(training_file=send(client), model=NAME)
    decide(engine, line, approve=True, reason="Made-up data for a test")
    [job] = until(lambda: [it for it in overview(engine, line)["jobs"] if it["version_id"]])
    assert job["status"] == "succeeded"
    # The person who approved the data, and the script that ordered the run, are two in the log.
    query = {"text": "training.run_started", "limit": 1}
    [entry] = call(engine, "GET", "/security/activity", params=query)["items"]
    assert entry["actor"] == "Local user, with the key “SAMPLE script”"


def test_a_job_waits_for_the_fit_check(engine: Engine, door: Engine, line: dict[str, Any]) -> None:
    body = {"name": "New", "task_description": "x", "owner_name": "Sample Owner"}
    new = call(engine, "POST", f"/projects/{line['project_id']}/lines", json=body)
    choose(engine, new)
    with OpenAI(base_url=address(door, new), api_key=door.token, max_retries=0) as client:
        job = client.fine_tuning.jobs.create(training_file=send(client, rows(5)), model=NAME)
        decide(engine, line, approve=True, reason="Made-up data for a test")
        [waits] = until(
            lambda: [
                it for it in overview(engine, new)["jobs"] if "fit check" in (it["next_step"] or "")
            ]
        )
        assert waits["place"] == f"/fit?project={line['project_id']}&line={new['id']}", waits
        overrule_the_fit_check(engine, new["id"])
        until(lambda: client.fine_tuning.jobs.retrieve(job.id).status == "succeeded")
        # OpenAI wants ten examples at least. Here a small file is allowed.
        points = client.fine_tuning.jobs.checkpoints.list(job.id).data
        assert points and points[0].step_number >= points[-1].step_number
        assert points[0].fine_tuning_job_id == job.id


def test_a_job_can_be_paused_and_go_on(
    engine: Engine, client: OpenAI, line: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The training of these tests ends at once. This one does not end.
    monkeypatch.setattr(QuickCompute, "submit", FakeCompute.submit)
    choose(engine, line)
    job = client.fine_tuning.jobs.create(training_file=send(client), model=NAME)
    with pytest.raises(openai.BadRequestError, match="Only a training that runs"):
        client.fine_tuning.jobs.pause(job.id)
    decide(engine, line, approve=True, reason="Made-up data for a test")

    def status_is(wanted: str) -> None:
        until(lambda: client.fine_tuning.jobs.retrieve(job.id).status == wanted)

    status_is("running")
    client.fine_tuning.jobs.pause(job.id)
    status_is("paused")
    client.fine_tuning.jobs.resume(job.id)
    status_is("running")
    assert client.fine_tuning.jobs.cancel(job.id).status == "cancelled"
    [ended] = overview(engine, line)["jobs"]
    run = call(engine, "GET", f"/training/runs/{ended['run_id']}")
    assert "cancelled" in json.dumps(run)


# --- Settings ---


def used(engine: Engine, job: dict[str, Any]) -> Settings:
    """What the run was started with."""
    answer = httpx.get(  # egress: this computer
        f"{engine.url}/api/v1/training/runs/{job['run_id']}/file",
        headers={"Authorization": f"Bearer {engine.token}"},
    )
    return load_run_file(answer.text).stages[0].settings


def test_the_settings_of_the_script_reach_the_run(
    engine: Engine, client: OpenAI, line: dict[str, Any]
) -> None:
    choose(engine, line)
    ids = [
        client.fine_tuning.jobs.create(
            training_file=send(client),
            validation_file=send(client, rows(3), "check.jsonl"),
            model=NAME,
            seed=7,
            suffix=name,
            metadata={"team": "sample"},
            method=cast(Any, {"type": "supervised", "supervised": {"hyperparameters": hyper}}),
        ).id
        for name, hyper in (
            ("usual", {}),
            ("mine", {"n_epochs": 1, "batch_size": 6, "learning_rate_multiplier": 0.5}),
        )
    ]
    decide(engine, line, approve=True, reason="Made-up data for a test")
    until(lambda: all(it["run_id"] for it in overview(engine, line)["jobs"]))
    by_id = {it["id"]: it for it in overview(engine, line)["jobs"]}
    usual, mine = (used(engine, by_id[it]) for it in ids)
    assert mine.epochs == 1
    assert mine.batch_size * mine.gradient_accumulation == 6
    assert mine.learning_rate == pytest.approx(usual.learning_rate / 2)

    job = client.fine_tuning.jobs.retrieve(ids[1])
    assert (job.seed, job.metadata) == (7, {"team": "sample"})
    assert job.method and job.method.supervised
    assert job.method.supervised.hyperparameters
    assert job.method.supervised.hyperparameters.n_epochs == 1
    assert job.hyperparameters.batch_size == 6
    dataset = call(engine, "GET", f"/datasets/versions/{by_id[ids[1]]['dataset_version_id']}")
    assert dataset["version"]["rows_by_split"] == {"train": 12, "validation": 3}

    # Lists come in pages, and `metadata` finds the jobs of one team.
    assert [it.id for it in client.fine_tuning.jobs.list(limit=1)] == ids[::-1]
    assert not client.fine_tuning.jobs.list(metadata={"team": "other"}).data


def test_pairs_of_a_better_and_a_worse_answer(
    engine: Engine, client: OpenAI, line: dict[str, Any]
) -> None:
    pairs = [
        {
            "input": {"messages": [{"role": "user", "content": f"SAMPLE question {n}"}]},
            "preferred_output": [{"role": "assistant", "content": f"A good answer {n}"}],
            "non_preferred_output": [{"role": "assistant", "content": f"A bad answer {n}"}],
        }
        for n in range(12)
    ]
    file = send(client, io.BytesIO("\n".join(map(json.dumps, pairs)).encode()))
    choose(engine, line)
    with pytest.raises(openai.BadRequestError, match="learns from conversations"):
        client.fine_tuning.jobs.create(training_file=file, model=NAME)
    job = client.fine_tuning.jobs.create(
        training_file=file,
        model=NAME,
        method={"type": "dpo", "dpo": {"hyperparameters": {"beta": 0.2}}},
    )
    decide(engine, line, approve=True, reason="Made-up data for a test")
    [found] = until(lambda: [it for it in overview(engine, line)["jobs"] if it["run_id"]])
    assert found["id"] == job.id
    assert used(engine, found).beta == 0.2


@pytest.mark.parametrize(
    ("more", "param"),
    [
        ({"integrations": [{"type": "wandb", "wandb": {"project": "x"}}]}, "integrations"),
        ({"method": {"type": "reinforcement", "reinforcement": {"grader": {}}}}, "method."),
        ({"method": {"type": "supervised", "dpo": {}}}, "method.dpo"),
        ({"extra_body": {"service_tier": "flex"}}, "service_tier"),
        ({"hyperparameters": {"n_epochs": 0}}, "hyperparameters.n_epochs"),
        ({"hyperparameters": {"n_epochs": "many"}}, "hyperparameters.n_epochs"),
        ({"hyperparameters": {"dropout": 0.1}}, "hyperparameters.dropout"),
        ({"hyperparameters": {}, "method": {"type": "supervised"}}, "hyperparameters"),
        ({"suffix": "x" * 65}, "suffix"),
        ({"seed": -1}, "seed"),
        ({"metadata": {str(n): "x" for n in range(17)}}, "metadata"),
        ({"validation_file": "file-of-nobody"}, "validation_file"),
    ],
)
def test_a_setting_that_the_app_cannot_follow_is_named(
    engine: Engine, client: OpenAI, line: dict[str, Any], more: dict[str, Any], param: str
) -> None:
    choose(engine, line)
    file = send(client)
    with pytest.raises(openai.BadRequestError) as refused:
        client.fine_tuning.jobs.create(training_file=file, model=NAME, **more)
    assert (refused.value.param or "").startswith(param), refused.value
    assert refused.value.code
    assert client.fine_tuning.jobs.list().data == [], "nothing has started"


@pytest.mark.parametrize(
    "other",
    [
        lambda it: it.chat.completions.create(model="x", messages=[]),
        lambda it: it.embeddings.create(model="x", input="x"),
        lambda it: it.models.list(),
        lambda it: it.batches.list(),
        lambda it: it.responses.create(model="x", input="x"),
        lambda it: it.uploads.create(bytes=1, filename="x", mime_type="x", purpose="fine-tune"),
        lambda it: it.files.create(file=rows(), purpose="batch"),
    ],
)
def test_other_calls_say_that_they_are_not_here(
    client: OpenAI, other: Callable[[OpenAI], object]
) -> None:
    with pytest.raises(openai.BadRequestError) as refused:
        other(client)
    assert refused.value.code in ("call_not_supported", "purpose_not_supported")
    assert "openai" in str(refused.value).lower() or "fine-tune" in str(refused.value)
    with pytest.raises(openai.NotFoundError):
        client.fine_tuning.checkpoints.permissions.retrieve("x")


# --- Files ---


@pytest.mark.parametrize(
    ("line_3", "says"),
    [
        ('{"messages": [', "it is not JSON"),
        ("", "it is empty"),
        ('{"prompt": "a", "completion": "b"}', "the format from before chat models"),
        ('{"instruction": "a", "output": "b"}', "it has no `messages`"),
        ('{"messages": [{"role": "user", "content": "a"}]}', "no answer to learn"),
        ('{"messages": [{"role": "boss", "content": "a"}]}', "the role 'boss'"),
        (
            '{"messages": [{"role": "user", "content": [{"type": "image_url"}]}, '
            '{"role": "assistant", "content": "b"}]}',
            "'image_url'",
        ),
    ],
)
def test_a_line_in_another_format_is_named(client: OpenAI, line_3: str, says: str) -> None:
    good = rows(4).getvalue().decode().split("\n")
    good[2] = line_3
    with pytest.raises(openai.BadRequestError) as refused:
        send(client, io.BytesIO("\n".join(good).encode()))
    assert refused.value.param == "file"
    assert "Line 3: " in str(refused.value) and says in str(refused.value), refused.value
    assert client.files.list().data == []


def test_files_are_kept_read_and_deleted(
    engine: Engine, client: OpenAI, line: dict[str, Any]
) -> None:
    content = rows(3)
    file = client.files.create(
        file=("Zähler.jsonl", content),
        purpose="fine-tune",
        expires_after={"anchor": "created_at", "seconds": 7200},
    )
    assert (file.filename, file.bytes, file.status) == (
        "Zähler.jsonl",
        len(content.getvalue()),
        "processed",
    )
    assert file.expires_at == file.created_at + 7200
    assert client.files.wait_for_processing(file.id).id == file.id
    assert client.files.content(file.id).read() == content.getvalue()
    second = send(client)
    assert [it.id for it in client.files.list(limit=1)] == [second, file.id]
    assert [it.id for it in client.files.list(order="asc")] == [file.id, second]

    choose(engine, line)
    job = client.fine_tuning.jobs.create(training_file=second, model=NAME)
    with pytest.raises(openai.ConflictError, match="still needs this file"):
        client.files.delete(second)
    assert client.fine_tuning.jobs.cancel(job.id).status == "cancelled"
    with pytest.raises(openai.BadRequestError, match="has ended already"):
        client.fine_tuning.jobs.cancel(job.id)
    assert client.files.delete(second).deleted
    with pytest.raises(openai.NotFoundError):
        client.files.retrieve(second)


def test_a_file_that_breaks_off_is_not_kept(
    door: Engine, client: OpenAI, line: dict[str, Any]
) -> None:
    mark = "sample-mark"
    body = (
        f'--{mark}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\nfine-tune\r\n'
        f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="a.jsonl"\r\n\r\n'
        + rows(5).getvalue().decode()
    )
    answer = httpx.post(  # egress: this computer
        f"{address(door, line)}/files",
        content=body,
        headers={
            "Authorization": f"Bearer {door.token}",
            "Content-Type": f"multipart/form-data; boundary={mark}",
        },
    )
    assert answer.status_code == 400 and "did not arrive as a whole" in answer.text
    assert client.files.list().data == []


def test_each_model_line_has_its_own_files_and_jobs(
    engine: Engine, door: Engine, client: OpenAI, line: dict[str, Any]
) -> None:
    file = send(client)
    body = {"name": "Other", "task_description": "x", "owner_name": "Sample Owner"}
    path = f"/projects/{line['project_id']}/lines"
    other = call(engine, "POST", path, json=body)
    with OpenAI(base_url=address(door, other), api_key=door.token, max_retries=0) as theirs:
        assert theirs.files.list().data == []
        with pytest.raises(openai.NotFoundError):
            theirs.files.content(file)
    nowhere = address(door, {"id": "01900000-0000-7000-8000-00000000dead"})
    with (
        OpenAI(base_url=nowhere, api_key=door.token, max_retries=0) as lost,
        pytest.raises(openai.NotFoundError) as refused,
    ):
        lost.fine_tuning.jobs.create(training_file=file, model=NAME)
    assert refused.value.code and "model line" in str(refused.value)


def test_a_wrong_key_is_said_by_the_client(door: Engine, line: dict[str, Any]) -> None:
    with (
        OpenAI(base_url=address(door, line), api_key="sk-of-nobody", max_retries=0) as wrong,
        pytest.raises(openai.AuthenticationError),
    ):
        wrong.files.list()


def test_the_guide_names_the_version_that_was_tested() -> None:
    text = GUIDE.read_text("utf-8")
    assert f"`openai` {version('openai')}" in text
