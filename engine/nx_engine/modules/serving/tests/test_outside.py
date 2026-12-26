"""Copies of released versions at other places: who may send what, what is written down, the way
to them through the door, and removing them. The place is made up and lies in the memory. The
real ones are in `test_outside_aws.py` and `test_outside_cluster.py`."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from nx_engine.contracts.catalogue import LicenceClass
from nx_engine.contracts.pricing import GpuPrice, Money, PurchasePath
from nx_engine.contracts.projects import LineAction
from nx_engine.contracts.registry import FileRole, Version, VersionStatus
from nx_engine.contracts.security import AuditResult, OutsideRegionError
from nx_engine.contracts.serving import (
    OUTSIDE_CHANGED_TOPIC,
    EndpointState,
    Engine,
    OutsideCopy,
    PlaceKind,
    RequestOutcome,
    RequestRecord,
)
from nx_engine.core.db import Database
from nx_engine.fakes.catalogue import make_licence, make_model
from nx_engine.fakes.registry import SAMPLE_LINE_ID as LINE
from nx_engine.fakes.registry import sample_build, sample_new_version
from nx_engine.modules.serving.figures import HERE
from nx_engine.modules.serving.outside.base import (
    Answer,
    Cancelled,
    Copy,
    PackageFile,
    PlaceError,
    PlaceUnreachableError,
    Question,
    RefusedThereError,
    Sent,
    SentFile,
    StoppedError,
    Target,
    WholeAnswer,
    digest_of,
)
from nx_engine.modules.serving.outside.places import UNIT, Place
from nx_engine.modules.serving.outside.service import (
    CopyNotFoundError,
    CopyUsedError,
    CostUnknownError,
    OutsideState,
    What,
)
from nx_engine.modules.serving.outside.settings import (
    BedrockSettings,
    KubernetesSettings,
    PlaceSettings,
    SageMakerSettings,
)

from .support import BASE, CONFIG, LORA, eventually, weights
from .test_guardrails import rule, settings
from .test_lines import Town

ROLE = "arn:aws:iam::000000000000:role/made-up"
KEY = "AKIAMADEUPMADEUP"
CLUSTER = KubernetesSettings(
    api="https://cluster.example:6443", namespace="models", region="eu-central-1", gpu_name="L4"
)
SAGEMAKER = SageMakerSettings(
    region="eu-central-1", bucket="made-up", service_role=ROLE, key_id=KEY
)
BEDROCK = BedrockSettings(region="eu-central-1", bucket="made-up", service_role=ROLE, key_id=KEY)
MODEL = CONFIG | {"architectures": ["LlamaForCausalLM"], "transformers_version": "4.51.0"}
TOKENIZER = {"tokenizer_class": "PreTrainedTokenizerFast", "chat_template": "made up"}


class Abroad:
    """A place in the memory. It counts what somebody does there."""

    def __init__(self) -> None:
        self.files: dict[str, dict[str, bytes]] = {}
        """Of each copy, by its name there."""
        self.servers: set[str] = set()
        self.missing: list[str] = []
        self.keeps: list[str] = []
        """What cannot be removed there."""
        self.is_away = False
        self.says: Callable[[Question], bytes | Exception] = lambda question: _answer("Hello")
        self.asked: list[Question] = []
        self.sent = 0
        self.gate = threading.Event()
        self.gate.set()
        """Sending waits for it, after the first file."""

    def open(self, place: Place) -> Target:
        return _Visit(self, place)


def _answer(text: str, chance: float | None = -0.5) -> bytes:
    words = {"content": [{"token": text, "logprob": chance}]}
    message = {"role": "assistant", "content": text}
    return json.dumps({"choices": [{"message": message, "logprobs": words}]}).encode()


class _Visit:
    def __init__(self, place: Abroad, settings: Place) -> None:
        self._there = place
        self._kind = settings.kind

    def _knock(self) -> None:
        if self._there.is_away:
            raise PlaceUnreachableError("The made-up place does not answer.")

    def missing_rights(self) -> Sequence[str]:
        self._knock()
        return self._there.missing

    def send(
        self, copy: Copy, files: Sequence[PackageFile], sent: Sent, is_cancelled: Cancelled
    ) -> None:
        self._knock()
        folder = self._there.files.setdefault(copy.name, {})
        for file in files:
            if file.name not in copy.files:
                folder[file.name] = b"".join(file.blocks(1000, is_cancelled))
                copy.files[file.name] = SentFile(name=file.name, sha256=file.sha256, size=file.size)
                copy.save()
                self._there.sent += 1  # Last, because a test closes the app when it sees this.
            sent(file.size)
            while not self._there.gate.wait(0.01):
                if is_cancelled():
                    raise StoppedError

    def start(self, copy: Copy, is_cancelled: Cancelled) -> None:
        self._knock()
        copy.things[self._server] = copy.name
        copy.save()
        self._there.servers.add(copy.name)

    @property
    def _server(self) -> str:
        return {
            PlaceKind.KUBERNETES: "deployment",
            PlaceKind.SAGEMAKER: "endpoint",
            PlaceKind.BEDROCK: "imported model",
        }[self._kind]

    @contextmanager
    def ask(self, copy: Copy, question: Question) -> Generator[Answer]:
        self._knock()
        assert copy.name in self._there.servers
        self._there.asked.append(question)
        said = self._there.says(question)
        if isinstance(said, Exception):
            raise said
        kind = "text/event-stream" if question.in_pieces else "application/json"
        yield WholeAnswer(status=200, data=said, kind=kind)

    def differences(self, copy: Copy, is_cancelled: Cancelled) -> Sequence[str]:
        self._knock()
        folder = self._there.files[copy.name]
        return [
            f"“{file.name}” was changed."
            for file in copy.files.values()
            if hashlib.sha256(folder[file.name]).hexdigest() != file.sha256
        ]

    def remove(self, copy: Copy) -> Sequence[str]:
        self._knock()
        if self._there.keeps:
            return self._there.keeps
        self._there.files.pop(copy.name, None)
        self._there.servers.discard(copy.name)
        copy.files.clear()
        copy.things.clear()
        copy.save()
        return []

    def close(self) -> None:
        """Nothing is open."""


class Port(Town):
    """A town with a way to other places."""

    def __init__(self, database: Database, folder: Path) -> None:
        self.abroad = Abroad()
        self.database = database
        self.follows: list[tuple[str, What]] = []
        super().__init__(database, folder)
        base = self.folder / "base"
        (base / "config.json").write_text(json.dumps(MODEL))
        (base / "tokenizer_config.json").write_text(json.dumps(TOKENIZER))
        self.catalogue.put_local_files(BASE, base)
        self.cluster = self.place(CLUSTER)

    def place(self, settings: PlaceSettings, name: str = "Our cluster") -> Place:
        return self.outside.places.save(name, settings, "made-up-secret")

    def open_target(self, place: Place) -> Target:
        return self.abroad.open(place)

    def submit_outside(self, row: Any, project_id: str, what: What, title: str) -> str:
        """Instead of a job. Its work begins as soon as the row is saved."""
        self.follows.append((title, what))
        self.database.after_commit(lambda: self.outside.begin(row.id, what))
        return f"job {len(self.follows)}"

    def whole(self, says: str = "I am whole", **config: Any) -> Version:
        """A released version with all its weights."""
        files = (
            self.file("model.safetensors", weights(says), FileRole.WEIGHTS),
            self.file("config.json", json.dumps(MODEL | config).encode(), FileRole.CONFIG),
            self.file("tokenizer.json", b"{}", FileRole.TOKENIZER),
            self.file("tokenizer_config.json", json.dumps(TOKENIZER).encode(), FileRole.TOKENIZER),
        )
        version = self.add(says, replace(sample_new_version(says), files=files))
        self.registry.allow(version.id)
        return version

    def sent(self, version: Version, place: Place | None = None) -> str:
        """Send it, and wait until it answers there."""
        place = place or self.cluster
        copy_id = self.outside.send(version.id, place.id, cost_is_fine=True)
        self.wait(copy_id, OutsideState.READY)
        return copy_id

    def wait(self, copy_id: str, state: OutsideState) -> Any:
        eventually(lambda: self.outside.row(copy_id).state == state)
        eventually(lambda: self.is_quiet(copy_id))
        return self.outside.row(copy_id)

    def is_quiet(self, copy_id: str) -> bool:
        working = self.outside.look_at(copy_id)
        return working is None or working.is_over

    def after(self, copy_id: str) -> Any:
        eventually(lambda: self.is_quiet(copy_id))
        return self.outside.row(copy_id)

    def copy(self) -> OutsideCopy:
        [found] = self.serving.outside_copies(line_id=LINE)
        return found

    def ask_there(self, text: str = "Hello", **more: Any) -> httpx.Response:
        """As the router asks: at the address of the copy."""
        endpoint = self.copy().endpoint
        return self.http.post(
            f"{endpoint.base_url}/chat/completions",
            json={"messages": [{"role": "user", "content": text}], **more},
            headers={"Authorization": f"Bearer {endpoint.api_key}"},
        )

    def recorded(self, action: str) -> list[Any]:
        return [it for it in self.security.audit.entries if it.action == action]


@pytest.fixture
def port(workspace: Database, tmp_path: Path) -> Iterator[Port]:
    made = Port(workspace, tmp_path)
    yield made
    made.abroad.gate.set()
    made.outside.close()
    made.serving.lines.close()
    made.close()


# --- the acceptance criteria ---


def test_only_approved_versions_can_be_sent(port: Port) -> None:
    version = port.adapter("I am not released")
    forecast = port.outside.look(version.id, port.cluster.id)
    assert not forecast.is_possible
    with pytest.raises(RefusedThereError) as refused:
        port.outside.send(version.id, port.cluster.id, cost_is_fine=True)
    assert "has no release" in refused.value.detail or "not" in refused.value.detail
    assert port.outside.rows() == []
    assert port.abroad.sent == 0

    port.registry.allow(version.id)
    assert port.outside.look(version.id, port.cluster.id).is_possible
    port.sent(version)


def test_a_release_that_ends_before_the_job_begins_counts(port: Port) -> None:
    version = port.released("Hello")
    port.submit_outside = lambda *_: "a job that waits"  # type: ignore[method-assign]
    port.serving = port.open()
    copy_id = port.outside.send(version.id, port.cluster.id, cost_is_fine=True)
    port.registry.disallow(version.id, "The test set changed.")
    port.outside.begin(copy_id, What.SEND)
    row = port.wait(copy_id, OutsideState.FAILED)
    assert row.reason == "The test set changed."
    assert port.abroad.sent == 0


def test_digest_and_version_are_recorded_for_each_target(port: Port) -> None:
    version = port.released("Hello")
    copy_id = port.sent(version)
    row = port.outside.row(copy_id)
    folder = port.abroad.files[row.name]
    # Everybody can calculate it again, from the files that lie there.
    lines = sorted((name, hashlib.sha256(data).hexdigest()) for name, data in folder.items())
    text = "".join(f"{digest}  {name}\n" for name, digest in lines)
    assert row.digest == hashlib.sha256(text.encode()).hexdigest()
    assert {it["name"] for it in row.files} == {
        "config.json",
        "model.safetensors",
        "tokenizer.json",
        "tokenizer_config.json",
        "nx-adapter/adapter_config.json",
        "nx-adapter/adapter_model.safetensors",
    }
    begun, done = port.recorded("serving.outside_sent")
    assert (begun.result, done.result) == (AuditResult.STARTED, AuditResult.SUCCEEDED)
    assert done.details["version_id"] == version.id
    assert done.details["digest"] == row.digest
    assert done.details["place_name"] == "Our cluster"
    assert done.details["region"] == "eu-central-1"

    other = port.place(SAGEMAKER, "Our account")
    second = port.outside.row(port.sent(version, other))
    assert (second.place_name, second.digest) == ("Our account", row.digest)


def test_removing_a_copy_removes_the_files_there(port: Port) -> None:
    copy_id = port.sent(port.released("Hello"))
    endpoint = port.copy().endpoint
    port.outside.remove(copy_id)
    row = port.wait(copy_id, OutsideState.REMOVED)
    assert port.abroad.files == {} and port.abroad.servers == set()
    assert (row.left, row.files, row.things) == ([], [], {})
    assert row.digest and row.removed_at
    assert port.serving.outside_copies() == []
    late = port.http.post(
        f"{endpoint.base_url}/chat/completions",
        json={"messages": []},
        headers={"Authorization": f"Bearer {endpoint.api_key}"},
    )
    assert late.status_code == 503
    assert port.recorded("serving.outside_removed")[-1].result is AuditResult.SUCCEEDED
    with pytest.raises(PlaceError, match="removed already"):
        port.outside.remove(copy_id)


def test_it_says_what_is_left_and_can_try_again(port: Port) -> None:
    copy_id = port.sent(port.released("Hello"))
    port.abroad.keeps = ["The file s3://made-up/x (AccessDenied)."]
    port.outside.remove(copy_id)
    row = port.wait(copy_id, OutsideState.LEFT)
    assert row.left == port.abroad.keeps
    assert row.removed_at is None  # So the line cannot be deleted, and the cost still counts.
    assert port.serving.outside_copies() == []

    port.abroad.keeps = []
    port.outside.remove(copy_id)
    assert port.wait(copy_id, OutsideState.REMOVED).left == []


def test_a_person_can_say_that_they_look_after_the_rest(port: Port) -> None:
    copy_id = port.sent(port.released("Hello"))
    with pytest.raises(PlaceError, match="can be removed by the app"):
        port.outside.dismiss(copy_id)
    port.abroad.keeps = ["The file s3://made-up/x (AccessDenied)."]
    port.outside.remove(copy_id)
    port.wait(copy_id, OutsideState.LEFT)
    row = port.outside.dismiss(copy_id)
    assert (row.state, row.left) == (OutsideState.REMOVED, port.abroad.keeps)
    assert port.recorded("serving.outside_removed")[-1].details["by_hand"] is True


# --- the corner cases ---


def test_a_model_that_the_target_does_not_take_is_refused_with_its_rule(port: Port) -> None:
    version = port.whole(architectures=["SampleMadeUpForCausalLM"])
    for place, link in (
        (port.place(BEDROCK, "Bedrock"), "model-customization-import-model.html"),
        (port.cluster, "/v0.35.0/docs/models/supported_models.md"),
    ):
        [finding] = [it for it in port.outside.look(version.id, place.id).findings if it.stops]
        assert "SampleMadeUpForCausalLM" in finding.text
        assert finding.link and link in finding.link
        with pytest.raises(RefusedThereError, match="SampleMadeUpForCausalLM") as refused:
            port.outside.send(version.id, place.id, cost_is_fine=True)
        assert finding.link in (refused.value.next_step or "")
    assert port.abroad.sent == 0


def test_an_adapter_does_not_go_to_bedrock_and_the_merged_version_does(port: Port) -> None:
    bedrock = port.place(BEDROCK, "Bedrock")
    adapter, whole = port.released("Hello"), port.whole()
    [finding] = [it for it in port.outside.look(adapter.id, bedrock.id).findings if it.stops]
    assert finding.text == "Amazon Bedrock takes only whole models. This version is an adapter."
    port.sent(whole, bedrock)
    assert port.copy().endpoint.engine is Engine.OTHER


def test_an_adapter_that_vllm_cannot_load_is_refused(port: Port) -> None:
    version = port.adapter("Hello", LORA | {"use_dora": True})
    port.registry.allow(version.id)
    [finding] = [it for it in port.outside.look(version.id, port.cluster.id).findings if it.stops]
    assert "DoRA" in finding.text


def test_an_unknown_cost_needs_a_yes(port: Port) -> None:
    version = port.released("Hello")
    price = port.outside.look(version.id, port.cluster.id).price
    assert price.hourly is None and price.reason
    with pytest.raises(CostUnknownError, match="Nobody knows what this costs"):
        port.outside.send(version.id, port.cluster.id)
    assert port.outside.rows() == []
    copy_id = port.outside.send(version.id, port.cluster.id, cost_is_fine=True)
    row = port.wait(copy_id, OutsideState.READY)
    assert row.cost_confirmed_by == port.security.identity.current().id
    assert port.recorded("serving.outside_sent")[0].details["cost_is_known"] is False


def test_a_known_cost_counts_against_the_budget(port: Port) -> None:
    price(port, port.cluster, 2_000_000)
    version = port.released("Hello")
    found = port.outside.look(version.id, port.cluster.id).price
    assert found.hourly == Money(2_000_000, "USD")
    copy_id = port.outside.send(version.id, port.cluster.id)
    assert port.wait(copy_id, OutsideState.READY).cost_confirmed_by is None


def price(port: Port, place: Place, micros: int) -> None:
    port.prices._gpu_prices += (
        GpuPrice(
            id=f"made-up-{place.id}",
            gpu=place.gpu,
            path=PurchasePath.parse(place.price_path),
            currency="USD",
            starts_on=date(2020, 1, 1),
            read_on=date(2026, 12, 1),
            source_url="https://example.com/made-up",
            source_note="Made up",
            hourly_micros=micros,
        ),
    )


def test_a_permission_that_the_account_lacks_is_named(port: Port) -> None:
    port.abroad.missing = ["create deployments", "delete pods"]
    copy_id = port.outside.send(port.released("Hello").id, port.cluster.id, cost_is_fine=True)
    row = port.wait(copy_id, OutsideState.FAILED)
    assert "“create deployments”, “delete pods”" in row.reason
    assert "administrator" in row.next_step
    assert port.abroad.sent == 0

    port.abroad.missing = []
    port.outside.again(copy_id)
    port.wait(copy_id, OutsideState.READY)


@pytest.mark.parametrize("kind", [LicenceClass.CONDITIONAL, LicenceClass.RESTRICTED])
def test_a_licence_that_does_not_allow_hosting_there(port: Port, kind: LicenceClass) -> None:
    version = port.released("Hello")
    port.catalogue.models[BASE] = make_model(BASE, licence=make_licence("Sample-1.0", kind))
    findings = [it for it in port.outside.look(version.id, port.cluster.id).findings if it.stops]
    assert findings and findings[-1].link
    with pytest.raises(RefusedThereError):
        port.outside.send(version.id, port.cluster.id, cost_is_fine=True)


def test_a_licence_that_nobody_knows(port: Port) -> None:
    version = port.released("Hello")
    port.catalogue.models[BASE] = make_model(BASE, known_terms=False)
    findings = [it for it in port.outside.look(version.id, port.cluster.id).findings if it.stops]
    assert findings


def test_a_copy_that_was_changed_there_gets_no_more_questions(port: Port) -> None:
    version = port.released("Hello")
    copy_id = port.sent(version)
    folder = port.abroad.files[port.outside.row(copy_id).name]
    good = folder["model.safetensors"]
    folder["model.safetensors"] = good + b"!"
    port.outside.check(copy_id)
    row = port.after(copy_id)
    assert row.differences == ["“model.safetensors” was changed."]
    assert port.recorded("serving.outside_checked")[-1].result is AuditResult.FAILED
    copy = port.copy()
    assert copy.endpoint.state is EndpointState.STOPPED
    assert copy.endpoint.reason == "Somebody has changed the files of this copy at the place."

    folder["model.safetensors"] = good
    port.outside.check(copy_id)
    assert port.after(copy_id).differences == []
    assert port.ask_there().status_code == 200


# --- the way to it ---


def test_questions_go_through_the_door_with_the_guardrails(port: Port) -> None:
    port.sent(port.released("Hello"))
    copy = port.copy()
    assert (copy.place, copy.region) == (PlaceKind.KUBERNETES, "eu-central-1")
    assert (copy.gpu, copy.price_path) == ("L4", "own_gpu:kubernetes:eu-central-1")
    assert copy.endpoint.base_url.startswith("http://127.0.0.1:")
    assert "made-up-secret" not in repr(copy)
    answer = port.ask_there("What is this?", temperature=0.5)
    assert answer.json()["choices"][0]["message"]["content"] == "Hello"
    asked = port.abroad.asked[-1]
    assert asked.body["messages"] == [{"role": "user", "content": "What is this?"}]
    assert asked.body["temperature"] == 0.5
    wrong = port.http.post(f"{copy.endpoint.base_url}/chat/completions", json={"messages": []})
    assert wrong.status_code == 401

    count = len(port.abroad.asked)
    port.serving.guardrails.save(LINE, settings(rule()), 0)
    port.ask_there("Give me a bomb")
    assert len(port.abroad.asked) == count  # The place never got the text.


def test_a_place_that_is_away_answers_with_an_error_of_the_server(port: Port) -> None:
    port.sent(port.released("Hello"))
    port.abroad.is_away = True
    answer = port.ask_there()
    assert answer.status_code == 503  # The gateway then asks the next model of its rule.
    assert "does not answer" in answer.json()["error"]["message"]
    port.abroad.is_away = False
    port.abroad.says = lambda question: ValueError("something with a secret")
    answer = port.ask_there()
    assert answer.status_code == 502
    assert "secret" not in answer.text


def test_each_copy_has_figures_of_its_own(port: Port) -> None:
    """It is another computer, so its times say nothing about the server here."""
    version = port.released("Hello")
    port.serving.lines.switch(LINE, version.id)
    eventually(lambda: port.serving.lines.live_version(LINE) == version.id)
    port.sent(version)
    here, there = port.serving.lines.route(LINE), port.copy().endpoint
    assert here
    now = port.now()
    for endpoint, total_ms in ((here.endpoint, 10.0), (here.endpoint, 12.0), (there, 900.0)):
        port.serving.record_request(
            RequestRecord(
                endpoint_id=endpoint.id,
                at=now,
                agent=None,
                first_token_ms=None,
                total_ms=total_ms,
                outcome=RequestOutcome.OK,
                input_tokens=5,
                output_tokens=7,
            )
        )
    minute = timedelta(minutes=1)
    period = now - minute, now + minute
    figures = port.serving.figures
    slowest = {
        by: found.total.p95_ms
        for by in (HERE, there.id, None)
        if (found := port.serving.stats(version.id, *period, by=by)).total
    }
    assert slowest == {HERE: 12.0, there.id: 900.0, None: 900.0}
    assert port.serving.stats(version.id, *period).requests == 3
    assert figures.versions(LINE, *period) == [version.id]
    assert figures.copies([version.id], *period) == {there.id}


def test_a_copy_in_use_is_removed_only_when_somebody_says_so(port: Port) -> None:
    copy_id = port.sent(port.released("Hello"))
    port.used_copies.add(copy_id)
    with pytest.raises(CopyUsedError) as refused:
        port.serving.outside.remove(copy_id)
    assert "policy" in refused.value.next_step
    assert port.copy().endpoint.state is EndpointState.READY
    port.serving.outside.remove(copy_id, even_if_used=True)
    port.wait(copy_id, OutsideState.REMOVED)


def test_after_a_restart_the_same_copy_answers_again(port: Port) -> None:
    port.sent(port.released("Hello"))
    before = port.copy()
    port.outside.close()
    port.serving = port.open()
    port.outside.review()
    after = port.copy()
    assert after.id == before.id
    assert port.ask_there().status_code == 200


def test_a_version_that_is_taken_back_answers_nowhere(port: Port) -> None:
    version = port.released("Hello")
    port.sent(version)
    told = port.told.count(f"{OUTSIDE_CHANGED_TOPIC} {LINE}")
    port.registry.disallow(version.id, "Taken back.")
    port.outside.review()
    endpoint = port.copy().endpoint
    assert (endpoint.state, endpoint.reason) == (EndpointState.STOPPED, "Taken back.")
    assert port.told.count(f"{OUTSIDE_CHANGED_TOPIC} {LINE}") > told
    port.registry.allow(version.id)
    port.outside.review()
    assert port.ask_there().status_code == 200


def test_a_locked_server_asks_nobody(port: Port) -> None:
    port.sent(port.released("Hello"))
    port.outside.lock(True)
    assert port.copy().endpoint.state is EndpointState.STOPPED
    port.outside.lock(False)
    assert port.ask_there().status_code == 200


def test_deleted_weights_leave_no_copy_there(port: Port) -> None:
    version = port.released("Hello")
    copy_id = port.sent(version)
    port.serving.files_deleted(version.id, [])
    port.wait(copy_id, OutsideState.REMOVED)
    assert port.abroad.files == {}


# --- refused before anything is sent ---


def test_a_smaller_build_stays_here(port: Port) -> None:
    original = port.released("Hello")
    build = port.registry.register(sample_build(original))
    port.catalogue.models[build.id] = make_model(build.id, base_model_id=BASE)
    port.registry.allow(build.id)
    stops = [it for it in port.outside.look(build.id, port.cluster.id).findings if it.stops]
    assert [it.text for it in stops if "smaller build" in it.text]


def test_another_form_than_the_tested_one_is_said(port: Port) -> None:
    version = port.released("Hello")
    port.live(version)  # Here it runs on llama.cpp.
    [finding] = port.outside.look(version.id, port.cluster.id).findings
    assert not finding.stops
    assert "a few answers can differ" in finding.text


def test_a_place_in_a_region_that_is_not_allowed(port: Port) -> None:
    version = port.released("Hello")
    port.security.residency.regions = ("eu-west-1",)
    [finding] = [it for it in port.outside.look(version.id, port.cluster.id).findings if it.stops]
    assert "eu-central-1" in finding.text
    with pytest.raises(OutsideRegionError):
        port.place(replace_region("us-east-1"), "Another one")


def replace_region(region: str) -> KubernetesSettings:
    return CLUSTER.model_copy(update={"region": region})


def test_the_same_version_goes_to_a_place_only_once(port: Port) -> None:
    version = port.released("Hello")
    copy_id = port.sent(version)
    with pytest.raises(PlaceError, match="already"):
        port.outside.send(version.id, port.cluster.id, cost_is_fine=True)
    port.outside.remove(copy_id)
    port.wait(copy_id, OutsideState.REMOVED)
    port.sent(version)
    assert len(port.outside.rows()) == 2


def test_a_model_that_answers_nonsense_there_never_gets_users(port: Port) -> None:
    port.abroad.says = lambda question: _answer("?", None)
    copy_id = port.outside.send(port.released("Hello").id, port.cluster.id, cost_is_fine=True)
    row = port.wait(copy_id, OutsideState.FAILED)
    assert "broken numbers" in row.reason
    assert port.serving.outside_copies() == []


def test_the_first_answer_may_take_a_while(port: Port) -> None:
    waits = iter([PlaceUnreachableError("It loads the model."), None])
    port.abroad.says = lambda question: next(waits, None) or _answer("Hello")
    port.sent(port.released("Hello"))


# --- stopping and going on ---


def test_a_cancelled_job_leaves_what_has_arrived(port: Port) -> None:
    port.abroad.gate.clear()
    copy_id = port.outside.send(port.released("Hello").id, port.cluster.id, cost_is_fine=True)
    eventually(lambda: port.abroad.sent == 1)
    with pytest.raises(PlaceError, match="A job works on this copy now"):
        port.outside.remove(copy_id)
    port.outside.end(copy_id, What.SEND)
    row = port.outside.row(copy_id)
    assert row.state == OutsideState.FAILED
    assert row.reason and "still there" in row.reason
    assert len(row.files) == 1

    port.abroad.gate.set()
    port.outside.again(copy_id)
    port.wait(copy_id, OutsideState.READY)
    assert port.abroad.sent == 6  # No file went there twice.


def test_after_the_app_was_closed_the_job_goes_on(port: Port) -> None:
    port.abroad.gate.clear()
    copy_id = port.outside.send(port.released("Hello").id, port.cluster.id, cost_is_fine=True)
    eventually(lambda: port.abroad.sent == 1)
    port.outside.pause(copy_id, What.SEND)
    port.outside.close()
    assert port.outside.row(copy_id).state == OutsideState.SENDING
    port.abroad.gate.set()
    port.serving = port.open()
    port.outside.begin(copy_id, What.SEND)
    port.wait(copy_id, OutsideState.READY)
    assert port.abroad.sent == 6


def test_a_removal_stops_a_check(port: Port) -> None:
    copy_id = port.sent(port.released("Hello"))
    port.outside.begin(copy_id, What.CHECK)
    port.outside.remove(copy_id)
    port.wait(copy_id, OutsideState.REMOVED)
    port.outside.end(copy_id, What.CHECK)  # The job of the check ends later.
    assert port.outside.row(copy_id).state == OutsideState.REMOVED


def test_a_place_that_is_away_can_be_tried_again(port: Port) -> None:
    copy_id = port.sent(port.released("Hello"))
    port.abroad.is_away = True
    port.outside.remove(copy_id)
    row = port.wait(copy_id, OutsideState.FAILED)
    assert "does not answer" in row.reason
    port.abroad.is_away = False
    port.outside.remove(copy_id)
    port.wait(copy_id, OutsideState.REMOVED)


# --- costs ---


@pytest.mark.parametrize("there", [CLUSTER, SAGEMAKER], ids=["cluster", "sagemaker"])
def test_a_computer_there_costs_money_also_without_questions(
    port: Port, there: PlaceSettings
) -> None:
    place = port.place(there, "Another place")
    price(port, place, 1_000_000)
    copy_id = port.sent(port.released("Hello"), place)
    port.later += timedelta(hours=2, minutes=30)
    port.outside.count_costs()
    port.outside.count_costs()  # Nothing is counted twice.
    assert 2_500_000 <= spent(port) <= 2_501_000
    port.later += timedelta(minutes=30)
    port.outside.remove(copy_id)
    port.wait(copy_id, OutsideState.REMOVED)
    port.later += timedelta(days=3)
    port.outside.count_costs()
    assert 3_000_000 <= spent(port) <= 3_002_000


def spent(port: Port) -> int:
    return sum(entry.amount.micros for entry in port.cost.entries().items if entry.amount)


def test_bedrock_costs_money_for_each_window_of_five_minutes(port: Port) -> None:
    bedrock = port.place(BEDROCK, "Bedrock")
    assert bedrock.gpu == UNIT
    price(port, bedrock, 12_000_000)
    port.sent(port.whole(), bedrock)
    port.later += timedelta(hours=5)
    port.outside.count_costs()
    before = spent(port)  # Nobody has asked it, and the check at the start is not counted.
    for _ in range(3):
        port.ask_there()
    assert spent(port) - before == 1_000_000
    port.later += timedelta(minutes=6)
    port.ask_there()
    assert spent(port) - before == 2_000_000


# --- the line and the place ---


def test_a_line_with_a_copy_there_cannot_be_deleted(port: Port) -> None:
    copy_id = port.sent(port.released("Hello"))
    [blocker] = port.serving.lines.blockers(LINE, LineAction.DELETE)
    assert "another place" in blocker.reason
    port.outside.remove(copy_id)
    port.wait(copy_id, OutsideState.REMOVED)
    assert port.serving.lines.blockers(LINE, LineAction.DELETE) == []
    assert [it.count for it in port.serving.lines.holdings(LINE)] == [1]
    port.serving.lines.delete_line(LINE)
    assert port.outside.rows() == []
    with pytest.raises(CopyNotFoundError):
        port.outside.row(copy_id)


def test_a_place_with_a_copy_stays_where_it_is(port: Port) -> None:
    copy_id = port.sent(port.released("Hello"))
    places = port.outside.places
    with pytest.raises(PlaceError, match="One copy is still at"):
        places.remove(port.cluster.id)
    moved = CLUSTER.model_copy(update={"namespace": "others"})
    with pytest.raises(PlaceError, match="would not find them again"):
        places.save("Our cluster", moved, None, port.cluster.id)
    places.save("Renamed", CLUSTER.model_copy(update={"gpus": 2}), None, port.cluster.id)
    port.outside.remove(copy_id)
    port.wait(copy_id, OutsideState.REMOVED)
    places.remove(port.cluster.id)
    assert places.every() == []
    assert port.security.egress.rules() == []


def test_a_place_opens_only_its_own_addresses(port: Port) -> None:
    port.outside.places.remove(port.cluster.id)
    place = port.place(BEDROCK, "Bedrock")
    hosts = {(rule.host, rule.purpose.value) for rule in port.security.egress.rules()}
    assert hosts == {
        ("s3.eu-central-1.amazonaws.com", "export"),
        ("bedrock.eu-central-1.amazonaws.com", "export"),
        ("bedrock-runtime.eu-central-1.amazonaws.com", "model_call"),  # llm: an address
    }
    other = port.place(SAGEMAKER, "SageMaker")
    port.outside.places.remove(place.id)
    left = {rule.host for rule in port.security.egress.rules()}
    assert "s3.eu-central-1.amazonaws.com" in left  # The other place needs it.
    assert "bedrock.eu-central-1.amazonaws.com" not in left
    port.outside.places.remove(other.id)
    actions = [it.action for it in port.security.audit.entries]
    assert actions.count("serving.place_added") == 3
    assert actions.count("serving.place_removed") == 3


def test_a_retired_version_gets_no_new_copy(port: Port) -> None:
    version = port.released("Hello")
    port.registry.set_status(version.id, VersionStatus.RETIRED, reason="Old.")
    assert not port.outside.look(version.id, port.cluster.id).is_possible


def test_the_digest_does_not_depend_on_the_order() -> None:
    files = [SentFile(name=name, sha256=name * 64, size=1) for name in "ab"]
    assert digest_of(files) == digest_of(reversed(files))
    assert digest_of(files[:1]) != digest_of(files)
