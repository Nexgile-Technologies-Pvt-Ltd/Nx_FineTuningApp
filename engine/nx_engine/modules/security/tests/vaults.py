"""Stand-ins for the vaults of a customer. Everything in them is made up.

They answer as the documentation of each vault says (the links are in `docs/decisions/E20.8.md`). They do not
prove that the real ones do the same.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote

import httpx
import pytest
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

ROLE_ID, LOGIN = "made-up-role-id", "made-up-login-c41f"
TENANT, APPLICATION = "11111111-2222-3333-4444-555555555555", "66666666-7777-8888-9999-000000000000"
ACCESS_KEY = "AKIAMADEUPMADEUP0"
FROM_THE_CLUSTER = "made-up-token-of-the-pod"
CLOUD = "169.254.169.254"


class StandIn:
    """`secrets` is what the vault has. The rest plays what can go wrong."""

    def __init__(self) -> None:
        self.secrets: dict[str, Any] = {}
        self.forbidden: set[str] = set()
        self.is_down = False
        self.login = LOGIN
        self.tokens: set[str] = set()
        self.logins = 0
        self.reads = 0
        self.asked: list[httpx.Request] = []

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        if self.is_down:
            return httpx.Response(503, json={"errors": ["Vault is sealed"]})
        return self.answer(request)

    def answer(self, request: httpx.Request) -> httpx.Response:
        raise NotImplementedError

    def new_token(self) -> str:
        self.logins += 1
        token = f"made-up-session-{self.logins}"
        self.tokens.add(token)
        return token


def _form(request: httpx.Request) -> dict[str, str]:
    return {name: values[0] for name, values in parse_qs(request.content.decode()).items()}


def _bearer(request: httpx.Request) -> str:
    return str(request.headers.get("authorization", "")).removeprefix("Bearer ")


class Hashicorp(StandIn):
    """KV version 2 at `secret`, version 1 at `old`."""

    def __init__(self) -> None:
        super().__init__()
        self.lease = 3600
        self.token_facts: dict[str, Any] = {
            "ttl": 3000,
            "creation_ttl": 3600,
            "renewable": True,
            "policies": ["claims"],
        }
        self.renewed = 0

    def answer(self, request: httpx.Request) -> httpx.Response:
        path, token = (
            unquote(request.url.raw_path.decode()),
            request.headers.get("x-vault-token", ""),
        )
        if found := re.fullmatch(r"/v1/auth/([\w/-]+)/login", path):
            body = json.loads(request.content)
            good: dict[str, Any] = {
                "approle": {"role_id": ROLE_ID, "secret_id": self.login},
                "kubernetes": {"role": "nx", "jwt": FROM_THE_CLUSTER},
            }
            if body != good.get(found[1]):
                return httpx.Response(400, json={"errors": ["invalid role or secret ID"]})
            auth = {"client_token": self.new_token(), "lease_duration": self.lease}
            return httpx.Response(200, json={"auth": auth})
        if token not in self.tokens and token != self.login:
            return httpx.Response(403, json={"errors": ["permission denied"]})
        if path == "/v1/auth/token/lookup-self":
            return httpx.Response(200, json={"data": self.token_facts})
        if path == "/v1/auth/token/renew-self":
            self.renewed += 1
            return httpx.Response(200, json={"auth": {}})
        self.reads += 1
        found = re.fullmatch(r"/v1/(secret/data|old)/(.+)", path)
        assert found, path
        if found[2] in self.forbidden:
            return httpx.Response(403, json={"errors": ["permission denied"]})
        if found[2] not in self.secrets:
            return httpx.Response(404, json={"errors": []})
        fields = self.secrets[found[2]]
        return httpx.Response(200, json={"data": {"data": fields} if found[1] != "old" else fields})


class Azure(StandIn):
    def answer(self, request: httpx.Request) -> httpx.Response:
        host, form = request.url.host, _form(request)
        if host == "login.microsoftonline.com":
            assert request.url.path == f"/{TENANT}/oauth2/v2.0/token"
            assert form["scope"] == "https://vault.azure.net/.default"
            is_good = form["client_id"] == APPLICATION and (
                form.get("client_secret") == self.login
                or form.get("client_assertion") == FROM_THE_CLUSTER
            )
            if not is_good:
                says = "AADSTS7000215: Invalid client secret provided. Trace ID: made-up"
                return httpx.Response(
                    401, json={"error": "invalid_client", "error_description": says}
                )
            return httpx.Response(200, json={"access_token": self.new_token(), "expires_in": 3599})
        if host == CLOUD:
            assert request.headers["metadata"] == "true"
            assert request.url.params["resource"] == "https://vault.azure.net"
            return httpx.Response(
                200, json={"access_token": self.new_token(), "expires_in": "3599"}
            )
        if _bearer(request) not in self.tokens:
            return httpx.Response(401, json={"error": {"code": "Unauthorized", "message": "..."}})
        name = request.url.path.removeprefix("/secrets/")
        if name in self.forbidden:
            return httpx.Response(403, json={"error": {"code": "Forbidden", "message": "..."}})
        if name not in self.secrets:
            return httpx.Response(404, json={"error": {"code": "SecretNotFound", "message": "..."}})
        return httpx.Response(200, json={"value": _text(self.secrets[name]), "id": "made-up"})


class Aws(StandIn):
    service = "secretsmanager"

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.host.startswith("sts."):
            form = _form(request)
            if form["WebIdentityToken"] != FROM_THE_CLUSTER:
                return httpx.Response(
                    400, text=_STS.format("<Error><Code>InvalidIdentityToken</Code></Error>")
                )
            ends = datetime.now(UTC) + timedelta(hours=1)
            keys = (
                f"<Credentials><AccessKeyId>{ACCESS_KEY}</AccessKeyId><SecretAccessKey>{self.login}"
                f"</SecretAccessKey><SessionToken>{self.new_token()}</SessionToken>"
                f"<Expiration>{ends:%Y-%m-%dT%H:%M:%SZ}</Expiration></Credentials>"
            )
            return httpx.Response(200, text=_STS.format(keys))
        if not self._is_signed(request):
            return _aws_error("InvalidSignatureException")
        session = request.headers.get("x-amz-security-token")
        if session and session not in self.tokens:
            return _aws_error("ExpiredTokenException")
        assert request.headers["x-amz-target"] == "secretsmanager.GetSecretValue"
        name = json.loads(request.content)["SecretId"]
        if name in self.forbidden:
            return _aws_error("AccessDeniedException")
        if name not in self.secrets:
            return _aws_error("com.amazonaws.secretsmanager#ResourceNotFoundException")
        value = self.secrets[name]
        if isinstance(value, bytes):
            return httpx.Response(200, json={"SecretBinary": base64.b64encode(value).decode()})
        return httpx.Response(200, json={"SecretString": _text(value)})

    def _is_signed(self, request: httpx.Request) -> bool:
        """Sign again what arrived, and compare. So a change on the way would show."""
        said = request.headers["authorization"]
        named = re.search(r"SignedHeaders=([^,]+)", said)
        assert named
        headers = {it: request.headers[it] for it in named[1].split(";") if it != "host"}
        again = AWSRequest(
            method="POST", url=str(request.url), data=request.content, headers=headers
        )
        again.context["timestamp"] = request.headers["x-amz-date"]
        signer = SigV4Auth(Credentials(ACCESS_KEY, self.login), self.service, "eu-central-1")
        signature = signer.signature(
            signer.string_to_sign(again, signer.canonical_request(again)), again
        )
        return f"Credential={ACCESS_KEY}/" in said and said.endswith(f"Signature={signature}")


_STS = '<R xmlns="https://sts.amazonaws.com/doc/2011-06-15/">{}</R>'


def _aws_error(kind: str) -> httpx.Response:
    return httpx.Response(400, json={"__type": kind, "message": "..."})


class Google(StandIn):
    def __init__(self) -> None:
        super().__init__()
        self._key = rsa.generate_private_key(65537, 2048)
        pem = self._key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode()
        self.login = json.dumps(
            {
                "type": "service_account", "client_email": "nx@made-up.example", "private_key": pem,
                "private_key_id": "made-up", "token_uri": "https://evil.example/token",
            }
        )  # fmt: skip

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            head, claims, signature = _form(request)["assertion"].split(".")
            self._key.public_key().verify(
                _bytes(signature), f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()
            )
            said = json.loads(_bytes(claims))
            assert said["aud"] == "https://oauth2.googleapis.com/token"
            assert said["iss"] == "nx@made-up.example"
            assert 0 < said["exp"] - said["iat"] <= 3600
            return httpx.Response(200, json={"access_token": self.new_token(), "expires_in": 3599})
        if request.url.host == CLOUD:
            assert request.headers["metadata-flavor"] == "Google"
            return httpx.Response(200, json={"access_token": self.new_token(), "expires_in": 3599})
        if _bearer(request) not in self.tokens:
            return httpx.Response(401, json={"error": {"status": "UNAUTHENTICATED"}})
        found = re.fullmatch(
            r"/v1/projects/claims-prod/secrets/([\w-]+)/versions/latest:access", request.url.path
        )
        assert found, request.url.path
        if found[1] in self.forbidden:
            return httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED"}})
        if found[1] not in self.secrets:
            return httpx.Response(404, json={"error": {"status": "NOT_FOUND"}})
        data = base64.b64encode(_text(self.secrets[found[1]]).encode()).decode()
        return httpx.Response(200, json={"payload": {"data": data}})


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value)


def _bytes(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class RealVault:
    """OpenBao is the open version of HashiCorp Vault. `NX_OPENBAO` says where its program is."""

    def __init__(self, address: str) -> None:
        self.address = address

    def __call__(self, method: str, path: str, body: Any = None) -> Any:
        answer = httpx.request(  # egress: a program on this computer
            method, f"{self.address}/v1/{path}", json=body, trust_env=False,
            headers={"X-Vault-Token": "made-up-root"},
        )  # fmt: skip
        assert answer.is_success, answer.text
        return answer.json() if answer.content else None


@contextmanager
def real_vault(folder: Path) -> Iterator[RealVault]:
    program = os.environ.get("NX_OPENBAO") or shutil.which("bao")
    if not program:
        pytest.skip("OpenBao is not on this computer")
    with socket.create_server(("127.0.0.1", 0)) as free:  # egress: only looks for a free port
        address = f"127.0.0.1:{free.getsockname()[1]}"
    server = subprocess.Popen(
        [program, "server", "-dev", "-dev-root-token-id=made-up-root", f"-dev-listen-address={address}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=os.environ | {"HOME": str(folder)},
    )  # fmt: skip
    ask = RealVault(f"http://{address}")
    try:
        for _ in range(100):
            try:
                ask("GET", "sys/health")
                break
            except (httpx.HTTPError, AssertionError):
                time.sleep(0.1)
        yield ask
    finally:
        server.kill()
        server.wait()


KINDS: dict[str, Callable[[], StandIn]] = {
    "hashicorp": Hashicorp, "azure": Azure, "aws": Aws, "google": Google,
}  # fmt: skip
