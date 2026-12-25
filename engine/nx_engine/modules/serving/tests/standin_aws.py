"""A made-up Amazon in the memory of the test: moto, an Apache-2.0 library, for the bucket, the
rights and SageMaker. moto has no imports of Amazon Bedrock and no model that answers, so those
answers are written here, in the form of the documentation of Amazon. Nothing here ran against a
real account, and every name is made up.
"""

from __future__ import annotations

import base64
import io
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, ClassVar
from urllib.parse import parse_qs, unquote, unquote_to_bytes, urlsplit

import httpx
from moto import settings
from moto.core.models import DEFAULT_ACCOUNT_ID
from moto.iam.models import iam_backends
from moto.moto_server.werkzeug_app import DomainDispatcherApplication, create_backend_app
from moto.s3.models import s3_backends
from moto.sagemaker.models import sagemaker_backends

REGION = "eu-central-1"
BUCKET = "models-of-the-customer"
SERVICE_ROLE = f"arn:aws:iam::{DEFAULT_ACCOUNT_ID}:role/reads-the-models"
USER = "nx"
IMPORT = f"arn:aws:bedrock:{REGION}:{DEFAULT_ACCOUNT_ID}:model-import-job/made-up"
MODEL = f"arn:aws:bedrock:{REGION}:{DEFAULT_ACCOUNT_ID}:imported-model/made-up"
MADE_AT = "2026-12-25T12:00:00Z"


class StandInAws:
    """Give ``answer`` to ``FakeEgress(respond=…)``."""

    _app: ClassVar[Any] = None

    def __init__(self) -> None:
        if StandInAws._app is None:
            StandInAws._app = DomainDispatcherApplication(create_backend_app)
        self.store = s3_backends[DEFAULT_ACCOUNT_ID]["aws"]
        self.people = iam_backends[DEFAULT_ACCOUNT_ID]["aws"]
        self.sagemaker = sagemaker_backends[DEFAULT_ACCOUNT_ID][REGION]
        for before in (self.store, self.people, self.sagemaker):
            before.reset()
        self.store.create_bucket(BUCKET, REGION)
        self.calls: list[httpx.Request] = []
        self.states: list[str] = []
        """What an endpoint or an import says about itself first, before it is ready."""
        self.imports: dict[str, dict[str, Any]] = {}
        self.has_model = False
        self.says: Callable[[Mapping[str, Any]], httpx.Response] = hello
        """What the model answers."""

    # --- what is there ---

    def files(self) -> dict[str, bytes]:
        """What is there now, by its name."""
        found: Mapping[str, Any] = self.store.get_bucket(BUCKET).keys
        return {name: found[name].value for name in found if hasattr(found[name], "value")}

    def new_user(self, *statements: dict[str, Any]) -> tuple[str, str]:
        """The keys of a user who may do this, and nothing else."""
        policy = {"Version": "2012-10-17", "Statement": list(statements)}
        self.people.create_user(self.store.partition, USER)
        self.people.put_user_policy(USER, "only-this", json.dumps(policy))
        key = self.people.create_access_key(USER)
        return key.access_key_id, key.secret_access_key

    @contextmanager
    def checks_rights(self) -> Iterator[None]:
        before = settings.INITIAL_NO_AUTH_ACTION_COUNT
        settings.INITIAL_NO_AUTH_ACTION_COUNT = 0
        try:
            yield
        finally:
            settings.INITIAL_NO_AUTH_ACTION_COUNT = before

    # --- answers ---

    def answer(self, request: httpx.Request) -> httpx.Response:
        """As it comes from a network: nobody has read it yet."""
        found = self._answer(request)
        return httpx.Response(
            found.status_code,
            headers=found.headers,
            stream=httpx.ByteStream(found.content if found.is_closed else b"".join(found.stream)),  # type: ignore[arg-type]
        )

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        service = request.url.host.split(".")[0]
        if service == "runtime":
            return self._endpoint(request)
        if service in ("bedrock", "bedrock-runtime"):  # llm: names of a made-up service
            return self._bedrock(service, request)
        answer = self._ask_moto(request)
        if self.states and request.headers.get("x-amz-target") == "SageMaker.DescribeEndpoint":
            now = json.loads(answer.read()) | {"EndpointStatus": self.states.pop(0)}
            if now["EndpointStatus"] == "Failed":
                now["FailureReason"] = "The made-up container ended."
            return httpx.Response(200, json=now)
        return answer

    def _endpoint(self, request: httpx.Request) -> httpx.Response:
        """https://docs.aws.amazon.com/sagemaker/latest/dg/realtime-endpoints-openai-compatible.html"""
        _, kind, name, rest = request.url.path.split("/", 3)
        assert (kind, rest) == ("endpoints", "openai/v1/chat/completions")  # llm: a made-up answer
        if name not in {it.endpoint_name for it in self.sagemaker.endpoints.values()}:
            return httpx.Response(404, json={"message": "Endpoint not found"})
        problem = wrong_token(request.headers.get("authorization", ""))
        if problem:
            return httpx.Response(403, json={"message": problem})
        return self.says(json.loads(request.content))

    def _bedrock(self, service: str, request: httpx.Request) -> httpx.Response:
        """https://docs.aws.amazon.com/bedrock/latest/APIReference/API_CreateModelImportJob.html"""
        path, way = unquote(request.url.path), request.method
        if service == "bedrock-runtime":  # llm: a name of a made-up service
            if path not in (
                f"/model/{MODEL}/invoke",
                f"/model/{MODEL}/invoke-with-response-stream",
            ):
                return aws_error(404, "ResourceNotFoundException", "Could not find this model.")
            return self.says(json.loads(request.content))
        if (way, path) == ("POST", "/model-import-jobs"):
            wanted = json.loads(request.content)
            if wanted["jobName"] in {it["jobName"] for it in self.imports.values()}:
                return aws_error(409, "ConflictException", "This name is in use.")
            job = f"{IMPORT}-{len(self.imports) + 1}"
            self.imports[job] = wanted
            return httpx.Response(201, json={"jobArn": job})
        if way == "GET" and (job := path.removeprefix("/model-import-jobs/")) in self.imports:
            state = self.states.pop(0) if self.states else "Completed"
            self.has_model = self.has_model or state == "Completed"
            wanted = self.imports[job]
            found = {
                "jobArn": job,
                "jobName": wanted["jobName"],
                "importedModelName": wanted["importedModelName"],
                "roleArn": wanted["roleArn"],
                "modelDataSource": wanted["modelDataSource"],
                "status": state,
                "creationTime": MADE_AT,
            }
            if state == "Completed":
                found["importedModelArn"] = MODEL
            if state == "Failed":
                found["failureMessage"] = "The made-up files cannot be read."
            return httpx.Response(200, json=found)
        if path == f"/imported-models/{MODEL}" and self.has_model:
            if way == "DELETE":
                self.has_model = False
                return httpx.Response(200, json={})
            return httpx.Response(
                200, json={"modelArn": MODEL, "modelName": "made-up", "creationTime": MADE_AT}
            )
        if (way, path) == ("GET", "/imported-models"):
            return httpx.Response(200, json={"modelSummaries": []})
        if (way, path) == ("GET", "/model-import-jobs"):
            return httpx.Response(200, json={"modelImportJobSummaries": []})
        return aws_error(404, "ResourceNotFoundException", "This made-up thing is not there.")

    def _ask_moto(self, request: httpx.Request) -> httpx.Response:
        path, _, query = request.url.raw_path.partition(b"?")
        environ = {
            "REQUEST_METHOD": request.method,
            "SCRIPT_NAME": "",
            "PATH_INFO": unquote_to_bytes(path).decode("latin-1"),
            "QUERY_STRING": query.decode(),
            "RAW_URI": request.url.raw_path.decode(),
            "REQUEST_URI": request.url.raw_path.decode(),
            "SERVER_NAME": request.url.host,
            "SERVER_PORT": "443",
            "SERVER_PROTOCOL": "HTTP/1.1",
            "CONTENT_LENGTH": request.headers.get("content-length", ""),
            "CONTENT_TYPE": request.headers.get("content-type", ""),
            "wsgi.url_scheme": "https",
            "wsgi.input": io.BytesIO(request.read()),
            "wsgi.errors": None,
            "wsgi.version": (1, 0),
            "wsgi.multithread": False,
            "wsgi.multiprocess": False,
            "wsgi.run_once": False,
        }
        for name, value in request.headers.items():
            environ[f"HTTP_{name.upper().replace('-', '_')}"] = value
        started: list[tuple[str, Sequence[tuple[str, str]]]] = []

        def start(status: str, headers: Sequence[tuple[str, str]], *_: Any) -> None:
            started.append((status, headers))

        content = b"".join(StandInAws._app(environ, start))
        status, headers = started[0]
        return httpx.Response(
            int(status[:3]), headers=list(headers), stream=httpx.ByteStream(content)
        )


def aws_error(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(status, headers={"x-amzn-errortype": code}, json={"message": message})


def hello(body: Mapping[str, Any]) -> httpx.Response:
    words = {"content": [{"token": "Hello", "logprob": -0.5}]}
    message = {"role": "assistant", "content": "Hello"}
    return httpx.Response(200, json={"choices": [{"message": message, "logprobs": words}]})


def wrong_token(header: str) -> str | None:
    """What Amazon can read in the token: a signed address that is good for some minutes."""
    start = "Bearer sagemaker-api-key-"
    if not header.startswith(start):
        return "This is no token."
    address = urlsplit("https://" + base64.b64decode(header.removeprefix(start)).decode())
    asked = {name: found[0] for name, found in parse_qs(address.query).items()}
    if address.hostname != "sagemaker.amazonaws.com" or asked["Action"] != "CallWithBearerToken":
        return "This token is for something else."
    if f"/{REGION}/sagemaker/aws4_request" not in asked["X-Amz-Credential"]:
        return "This token is for another region."
    if not asked.get("X-Amz-Signature") or int(asked["X-Amz-Expires"]) > 43200:
        return "This token is not signed, or it is good for too long."
    return None
