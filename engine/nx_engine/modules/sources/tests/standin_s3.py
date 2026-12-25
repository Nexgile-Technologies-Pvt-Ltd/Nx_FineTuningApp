"""A made-up Amazon S3 in the memory of the test: moto, an Apache-2.0 library.

moto checks each signature in the way of Amazon, when ``checks_rights`` is on, and what the
policy of the user allows. It ignores a condition in a policy, so ``allowed_by`` looks at that.
Nothing here ran against a real account, and every name is made up.
"""

from __future__ import annotations

import fnmatch
import io
import json
import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, ClassVar
from urllib.parse import parse_qs, unquote, unquote_to_bytes

import httpx
from moto import settings
from moto.core.models import DEFAULT_ACCOUNT_ID
from moto.iam.models import iam_backends
from moto.moto_server.werkzeug_app import DomainDispatcherApplication, create_backend_app
from moto.s3.models import s3_backends

REGION = "eu-central-1"
BUCKET = "claims-documents"
HOST = f"s3.{REGION}.amazonaws.com"
STS = f"sts.{REGION}.amazonaws.com"
USER = "reader"


class StandInS3:
    """Give ``answer`` to ``FakeEgress(respond=…)``."""

    _app: ClassVar[Any] = None

    def __init__(self) -> None:
        if StandInS3._app is None:
            StandInS3._app = DomainDispatcherApplication(create_backend_app)
        self.store = s3_backends[DEFAULT_ACCOUNT_ID]["aws"]
        self.people = iam_backends[DEFAULT_ACCOUNT_ID]["aws"]
        for before in (self.store, self.people):
            before.reset()
        self.store.create_bucket(BUCKET, REGION)
        self.calls: list[httpx.Request] = []
        self.actions: Counter[str] = Counter()
        self.troubles: list[httpx.Response] = []
        """Answers that come first, instead of the right ones."""
        self.policy: Mapping[str, Any] | None = None

    def put(self, key: str, content: bytes, *, bucket: str = BUCKET, **more: Any) -> None:
        self.store.put_object(bucket, key, content, **more)

    def delete(self, key: str) -> None:
        self.store.delete_object(BUCKET, key)

    def new_user(self, policy: Mapping[str, Any]) -> tuple[str, str]:
        """Returns the keys of a user who has this policy, and nothing else."""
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

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.troubles:
            return self.troubles.pop(0)
        if self.policy is not None and not self._allowed(self.policy, request):
            return error(403, "AccessDenied", "Access Denied")
        return self._ask_moto(request)

    def _allowed(self, policy: Mapping[str, Any], request: httpx.Request) -> bool:
        action, resource, prefix = what_it_needs(request)
        self.actions[action] += 1
        return allowed_by(policy, action, resource, {"s3:prefix": prefix})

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

        content = b"".join(StandInS3._app(environ, start))
        status, headers = started[0]
        stream = httpx.ByteStream(content)
        return httpx.Response(int(status[:3]), headers=list(headers), stream=stream)


def error(status: int, code: str, message: str = "", **more: str) -> httpx.Response:
    parts = "".join(f"<{name}>{text}</{name}>" for name, text in more.items())
    return httpx.Response(
        status,
        text=f"<Error><Code>{code}</Code><Message>{message}</Message>{parts}</Error>",
    )


def what_it_needs(request: httpx.Request) -> tuple[str, str, str]:
    """The action, the resource and the prefix, as Amazon sees a question of the app.

    https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazons3.html"""
    assert request.method == "GET"
    bucket, _, key = unquote(request.url.raw_path.partition(b"?")[0].decode())[1:].partition("/")
    asked = parse_qs(request.url.query.decode(), keep_blank_values=True)
    if key:
        assert not asked, "a question about more than the file itself"
        return "s3:GetObject", f"arn:aws:s3:::{bucket}/{key}", ""
    if not bucket:
        return "s3:ListAllMyBuckets", "*", ""
    assert asked["list-type"] == ["2"]
    return "s3:ListBucket", f"arn:aws:s3:::{bucket}", asked.get("prefix", [""])[0]


def allowed_by(
    policy: Mapping[str, Any], action: str, resource: str, values: Mapping[str, str]
) -> bool:
    """The rules of Amazon for what the policy in the guide uses, and nothing more."""
    for statement in policy["Statement"]:
        assert set(statement) <= {"Sid", "Effect", "Action", "Resource", "Condition"}
        assert statement["Effect"] == "Allow"
        condition = statement.get("Condition", {"StringLike": {}})
        assert set(condition) == {"StringLike"}
        if (
            _fits(statement["Action"], action)
            and _fits(statement["Resource"], resource)
            and all(_fits(wanted, values[name]) for name, wanted in condition["StringLike"].items())
        ):
            return True
    return False


def policies_in(guide: str) -> list[dict[str, Any]]:
    """The policies that the guide offers for copying."""
    return [json.loads(block) for block in re.findall(r"```json\n(.*?)```", guide, re.S)]


def _fits(patterns: str | Sequence[str], text: str) -> bool:
    wanted = [patterns] if isinstance(patterns, str) else patterns
    return any(fnmatch.fnmatchcase(text, pattern.replace("[", "[[]")) for pattern in wanted)
