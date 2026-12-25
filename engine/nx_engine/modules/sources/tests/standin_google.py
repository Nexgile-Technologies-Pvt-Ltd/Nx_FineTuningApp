"""A made-up Google: the sign-in, and Cloud Storage. Every name is made up, and nothing here ran
against a real account. It answers as the pages of Google and its description for programs say:
https://storage.googleapis.com/$discovery/rest?version=v1
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from typing import Any
from urllib.parse import parse_qs, unquote

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

TOKENS = "oauth2.googleapis.com"
STORAGE = "storage.googleapis.com"
BUCKET = "claims-documents"
PROJECT = "sample-project"
READER = "reader@sample-project.iam.gserviceaccount.com"
CLIENT_ID = "1234-sample.apps.googleusercontent.com"
PERSON = "sample.person@company.example"


@cache
def private_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def key_file(**changes: Any) -> str:
    """What Google Cloud gives out for a service account."""
    pem = private_key().private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return json.dumps(
        {
            "type": "service_account",
            "project_id": PROJECT,
            "private_key_id": "sample-key",
            "private_key": pem.decode(),
            "client_email": READER,
            "token_uri": f"https://{TOKENS}/token",
            **changes,
        },
        indent=2,
    )


@dataclass
class GoogleLogin:
    """Gives out tokens, for a service account and for a person."""

    good_tokens: set[str] = field(default_factory=set)
    asked: list[dict[str, str]] = field(default_factory=list)
    granted: list[str] = field(default_factory=list)
    """The scopes, for each token."""
    error: tuple[str, str] | None = None
    challenge: str = ""
    """What the browser brought along."""
    scopes: str = ""
    left_out: str = ""
    """The person did not tick this box."""

    def answer(self, request: httpx.Request) -> httpx.Response:
        assert (request.method, request.url.path) == ("POST", "/token")
        form = {name: values[0] for name, values in parse_qs(request.content.decode()).items()}
        self.asked.append(form)
        if self.error is not None:
            code, text = self.error
            return httpx.Response(400, json={"error": code, "error_description": text})
        more: dict[str, Any] = {}
        match form["grant_type"]:
            case "urn:ietf:params:oauth:grant-type:jwt-bearer":
                scope = self._check_the_key(form["assertion"])
            case "authorization_code":
                digest = hashlib.sha256(form["code_verifier"].encode()).digest()
                assert base64.urlsafe_b64encode(digest).decode().rstrip("=") == self.challenge
                assert form["redirect_uri"].startswith("http://127.0.0.1:")
                scope = self.scopes.replace(self.left_out, "").strip()
                claims = base64.urlsafe_b64encode(json.dumps({"email": PERSON}).encode())
                more = {"refresh_token": "made-up-refresh", "id_token": f"x.{claims.decode()}.x"}
            case "refresh_token":
                assert form["refresh_token"] == "made-up-refresh"
                scope = self.scopes
            case other:
                raise AssertionError(other)
        token = f"made-up-token-{len(self.asked)}"
        self.good_tokens.add(token)
        self.granted.append(scope)
        return httpx.Response(
            200, json={"access_token": token, "expires_in": 3599, "scope": scope, **more}
        )

    def _check_the_key(self, assertion: str) -> str:
        """As https://developers.google.com/identity/protocols/oauth2/service-account says."""
        signed, _, signature = assertion.rpartition(".")
        head, claims = (json.loads(_decode(part)) for part in signed.split("."))
        private_key().public_key().verify(
            _decode(signature), signed.encode(), padding.PKCS1v15(), hashes.SHA256()
        )
        assert head == {"alg": "RS256", "typ": "JWT", "kid": "sample-key"}
        assert (claims["iss"], claims["aud"]) == (READER, f"https://{TOKENS}/token")
        assert 0 < claims["exp"] - claims["iat"] <= 3600
        return str(claims["scope"])

    def refuses(self, request: httpx.Request) -> httpx.Response | None:
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        return None if token in self.good_tokens else error(401, "authError", "made up")


@dataclass
class Stored:
    content: bytes
    generation: int
    more: Mapping[str, str]


class StandInGoogleStorage:
    """Give ``answer`` to ``FakeEgress(respond=…)``."""

    def __init__(self) -> None:
        self.login = GoogleLogin()
        self.buckets: dict[str, dict[str, Stored]] = {BUCKET: {}}
        self.calls: list[httpx.Request] = []
        self.troubles: list[httpx.Response] = []
        self.page_size = 1000
        self._changes = 1_700_000_000_000_000

    def put(self, key: str, content: bytes, *, bucket: str = BUCKET, **more: str) -> None:
        self._changes += 1
        self.buckets.setdefault(bucket, {})[key] = Stored(content, self._changes, more)

    def delete(self, key: str) -> None:
        del self.buckets[BUCKET][key]

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == TOKENS:
            return self.login.answer(request)
        assert (request.method, request.url.host) == ("GET", STORAGE)
        self.calls.append(request)
        if self.troubles:
            return self.troubles.pop(0)
        refused = self.login.refuses(request)
        if refused is not None:
            return refused
        asked = dict(request.url.params)
        parts = [
            unquote(part)
            for part in request.url.raw_path.partition(b"?")[0].decode().split("/")[4:]
        ]
        if not parts:
            if asked["project"] != PROJECT:
                return error(404, "notFound", "The requested project was not found.")
            return httpx.Response(200, json={"items": [{"name": name} for name in self.buckets]})
        bucket = self.buckets.get(parts[0])
        if bucket is None:
            return error(404, "notFound", "The specified bucket does not exist.")
        assert parts[1] == "o"
        if len(parts) == 2:
            return httpx.Response(200, json=self._list(bucket, asked))
        assert len(parts) == 3, "a “/” in the name has to be written as %2F"
        found = bucket.get(parts[2])
        if found is None:
            return error(404, "notFound", f"No such object: {BUCKET}/{parts[2]}")
        assert asked["alt"] == "media"
        if asked.get("ifGenerationMatch", str(found.generation)) != str(found.generation):
            return error(412, "conditionNotMet", "The condition is not met.")
        if found.more.get("contentEncoding") == "gzip":
            assert request.headers["Accept-Encoding"] == "gzip", "Google would unpack it"
        return httpx.Response(200, stream=httpx.ByteStream(found.content))

    def _list(self, bucket: Mapping[str, Stored], asked: Mapping[str, str]) -> dict[str, Any]:
        prefix, after = asked.get("prefix", ""), asked.get("pageToken", "")
        size = min(int(asked["maxResults"]), self.page_size)
        lines: dict[str, dict[str, str] | None] = {}
        for key in sorted(bucket, key=lambda name: name.encode()):
            if not key.startswith(prefix):
                continue
            rest = key.removeprefix(prefix)
            if "delimiter" in asked and asked["delimiter"] in rest:
                lines[prefix + rest.partition(asked["delimiter"])[0] + asked["delimiter"]] = None
            else:
                found = bucket[key]
                lines[key] = {
                    "name": key,
                    "size": str(len(found.content)),
                    "generation": str(found.generation),
                    "timeCreated": "2026-02-05T08:00:00.123Z",
                }
        waiting = [key for key in lines if not after or key > after]
        page = waiting[:size]
        # Google leaves out what is empty.
        folders = [key for key in page if lines[key] is None]
        answer: dict[str, Any] = {"prefixes": folders} if folders else {}
        if items := [lines[key] for key in page if lines[key] is not None]:
            answer["items"] = items
        if len(waiting) > size:
            answer["nextPageToken"] = page[-1]
        return answer


def error(status: int, reason: str, message: str, **more: Any) -> httpx.Response:
    entry = {"domain": "global", "reason": reason, "message": message}
    found = {"code": status, "message": message, "errors": [entry], **more}
    return httpx.Response(status, json={"error": found})


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
