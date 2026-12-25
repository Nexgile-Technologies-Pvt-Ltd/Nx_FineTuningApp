"""A real-time endpoint of Amazon SageMaker with vLLM.

SageMaker loads the files from the bucket each time that a computer starts, and the container has
no way to the network. The interface is the one of OpenAI, with a token that the app signs by
itself for a few minutes.
https://docs.aws.amazon.com/sagemaker/latest/dg/realtime-endpoints-openai-compatible.html
"""

from __future__ import annotations

import json
import time
from base64 import b64encode
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from typing import Any

import httpx

from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.modules.serving.outside.aws import Aws, attempt, missing, no_rights
from nx_engine.modules.serving.outside.base import (
    ADAPTER,
    Answer,
    Cancelled,
    Copy,
    PackageFile,
    PlaceError,
    PlaceUnreachableError,
    Question,
    RefusedThereError,
    Sent,
    StoppedError,
)
from nx_engine.modules.serving.outside.s3 import Folder
from nx_engine.modules.serving.outside.settings import SageMakerSettings
from nx_engine.modules.serving.outside.vllm_there import (
    BASE,
    CLOSED,
    TUNED,
    most_tokens,
    rank_place,
)

LOOK_EVERY = 15.0
"""Seconds. A start takes some minutes."""
MODEL, CONFIG, ENDPOINT = "model", "endpoint configuration", "endpoint"
FOLDER = "/opt/ml/model"
"""https://docs.aws.amazon.com/sagemaker/latest/dg/your-algorithms-inference-code.html"""
IMAGE = "vllm:0.20.2-gpu-py312-cu130-ubuntu22.04-sagemaker"
DRIVERS = "al2-ami-sagemaker-inference-gpu-3-1"
"""The image needs newer drivers than SageMaker's usual computers have.
https://aws.github.io/deep-learning-containers/vllm/deployment/sagemaker/"""
MOST_SECONDS = 3600
"""For loading the files, and for the start of the container. The most that SageMaker allows."""
TOKEN_SECONDS = 900
QUESTIONS = {"v1/chat/completions"}  # llm: names, makes no call


class SageMaker:
    def __init__(
        self,
        aws: Aws,
        settings: SageMakerSettings,
        security: Security,
        *,
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        self._aws = aws
        self._settings = settings
        self._pause = pause
        self._http = security.egress.client(
            EgressPurpose.MODEL_CALL, timeout=httpx.Timeout(600.0, connect=10.0)
        )

    def close(self) -> None:
        self._http.close()
        self._aws.close()

    def _folder(self, copy: Copy) -> Folder:
        return Folder(self._aws, self._settings.bucket, self._settings.folder, copy.name)

    def _call(self, call: str, **more: Any) -> Any:
        return self._aws.call("sagemaker", call, "Amazon SageMaker", **more)

    # --- before ---

    def missing_rights(self) -> Sequence[str]:
        return missing(
            lambda: Folder(self._aws, self._settings.bucket, self._settings.folder, "-").exists(),
            lambda: self._call("list_models", MaxResults=1),
            lambda: self._call("list_endpoint_configs", MaxResults=1),
            lambda: self._call("list_endpoints", MaxResults=1),
        )

    # --- sending ---

    def send(
        self, copy: Copy, files: Sequence[PackageFile], sent: Sent, is_cancelled: Cancelled
    ) -> None:
        self._folder(copy).send(copy, files, sent, is_cancelled)

    def start(self, copy: Copy, is_cancelled: Cancelled) -> None:
        settings, name = self._settings, copy.name
        if ENDPOINT not in copy.things:
            # From a try before. The settings of the place can have changed since then.
            self._remove_what_it_runs(copy)
        tags = [{"Key": "nx-version", "Value": copy.version_id}]
        self._make(
            copy,
            MODEL,
            "create_model",
            ModelName=name,
            ExecutionRoleArn=settings.service_role,
            EnableNetworkIsolation=True,
            PrimaryContainer={
                "Image": settings.image or image(settings.region),
                "Environment": environment(copy, settings.gpus),
                "ModelDataSource": {
                    "S3DataSource": {
                        "S3Uri": self._folder(copy).address,
                        "S3DataType": "S3Prefix",
                        "CompressionType": "None",
                    }
                },
            },
            Tags=tags,
        )
        self._make(
            copy,
            CONFIG,
            "create_endpoint_config",
            EndpointConfigName=name,
            ProductionVariants=[
                {
                    "VariantName": "only",
                    "ModelName": name,
                    "InstanceType": settings.instance,
                    "InitialInstanceCount": 1,
                    "InferenceAmiVersion": DRIVERS,
                    "ModelDataDownloadTimeoutInSeconds": MOST_SECONDS,
                    "ContainerStartupHealthCheckTimeoutInSeconds": MOST_SECONDS,
                }
            ],
            Tags=tags,
        )
        self._make(
            copy,
            ENDPOINT,
            "create_endpoint",
            EndpointName=name,
            EndpointConfigName=name,
            Tags=tags,
        )
        while (state := self._state(copy))["EndpointStatus"] != "InService":
            if state["EndpointStatus"] == "Failed":
                self._remove_endpoint(copy)
                raise RefusedThereError(
                    "The model did not start at Amazon SageMaker. It says: "
                    f"{str(state.get('FailureReason') or 'nothing')[:500]}",
                    next_step="Look at the log of the endpoint in Amazon CloudWatch, under "
                    f"/aws/sagemaker/Endpoints/{name}. Then try again.",
                )
            if is_cancelled():
                raise StoppedError
            self._pause(LOOK_EVERY)

    def _make(self, copy: Copy, kind: str, call: str, **more: Any) -> None:
        """It is fine when it is there already, for example after the app was closed."""
        is_new = kind not in copy.things
        copy.things[kind] = copy.name
        copy.save()  # First, so that it is never forgotten there.
        try:
            self._call(call, **more)
        except PlaceUnreachableError:
            raise
        except PlaceError as error:
            if "already exist" in error.detail:
                return
            if is_new:
                del copy.things[kind]
                copy.save()
            raise

    def _state(self, copy: Copy) -> Any:
        return self._call("describe_endpoint", EndpointName=copy.things[ENDPOINT])

    # --- questions ---

    @contextmanager
    def ask(self, copy: Copy, question: Question) -> Generator[Answer]:
        if question.operation not in QUESTIONS:
            raise RefusedThereError(
                "This way to Amazon SageMaker only takes questions in the form of a chat.",
                next_step="Ask the same version here for this.",
            )
        name = TUNED if copy.facts.is_adapter else BASE
        address = f"{self._aws.address('sagemaker-runtime')}/endpoints/{copy.things[ENDPOINT]}"
        headers = {"Authorization": f"Bearer {self._token()}", "Accept-Encoding": "identity"}
        try:
            with self._http.stream(
                "POST",
                f"{address}/openai/{question.operation}",
                json={**question.body, "model": name},
                headers=headers,
            ) as answer:
                if answer.status_code in (401, 403):
                    text = answer.read().decode("utf-8", "replace")
                    raise no_rights("sagemaker:InvokeEndpoint", "Amazon SageMaker", text)
                yield Streamed(answer)
        except httpx.TransportError as error:
            raise PlaceUnreachableError(
                f"Amazon SageMaker does not answer ({type(error).__name__})."
            ) from None

    def _token(self) -> str:
        """As Amazon's own library makes it: a signed address, good for some minutes. Nothing is
        sent for it (`sagemaker.core.token_generator` 2.34.0, Apache-2.0, describes the form)."""
        from botocore.auth import SigV4QueryAuth  # egress: only makes a signature
        from botocore.awsrequest import AWSRequest  # egress: only holds a question

        request = AWSRequest(
            method="POST",
            url="https://sagemaker.amazonaws.com/",
            headers={"host": "sagemaker.amazonaws.com"},
            params={"Action": "CallWithBearerToken"},
        )
        keys = self._aws.keys()
        SigV4QueryAuth(keys, "sagemaker", self._aws.region, expires=TOKEN_SECONDS).add_auth(request)
        signed = str(request.url).removeprefix("https://") + "&Version=1"
        return f"sagemaker-api-key-{b64encode(signed.encode()).decode()}"

    # --- comparing ---

    def differences(self, copy: Copy, is_cancelled: Cancelled) -> Sequence[str]:
        """Also whether the endpoint still loads these files, with this container."""
        found = self._folder(copy).differences(copy, is_cancelled)
        if ENDPOINT not in copy.things:
            return found
        try:
            endpoint = self._state(copy)
            model = self._call("describe_model", ModelName=copy.things[MODEL])
        except PlaceError as error:
            if not is_gone(error):
                raise
            return [*found, "Amazon SageMaker does not have this endpoint any more."]
        if endpoint["EndpointConfigName"] != copy.things[CONFIG]:
            found.append("The endpoint at Amazon SageMaker runs with other settings now.")
        source = model["PrimaryContainer"].get("ModelDataSource", {}).get("S3DataSource", {})
        if source.get("S3Uri") != self._folder(copy).address:
            found.append("The model at Amazon SageMaker loads its files from another place now.")
        return found

    # --- removing ---

    def remove(self, copy: Copy) -> Sequence[str]:
        """The endpoint goes first, because it costs money for every hour."""
        had_endpoint = ENDPOINT in copy.things
        left = [
            *self._remove_endpoint(copy),
            *self._remove_what_it_runs(copy),
            *self._folder(copy).remove(copy),
        ]
        if had_endpoint:
            left.append(
                "The log of the model server in Amazon CloudWatch, under "
                f"/aws/sagemaker/Endpoints/{copy.name}. It holds no files of the model. The "
                "administrator can delete it there."
            )
        return left

    def _remove_endpoint(self, copy: Copy) -> list[str]:
        return self._remove_one(copy, ENDPOINT, "delete_endpoint", "EndpointName")

    def _remove_what_it_runs(self, copy: Copy) -> list[str]:
        return [
            *self._remove_one(copy, CONFIG, "delete_endpoint_config", "EndpointConfigName"),
            *self._remove_one(copy, MODEL, "delete_model", "ModelName"),
        ]

    def _remove_one(self, copy: Copy, kind: str, call: str, argument: str) -> list[str]:
        if kind not in copy.things:
            return []
        why = attempt(lambda: self._call(call, **{argument: copy.things[kind]}), is_gone)
        if why is not None:
            costs = ", which costs money for every hour" if kind == ENDPOINT else ""
            return [f"The {kind} “{copy.things[kind]}”{costs} ({why})"]
        del copy.things[kind]
        copy.save()
        return []


class Streamed:
    """An answer that is already in the form of OpenAI's interface."""

    def __init__(self, answer: httpx.Response) -> None:
        self._answer = answer
        self.status = answer.status_code
        self.kind = answer.headers.get("content-type", "application/json")

    def pieces(self) -> Iterator[bytes]:
        yield from self._answer.iter_bytes()


def is_gone(error: PlaceError) -> bool:
    """SageMaker calls everything that is not there a wrong input."""
    return error.code_there in {"ValidationException", "ResourceNotFound"} and (
        "ould not find" in error.detail or "does not exist" in error.detail
    )


def environment(copy: Copy, gpus: int) -> dict[str, str]:
    """`SM_VLLM_<NAME>` becomes `--<name>` of vLLM.
    https://aws.github.io/deep-learning-containers/vllm/configuration/"""
    facts = copy.facts
    found = {
        "SM_VLLM_MODEL": FOLDER,
        "SM_VLLM_SERVED_MODEL_NAME": BASE,
        "SM_VLLM_LOAD_FORMAT": "safetensors",
        "SM_VLLM_TENSOR_PARALLEL_SIZE": str(gpus),
        # Nothing from the files of a model is ever installed or run.
        "STANDARD_AUTO_INSTALL_REQ": "false",
        **CLOSED,
    }
    if tokens := most_tokens(facts):
        found["SM_VLLM_MAX_MODEL_LEN"] = str(tokens)
    if facts.is_adapter:
        found |= {
            "SM_VLLM_ENABLE_LORA": "true",
            "SM_VLLM_LORA_MODULES": f"{TUNED}={FOLDER}/{ADAPTER}",
            "SM_VLLM_MAX_LORA_RANK": str(rank_place(facts.adapter_rank)),
        }
    return found


@cache
def _accounts() -> dict[str, str]:
    file = Path(__file__).with_name("sagemaker_images.json")
    found: dict[str, str] = json.loads(file.read_text(encoding="utf-8"))["accounts"]
    return found


def image(region: str) -> str:
    """The container of Amazon, from the store of its own account in this region."""
    if (account := _accounts().get(region)) is None:
        raise RefusedThereError(
            f"Amazon offers no container with vLLM in {region}.",
            next_step="Enter a container of your own for this place, or choose another region.",
        )
    suffix = "amazonaws.com.cn" if region.startswith("cn-") else "amazonaws.com"
    return f"{account}.dkr.ecr.{region}.{suffix}/{IMAGE}"
