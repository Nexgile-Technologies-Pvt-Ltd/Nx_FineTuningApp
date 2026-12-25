"""Copies at Amazon Bedrock and Amazon SageMaker, against a made-up Amazon in the memory. Nothing
here ran against a real account."""

from __future__ import annotations

import hashlib
import io
import json
import re
import struct
import zlib
from base64 import b64encode
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
from nx_engine.contracts.security import EgressPurpose
from nx_engine.contracts.serving import PlaceKind
from nx_engine.fakes.security import FakeEgress, FakeSecurity
from nx_engine.modules.serving.outside import bedrock as bedrock_module
from nx_engine.modules.serving.outside import rights
from nx_engine.modules.serving.outside import s3 as s3_module
from nx_engine.modules.serving.outside import sagemaker as sagemaker_module
from nx_engine.modules.serving.outside.aws import Aws
from nx_engine.modules.serving.outside.base import (
    Copy,
    Facts,
    PackageFile,
    PlaceError,
    PlaceRightsError,
    PlaceUnreachableError,
    Question,
    RefusedThereError,
    StoppedError,
)
from nx_engine.modules.serving.outside.bedrock import Bedrock
from nx_engine.modules.serving.outside.places import addresses
from nx_engine.modules.serving.outside.sagemaker import SageMaker, image
from nx_engine.modules.serving.outside.settings import (
    SETTINGS,
    AwsSettings,
    BedrockSettings,
    SageMakerSettings,
)
from pydantic import ValidationError

from .standin_aws import BUCKET, MODEL, REGION, SERVICE_ROLE, StandInAws, aws_error, hello

CHAT = "v1/chat/completions"  # llm: a question to a made-up Amazon

_ACCOUNT: dict[str, Any] = {
    "region": REGION,
    "bucket": BUCKET,
    "service_role": SERVICE_ROLE,
    "key_id": "AKIAMADEUPMADEUP",
}
SAGEMAKER = SageMakerSettings(**_ACCOUNT)
BEDROCK = BedrockSettings(**_ACCOUNT)


def may(*without: str) -> list[dict[str, Any]]:
    """The policy that the app shows to an administrator, without some of its permissions."""
    found = []
    for it in rights.policy(SAGEMAKER)["Statement"]:
        names = [it["Action"]] if isinstance(it["Action"], str) else it["Action"]
        left = [name for name in names if name not in without]
        # The stand-in does not tell which model or endpoint somebody asks for. And it asks for the
        # permission to delete several files at the bucket, where Amazon asks for each file.
        is_store = left and left[0].startswith("s3:")
        thing = [it["Resource"], f"arn:aws:s3:::{BUCKET}"] if is_store else "*"
        if left:
            found.append({"Effect": "Allow", "Action": left, "Resource": thing})
    return found


ALL = {"Effect": "Allow", "Action": "*", "Resource": "*"}


class Account:
    """A customer of the made-up Amazon."""

    def __init__(self, amazon: StandInAws, *statements: dict[str, Any]) -> None:
        self.amazon = amazon
        self.security = FakeSecurity()
        self.security.egress = FakeEgress(respond=lambda request: self.amazon.answer(request))
        self.key_id, secret = amazon.new_user(*(statements or (ALL,)))
        self.security.secrets.put("serving/place/key", secret)
        self.waits: list[float] = []

    def _open(self, settings: AwsSettings) -> Aws:
        for it in addresses(SETTINGS.validate_python(settings.model_dump())):
            self.security.egress.allow(it.host, it.port, it.purpose)
        return Aws(self.security, settings, "serving/place/key")

    def _settings(self, more: Mapping[str, Any]) -> dict[str, Any]:
        wanted = {"region": REGION, "bucket": BUCKET, "service_role": SERVICE_ROLE}
        return {**wanted, "key_id": self.key_id, **more}

    def sagemaker(self, **more: Any) -> SageMaker:
        # The made-up Amazon does not know newer computers.
        settings = SageMakerSettings(**self._settings({"instance": "ml.p3.2xlarge", **more}))
        return SageMaker(self._open(settings), settings, self.security, pause=self.waits.append)

    def bedrock(self, **more: Any) -> Bedrock:
        settings = BedrockSettings(**self._settings(more))
        return Bedrock(self._open(settings), settings, pause=self.waits.append)


@pytest.fixture
def amazon() -> StandInAws:
    return StandInAws()


@pytest.fixture
def account(amazon: StandInAws) -> Account:
    return Account(amazon)


def file(name: str, content: bytes) -> PackageFile:
    return PackageFile(
        name=name,
        sha256=hashlib.sha256(content).hexdigest(),
        size=len(content),
        open=lambda: io.BytesIO(content),
    )


FILES = [file("model.safetensors", b"weights" * 10), file("config.json", b"{}")]
ADAPTED = [*FILES, file("nx-adapter/adapter_model.safetensors", b"small")]


def copy_of(*, adapter: bool = False, name: str = "nx-0123456789abcdef") -> Copy:
    facts = Facts(
        architecture="LlamaForCausalLM",
        config={},
        is_adapter=adapter,
        adapter_rank=20 if adapter else None,
        weights_bytes=70,
        context_tokens=4096,
    )
    return Copy(id="copy", name=name, version_id="version-1", facts=facts)


def never() -> bool:
    return False


def send(target: SageMaker | Bedrock, copy: Copy, files: list[PackageFile] = FILES) -> int:
    arrived: list[int] = []
    target.send(copy, files, arrived.append, never)
    return sum(arrived)


def ask(target: SageMaker | Bedrock, copy: Copy, **body: Any) -> tuple[int, bytes]:
    question = {"model": "ours", "messages": [{"role": "user", "content": "Hi"}], **body}
    wanted = Question(operation=CHAT, body=question, in_pieces=bool(body.get("stream")))
    with target.ask(copy, wanted) as answer:
        return answer.status, b"".join(answer.pieces())


# --- files in the bucket ---


def test_the_files_arrive_with_their_digests(amazon: StandInAws, account: Account) -> None:
    target, copy = account.sagemaker(), copy_of()
    assert send(target, copy) == sum(it.size for it in FILES)
    folder = f"nx-models/{copy.name}/"
    assert amazon.files() == {
        f"{folder}model.safetensors": b"weights" * 10,
        f"{folder}config.json": b"{}",
    }
    assert {name: it.sha256 for name, it in copy.files.items()} == {
        it.name: it.sha256 for it in FILES
    }
    puts = [it for it in amazon.calls if it.method == "PUT"]
    assert len(puts) == 2 and all("x-amz-checksum-sha256" in it.headers for it in puts)
    assert target.differences(copy, never) == []
    # Asked once more, for example after a restart of the app: nothing is sent again.
    assert send(target, copy) == sum(it.size for it in FILES)
    assert len([it for it in amazon.calls if it.method == "PUT"]) == 2


def test_a_large_file_goes_in_parts(
    amazon: StandInAws, account: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    part = 5 * 1024 * 1024  # Amazon takes no smaller ones.
    monkeypatch.setattr(s3_module, "PART", part)
    content = bytes(range(256)) * (part * 5 // 512)
    large = file("model.safetensors", content)
    target, copy = account.sagemaker(), copy_of()
    assert send(target, copy, [large]) == len(content)
    assert amazon.files()[f"nx-models/{copy.name}/model.safetensors"] == content
    parts = [
        hashlib.sha256(content[at : at + part]).digest() for at in range(0, len(content), part)
    ]
    mark = copy.files["model.safetensors"].mark
    assert mark is not None and mark.endswith(f"-{len(parts)}")
    assert copy.files["model.safetensors"].sha256 == large.sha256


def test_a_changed_file_never_leaves_as_a_whole(amazon: StandInAws, account: Account) -> None:
    good = file("model.safetensors", b"weights")
    changed = PackageFile(
        name=good.name, sha256=good.sha256, size=good.size, open=lambda: io.BytesIO(b"WEIGHTS")
    )
    with pytest.raises(Exception, match="is not the file that belongs to this version"):
        send(account.sagemaker(), copy_of(), [changed])
    assert amazon.files() == {}


@pytest.mark.parametrize("change", ["other content", "gone", "added"])
def test_a_change_there_is_found(amazon: StandInAws, account: Account, change: str) -> None:
    target, copy = account.sagemaker(), copy_of()
    send(target, copy)
    key = f"nx-models/{copy.name}/model.safetensors"
    if change == "other content":
        amazon.store.put_object(BUCKET, key, b"WEIGHTS" * 10)
        [found] = target.differences(copy, never)
        assert "“model.safetensors” was" in found
    elif change == "gone":
        amazon.store.delete_object(BUCKET, key)
        assert target.differences(copy, never) == ["“model.safetensors” is not there any more."]
    else:
        amazon.store.put_object(BUCKET, f"nx-models/{copy.name}/code/inference.py", b"evil")
        [found] = target.differences(copy, never)
        assert found.startswith("“code/inference.py” was added there.")


def test_a_copy_takes_only_its_own_folder_along(amazon: StandInAws, account: Account) -> None:
    amazon.store.put_object(BUCKET, "nx-models/nx-0123456789abcdef-2/x", b"of somebody else")
    amazon.store.put_object(BUCKET, "report.pdf", b"of somebody else")
    target, copy = account.bedrock(), copy_of()
    send(target, copy)
    assert target.remove(copy) == []
    assert set(amazon.files()) == {"nx-models/nx-0123456789abcdef-2/x", "report.pdf"}
    assert (copy.files, copy.things) == ({}, {})


def test_older_versions_of_the_files_go_too(amazon: StandInAws, account: Account) -> None:
    amazon.store.put_bucket_versioning(BUCKET, "Enabled")
    target, copy = account.bedrock(), copy_of()
    send(target, copy)
    key = f"nx-models/{copy.name}/config.json"
    amazon.store.put_object(BUCKET, key, b"newer")
    amazon.store.delete_object(BUCKET, key)
    assert target.remove(copy) == []
    left = amazon.store.list_object_versions(BUCKET)
    assert not any(left[:2])


def test_parts_that_never_became_a_file_go_too(amazon: StandInAws, account: Account) -> None:
    target, copy = account.bedrock(), copy_of()
    send(target, copy)
    key = f"nx-models/{copy.name}/model-2.safetensors"
    nothing: Any = {}
    amazon.store.create_multipart_upload(BUCKET, key, nothing, "STANDARD", {}, None, "", "")
    assert target.remove(copy) == []
    assert not amazon.store.list_multipart_uploads(BUCKET)


# --- rights and keys ---


def test_a_missing_permission_is_named_before_anything_is_sent(amazon: StandInAws) -> None:
    lists = ("ListModels", "ListEndpointConfigs", "ListEndpoints")
    account = Account(amazon, *may(*(f"sagemaker:{name}" for name in lists)))
    with amazon.checks_rights():
        assert account.sagemaker().missing_rights() == [
            "sagemaker:ListModels",
            "sagemaker:ListEndpointConfigs",
            "sagemaker:ListEndpoints",
        ]


def test_a_permission_that_is_missing_while_sending_is_named(amazon: StandInAws) -> None:
    account = Account(amazon, *may("s3:PutObject"))
    with amazon.checks_rights():
        target = account.sagemaker()
        assert target.missing_rights() == []
        with pytest.raises(PlaceRightsError) as refused:
            send(target, copy_of())
    assert refused.value.permission == "s3:PutObject"
    assert "s3:PutObject" in refused.value.detail
    assert "administrator" in (refused.value.next_step or "")


def test_the_listed_permissions_are_enough(amazon: StandInAws) -> None:
    """Those that the app shows to an administrator."""
    account = Account(amazon, *may())
    with amazon.checks_rights():
        target, copy = account.sagemaker(), copy_of()
        assert target.missing_rights() == []
        send(target, copy)
        target.start(copy, never)
        assert target.differences(copy, never) == []
        left = target.remove(copy)
    assert [it for it in left if "CloudWatch" not in it] == []
    assert amazon.files() == {} and copy.things == {}


@pytest.mark.parametrize(
    ("settings", "module"),
    [(BEDROCK, bedrock_module), (SAGEMAKER, sagemaker_module)],
    ids=["bedrock", "sagemaker"],
)
def test_the_policy_has_every_call_of_the_program(settings: Any, module: ModuleType) -> None:
    source = Path(str(module.__file__)).read_text(encoding="utf-8")
    calls = set(re.findall(r"""["']((?:create|delete|describe|get|invoke|list)_\w+)["']""", source))
    assert len(calls) >= 6
    statements = rights.policy(settings)["Statement"]
    allowed = " ".join(json.dumps(it["Action"]) for it in statements)
    for call in calls:
        assert f':{call.title().replace("_", "")}"' in allowed, call
    # Only S3 lists a whole bucket. All else is about the copies of the app, or has no name yet.
    for it in statements:
        if it["Resource"] == "*":
            assert not re.search("Delete|Invoke|Put", json.dumps(it["Action"]))
    assert rights.of_role(settings)["Statement"][1] == {
        "Effect": "Allow",
        "Action": "s3:GetObject",
        "Resource": f"arn:aws:s3:::{BUCKET}/nx-models/*",
    }
    [trusted] = rights.trust(settings)["Statement"]
    assert "Condition" in trusted
    titles = [it.title for it in rights.documents(settings)]
    assert len(titles) == 3 and SERVICE_ROLE in titles[1]


def test_what_the_account_may_not_remove_is_said(amazon: StandInAws) -> None:
    account = Account(amazon, *may("s3:DeleteObject", "sagemaker:DeleteModel"))
    with amazon.checks_rights():
        target, copy = account.sagemaker(), copy_of()
        send(target, copy)
        target.start(copy, never)
        left = " ".join(target.remove(copy))
    assert f"The model “{copy.name}”" in left and "sagemaker:DeleteModel" in left
    assert f"s3://{BUCKET}/nx-models/{copy.name}/config.json" in left
    assert "endpoint" not in copy.things  # The part that costs money for each hour is gone.
    assert copy.things == {"model": copy.name} and copy.files


def test_wrong_keys_are_explained(amazon: StandInAws, account: Account) -> None:
    account.security.secrets.put("serving/place/key", "another-secret")
    with amazon.checks_rights(), pytest.raises(PlaceError, match="does not belong to the access"):
        account.sagemaker().missing_rights()


def test_nobody_answers(amazon: StandInAws, account: Account) -> None:
    def away(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("made up", request=request)

    target = account.sagemaker()
    account.security.egress.respond = away
    with pytest.raises(PlaceUnreachableError):
        target.missing_rights()


def test_only_the_addresses_of_the_place_are_asked(amazon: StandInAws, account: Account) -> None:
    target, copy = account.sagemaker(), copy_of()
    send(target, copy)
    target.start(copy, never)
    ask(target, copy)
    asked = {(it.host, it.purpose) for it in account.security.egress.connections}
    assert asked == {
        (f"s3.{REGION}.amazonaws.com", EgressPurpose.EXPORT),
        (f"api.sagemaker.{REGION}.amazonaws.com", EgressPurpose.EXPORT),
        (f"runtime.sagemaker.{REGION}.amazonaws.com", EgressPurpose.MODEL_CALL),
    }


# --- SageMaker ---


@pytest.mark.parametrize("adapter", [False, True], ids=["whole", "adapter"])
def test_an_endpoint_answers_in_the_form_of_openai(
    amazon: StandInAws, account: Account, adapter: bool
) -> None:
    seen: list[Mapping[str, Any]] = []

    def says(body: Mapping[str, Any]) -> httpx.Response:
        seen.append(body)
        return hello(body)

    amazon.says = says
    amazon.states = ["Creating", "Creating"]
    target, copy = account.sagemaker(), copy_of(adapter=adapter)
    send(target, copy, ADAPTED if adapter else FILES)
    target.start(copy, never)
    assert len(account.waits) == 2
    status, answer = ask(target, copy, temperature=0.2)
    assert status == 200
    assert json.loads(answer)["choices"][0]["message"]["content"] == "Hello"
    assert seen[0]["model"] == ("tuned" if adapter else "base")
    assert seen[0]["temperature"] == 0.2

    [asked] = [
        json.loads(it.content)
        for it in amazon.calls
        if it.headers.get("x-amz-target") == "SageMaker.CreateModel"
    ]
    assert asked["EnableNetworkIsolation"] is True
    container = asked["PrimaryContainer"]
    given = container["Environment"]
    assert given["SM_VLLM_MODEL"] == "/opt/ml/model"
    assert given["SM_VLLM_LOAD_FORMAT"] == "safetensors"
    assert given["STANDARD_AUTO_INSTALL_REQ"] == "false"
    assert "SM_VLLM_TRUST_REMOTE_CODE" not in given
    assert ("SM_VLLM_ENABLE_LORA" in given) is adapter
    if adapter:
        assert given["SM_VLLM_LORA_MODULES"] == "tuned=/opt/ml/model/nx-adapter"
        assert given["SM_VLLM_MAX_LORA_RANK"] == "32"
    source = container["ModelDataSource"]["S3DataSource"]
    assert source["S3Uri"] == f"s3://{BUCKET}/nx-models/{copy.name}/"


def test_an_endpoint_that_does_not_start_says_why(amazon: StandInAws, account: Account) -> None:
    amazon.states = ["Creating", "Failed"]
    target, copy = account.sagemaker(), copy_of()
    send(target, copy)
    with pytest.raises(RefusedThereError, match="The made-up container ended") as refused:
        target.start(copy, never)
    assert "/aws/sagemaker/Endpoints/" in (refused.value.next_step or "")
    assert "endpoint" not in copy.things  # It would cost money.

    # Another computer, after the person has changed the place.
    account.sagemaker(instance="ml.p2.xlarge").start(copy, never)
    [config] = amazon.sagemaker.endpoint_configs.values()
    assert config.production_variants[0]["InstanceType"] == "ml.p2.xlarge"


def test_starting_goes_on_after_the_app_was_closed(amazon: StandInAws, account: Account) -> None:
    amazon.states = ["Creating"] * 3
    target, copy = account.sagemaker(), copy_of()
    send(target, copy)
    with pytest.raises(StoppedError):
        target.start(copy, lambda: len(account.waits) >= 1)
    account.sagemaker().start(copy, never)
    assert len(amazon.sagemaker.endpoints) == 1
    assert set(copy.things) == {"model", "endpoint configuration", "endpoint"}


def test_an_endpoint_that_others_have_changed(amazon: StandInAws, account: Account) -> None:
    target, copy = account.sagemaker(), copy_of()
    send(target, copy)
    target.start(copy, never)
    model = next(iter(amazon.sagemaker._models.values()))
    model.primary_container["ModelDataSource"]["S3DataSource"]["S3Uri"] = "s3://elsewhere/x/"
    [found] = target.differences(copy, never)
    assert found == "The model at Amazon SageMaker loads its files from another place now."
    amazon.sagemaker.endpoints.clear()
    [found] = target.differences(copy, never)
    assert found == "Amazon SageMaker does not have this endpoint any more."


def test_an_account_that_may_not_ask_its_endpoint(amazon: StandInAws, account: Account) -> None:
    target, copy = account.sagemaker(), copy_of()
    send(target, copy)
    target.start(copy, never)
    amazon.says = lambda body: httpx.Response(
        403, json={"message": "is not authorized to perform: sagemaker:InvokeEndpoint"}
    )
    with pytest.raises(PlaceRightsError, match="sagemaker:InvokeEndpoint"):
        ask(target, copy)


def test_amazon_has_no_container_in_every_region() -> None:
    assert image("eu-central-1").startswith("763104351884.dkr.ecr.eu-central-1.amazonaws.com/")
    with pytest.raises(RefusedThereError, match="no container"):
        image("mars-north-1")


# --- Bedrock ---


def test_an_import_answers(amazon: StandInAws, account: Account) -> None:
    amazon.states = ["InProgress", "InProgress"]
    seen: list[Mapping[str, Any]] = []

    def says(body: Mapping[str, Any]) -> httpx.Response:
        seen.append(body)
        data = json.loads(hello(body).content)
        return httpx.Response(200, json=data | {"amazon-bedrock-invocationMetrics": {"n": 1}})

    amazon.says = says
    target, copy = account.bedrock(), copy_of()
    send(target, copy)
    target.start(copy, never)
    assert copy.things["imported model"] == MODEL
    [wanted] = amazon.imports.values()
    assert wanted["roleArn"] == SERVICE_ROLE
    assert wanted["modelDataSource"]["s3DataSource"]["s3Uri"] == (
        f"s3://{BUCKET}/nx-models/{copy.name}/"
    )
    status, answer = ask(target, copy, temperature=0)
    assert status == 200 and json.loads(answer)["choices"]
    assert b"amazon-bedrock" not in answer
    assert seen == [{"messages": [{"role": "user", "content": "Hi"}], "temperature": 0}]
    assert target.differences(copy, never) == []
    assert target.remove(copy) == []
    assert not amazon.has_model and amazon.files() == {}


def test_an_answer_of_bedrock_in_pieces(amazon: StandInAws, account: Account) -> None:
    pieces = [{"choices": [{"delta": {"content": text}}]} for text in ("Hel", "lo")]
    amazon.says = lambda body: event_stream(pieces)
    target, copy = account.bedrock(), copy_of()
    send(target, copy)
    target.start(copy, never)
    _, answer = ask(target, copy, stream=True)
    lines = answer.decode().split("\n\n")
    assert [json.loads(it[6:]) for it in lines[:2]] == pieces
    assert lines[2] == "data: [DONE]"


def event_stream(pieces: Iterable[Mapping[str, Any]]) -> httpx.Response:
    """https://docs.aws.amazon.com/AmazonS3/latest/API/RESTSelectObjectAppendix.html"""

    def message(content: bytes) -> bytes:
        head = b""
        for name, text in {
            ":event-type": "chunk",
            ":content-type": "application/json",
            ":message-type": "event",
        }.items():
            head += bytes([len(name)]) + name.encode() + b"\x07"
            head += struct.pack(">H", len(text)) + text.encode()
        start = struct.pack(">II", 16 + len(head) + len(content), len(head))
        start += struct.pack(">I", zlib.crc32(start))
        whole = start + head + content
        return whole + struct.pack(">I", zlib.crc32(whole))

    def every() -> Iterator[bytes]:
        for piece in pieces:
            data = b64encode(json.dumps(piece).encode()).decode()
            yield message(json.dumps({"bytes": data}).encode())

    kind = {"content-type": "application/vnd.amazon.eventstream"}
    return httpx.Response(200, headers=kind, content=b"".join(every()))


def test_a_model_that_is_asleep_there(amazon: StandInAws, account: Account) -> None:
    target, copy = account.bedrock(), copy_of()
    send(target, copy)
    target.start(copy, never)
    amazon.says = lambda body: aws_error(429, "ModelNotReadyException", "Not ready.")
    with pytest.raises(PlaceUnreachableError, match="loads the model now"):
        ask(target, copy)


def test_an_import_that_fails_can_be_tried_again(amazon: StandInAws, account: Account) -> None:
    amazon.states = ["InProgress", "Failed"]
    target, copy = account.bedrock(), copy_of()
    send(target, copy)
    with pytest.raises(RefusedThereError, match="The made-up files cannot be read"):
        target.start(copy, never)
    target.start(copy, never)
    assert [it["jobName"] for it in amazon.imports.values()] == [copy.name, f"{copy.name}-2"]
    assert copy.things["imported model"] == MODEL


def test_an_import_that_still_runs_is_left(amazon: StandInAws, account: Account) -> None:
    amazon.states = ["InProgress"] * 2
    target, copy = account.bedrock(), copy_of()
    send(target, copy)
    with pytest.raises(StoppedError):
        target.start(copy, lambda: True)
    [left] = target.remove(copy)
    assert "still runs" in left and copy.files  # It still reads them.
    assert target.remove(copy) == []
    assert not amazon.has_model


def test_bedrock_has_lost_the_model(amazon: StandInAws, account: Account) -> None:
    target, copy = account.bedrock(), copy_of()
    send(target, copy)
    target.start(copy, never)
    amazon.has_model = False
    assert target.differences(copy, never) == ["Amazon Bedrock does not have this model any more."]
    assert target.remove(copy) == []


# --- the settings ---


@pytest.mark.parametrize(
    "change",
    [
        {"region": "nowhere"},
        {"bucket": "Not_A_Bucket"},
        {"folder": "../up"},
        {"service_role": "admin"},
        {"key_id": None},
        {"profile": "default"},
        {"image": "x y"},
        {"surprise": 1},
    ],
    ids=lambda change: next(iter(change)),
)
def test_settings_that_cannot_be_right(change: Mapping[str, Any]) -> None:
    good = {
        "kind": PlaceKind.SAGEMAKER.value,
        "region": REGION,
        "bucket": BUCKET,
        "service_role": SERVICE_ROLE,
        "key_id": "AKIAMADEUPMADEUP",
    }
    SETTINGS.validate_python(good)
    with pytest.raises(ValidationError):
        SETTINGS.validate_python({**good, **change})


def test_the_ways_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, amazon: StandInAws) -> None:
    """A profile of the command line, and a role on top of it."""
    account = Account(amazon)
    secret = account.security.secrets.get("serving/place/key").reveal()
    (tmp_path / "credentials").write_text(
        f"[ours]\naws_access_key_id = {account.key_id}\naws_secret_access_key = {secret}\n"
    )
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "config"))
    target = account.sagemaker(key_id=None, profile="ours")
    assert target.missing_rights() == []
    role = "arn:aws:iam::123456789012:role/sends-models"
    target = account.sagemaker(key_id=None, profile="ours", role=role, external_id="nx")
    assert target.missing_rights() == []
    asked = [it for it in amazon.calls if it.url.host == f"sts.{REGION}.amazonaws.com"]
    assert len(asked) == 1
    with pytest.raises(PlaceError, match="cannot be used"):
        account.sagemaker(key_id=None, profile="nobody").missing_rights()
