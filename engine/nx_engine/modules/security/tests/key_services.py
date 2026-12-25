"""Stand-ins for the key services of a customer. Everything in them is made up.

They answer as the documentation of each service says (the links are in `docs/decisions/E20.9.md`). They do not
prove that the real ones do the same. `test_key_service.py` also asks a real OpenBao, where there is one.
"""

from __future__ import annotations

import base64
import json
import os
import re
from collections.abc import Callable
from typing import Any

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from nx_engine.modules.security.tests import vaults
from nx_engine.modules.security.tests.vaults import APPLICATION, ROLE_ID, TENANT, StandIn

GOOGLE_KEY = "projects/claims-prod/locations/europe-west3/keyRings/nx/cryptoKeys/nx"

FILES: dict[str, dict[str, Any]] = {
    "hashicorp": {
        "address": "https://vault.example.com:8200", "key": "nx", "way": "credential",
        "client_id": ROLE_ID,
    },
    "azure": {
        "address": "https://claims.vault.azure.net", "key": "nx", "way": "credential",
        "tenant": TENANT, "client_id": APPLICATION,
    },
    "aws": {
        "region": "eu-central-1", "key": "alias/nx", "way": "credential",
        "client_id": vaults.ACCESS_KEY,
    },
    "google": {"key": GOOGLE_KEY, "way": "credential"},
}  # fmt: skip


class Keys(StandIn):
    """One key with versions. `taken_back` is what the customer does."""

    def __init__(self) -> None:
        super().__init__()
        self.versions = [AESGCM(os.urandom(32))]
        self.taken_back = False
        self.taken_back_names: set[str] = set()
        self.opened = 0

    def rotate(self) -> None:
        self.versions.append(AESGCM(os.urandom(32)))

    def seal(self, content: bytes, server: bytes) -> tuple[int, bytes]:
        nonce = os.urandom(12)
        return len(self.versions), nonce + self.versions[-1].encrypt(nonce, content, server)

    def unseal(self, version: int, box: bytes, server: bytes) -> bytes | None:
        try:
            found = self.versions[version - 1].decrypt(box[:12], box[12:], server)
        except InvalidTag:
            return None
        self.opened += 1
        return found


class Transit(Keys, vaults.Hashicorp):
    def answer(self, request: httpx.Request) -> httpx.Response:
        found = re.fullmatch(r"/v1/transit/(encrypt|decrypt)/nx", request.url.path)
        token = request.headers.get("x-vault-token", "")
        if not found:
            return super().answer(request)
        if token not in self.tokens and token != self.login:
            return httpx.Response(403, json={"errors": ["permission denied"]})
        if self.taken_back:
            return httpx.Response(403, json={"errors": ["permission denied"]})
        asked = json.loads(request.content)
        server = base64.b64decode(asked["associated_data"])
        if found[1] == "encrypt":
            version, box = self.seal(base64.b64decode(asked["plaintext"]), server)
            text = f"vault:v{version}:{base64.b64encode(box).decode()}"
            return httpx.Response(200, json={"data": {"ciphertext": text, "key_version": version}})
        _, name, text = asked["ciphertext"].split(":")
        content = self.unseal(int(name[1:]), base64.b64decode(text), server)
        if content is None:
            return httpx.Response(400, json={"errors": ["cipher: message authentication failed"]})
        return httpx.Response(200, json={"data": {"plaintext": base64.b64encode(content).decode()}})


class Azure(Keys, vaults.Azure):
    def answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        found = re.fullmatch(r"/keys/nx(?:/(\d+))?/(wrapkey|unwrapkey)", path)
        if request.url.host != "claims.vault.azure.net" or not found:
            return super().answer(request)
        assert request.url.params["api-version"] == "2025-07-01"
        if vaults._bearer(request) not in self.tokens:
            return httpx.Response(401, json={"error": {"code": "Unauthorized", "message": "..."}})
        if self.taken_back:
            error = {"code": "Forbidden", "message": "...", "innererror": {"code": "KeyDisabled"}}
            return httpx.Response(403, json={"error": error})
        asked = json.loads(request.content)
        assert asked["alg"] == "RSA-OAEP-256"
        value = vaults._bytes(asked["value"])
        if found[2] == "wrapkey":
            version, box = self.seal(value, b"")
        else:
            version, content = int(found[1]), self.unseal(int(found[1]), value, b"")
            if content is None:
                return httpx.Response(400, json={"error": {"code": "BadParameter"}})
            box = content
        text = base64.urlsafe_b64encode(box).rstrip(b"=").decode()
        kid = f"https://claims.vault.azure.net/keys/nx/{version}"
        return httpx.Response(200, json={"kid": kid, "value": text})


class Aws(Keys, vaults.Aws):
    service = "kms"

    def answer(self, request: httpx.Request) -> httpx.Response:
        target = request.headers.get("x-amz-target", "")
        if not target.startswith("TrentService."):
            return super().answer(request)
        assert request.url.host == "kms.eu-central-1.amazonaws.com"
        if not self._is_signed(request):
            return vaults._aws_error("InvalidSignatureException")
        if self.taken_back:
            return vaults._aws_error("DisabledException")
        asked = json.loads(request.content)
        assert asked["KeyId"] == "alias/nx"
        server = asked["EncryptionContext"]["server"].encode()
        if target.endswith(".Encrypt"):
            version, box = self.seal(base64.b64decode(asked["Plaintext"]), server)
            blob = base64.b64encode(bytes([version]) + box).decode()
            return httpx.Response(200, json={"CiphertextBlob": blob, "KeyId": "made-up-arn"})
        blob_ = base64.b64decode(asked["CiphertextBlob"])
        content = self.unseal(blob_[0], blob_[1:], server)
        if content is None:
            return vaults._aws_error("InvalidCiphertextException")
        return httpx.Response(200, json={"Plaintext": base64.b64encode(content).decode()})


class Google(Keys, vaults.Google):
    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != "cloudkms.googleapis.com":
            return super().answer(request)
        if vaults._bearer(request) not in self.tokens:
            return httpx.Response(401, json={"error": {"status": "UNAUTHENTICATED"}})
        if self.taken_back:
            return httpx.Response(400, json={"error": {"status": "FAILED_PRECONDITION"}})
        name, _, what = request.url.path.removeprefix("/v1/").partition(":")
        assert name.startswith(GOOGLE_KEY)
        if name in self.taken_back_names:
            return httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED"}})
        asked = json.loads(request.content)
        server = base64.b64decode(asked["additionalAuthenticatedData"])
        if what == "encrypt":
            version, box = self.seal(base64.b64decode(asked["plaintext"]), server)
            text = base64.b64encode(bytes([version]) + box).decode()
            name = f"{name}/cryptoKeyVersions/{version}"
            return httpx.Response(200, json={"name": name, "ciphertext": text})
        blob = base64.b64decode(asked["ciphertext"])
        content = self.unseal(blob[0], blob[1:], server)
        if content is None:
            return httpx.Response(400, json={"error": {"status": "INVALID_ARGUMENT"}})
        return httpx.Response(200, json={"plaintext": base64.b64encode(content).decode()})


KINDS: dict[str, Callable[[], Any]] = {
    "hashicorp": Transit, "azure": Azure, "aws": Aws, "google": Google,
}  # fmt: skip
