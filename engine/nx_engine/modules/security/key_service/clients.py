"""How the app lets each kind of key service lock and open the key of the server.

The service never gives its own key away. It gets the key of the server, locks it, and only it can open it
again. Each question says for which server it is, where the service has a place for that. So its own log shows
every use, and a locked key of another server does not open.
"""

from __future__ import annotations

import base64
import binascii
from abc import abstractmethod
from collections.abc import Callable, Mapping
from typing import Any, Final
from urllib.parse import quote

import httpx

from nx_engine.contracts.security import EgressPurpose, SecurityError, VaultUnavailableError
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.key_service.settings import NAMES, KeyServiceSettings, login
from nx_engine.modules.security.vault import clients
from nx_engine.modules.security.vault.settings import Kind

_AZURE_API: Final = "2025-07-01"
_AZURE_WAY: Final = "RSA-OAEP-256"

type Box = Mapping[str, str]
"""A locked key, and what the service needs to open it."""


class KeyServiceRefusedError(SecurityError):
    """The service answered, and it does not open the key: the customer has taken it back."""

    code = "security.key_service_refused"
    status = 503
    title = "The key service says no"
    next_step = "Ask the people who manage the key service."


class KeyClient(clients.Client):
    """`lock` and `open` raise KeyServiceRefusedError, or VaultUnavailableError when there is no answer."""

    purpose = EgressPurpose.KEY_SERVICE

    def __init__(self, settings: KeyServiceSettings, egress: EgressService) -> None:
        super().__init__(settings.name, settings.login, login, egress)
        self.name = settings.name
        self._name = f"The key service ({NAMES[settings.kind]})"
        self._key = settings.key

    def read(self, path: str, field: str | None) -> str:
        raise NotImplementedError("a key service has no passwords")

    def lock(self, content: bytes, server: str) -> Box:
        return self._said(lambda: self._lock(content, server))

    def open(self, box: Box, server: str) -> bytes:
        return self._said(lambda: self._open(box, server))

    def _said[T](self, ask: Callable[[], T]) -> T:
        try:
            return ask()
        except (VaultUnavailableError, KeyServiceRefusedError):
            raise
        except SecurityError as error:  # it does not even let the app in
            raise KeyServiceRefusedError(error.detail) from None

    def _answer(self, answer: httpx.Response, *keys: str) -> str:
        """Every clear answer other than yes is a no. What was no answer at all, `_ask` has found."""
        found = clients._of(answer, *keys)
        if answer.status_code != 200 or not isinstance(found, str):
            raise KeyServiceRefusedError(
                f"{self._name} does not open the key of this server{clients._said(self._why(answer))}."
            )
        return found

    def _why(self, answer: httpx.Response) -> object:
        return ""

    @abstractmethod
    def _lock(self, content: bytes, server: str) -> Box: ...

    @abstractmethod
    def _open(self, box: Box, server: str) -> bytes: ...


class Transit(KeyClient, clients.Hashicorp):
    """https://developer.hashicorp.com/vault/api-docs/secret/transit"""

    def _lock(self, content: bytes, server: str) -> Box:
        body = {"plaintext": _b64(content), "associated_data": _b64(server.encode())}
        return {"locked": self._answer(self._do("encrypt", body), "data", "ciphertext")}

    def _open(self, box: Box, server: str) -> bytes:
        body = {"ciphertext": box["locked"], "associated_data": _b64(server.encode())}
        return _bytes(self._answer(self._do("decrypt", body), "data", "plaintext"))

    def _do(self, what: str, body: Any) -> httpx.Response:
        path = f"{quote(self._settings.mount)}/{what}/{quote(self._key)}"
        return self._with_login(lambda token: self._call("POST", path, token, body))


class AzureKeys(KeyClient, clients.Azure):
    """The key is an RSA key, and it has no place for the name of the server.

    https://learn.microsoft.com/en-us/rest/api/keyvault/keys/unwrap-key/unwrap-key"""

    def _lock(self, content: bytes, server: str) -> Box:
        answer = self._do(f"{self._settings.address}/keys/{self._key}/wrapkey", _url64(content))
        return {"locked": self._answer(answer, "value"), "key": self._answer(answer, "kid")}

    def _open(self, box: Box, server: str) -> bytes:
        # The version is in the address, because only the version that locked it can open it.
        if not box["key"].startswith(f"{self._settings.address}/keys/{self._key}/"):
            raise KeyServiceRefusedError("The key of this server was locked in another vault.")
        return _bytes(self._answer(self._do(f"{box['key']}/unwrapkey", box["locked"]), "value"))

    def _do(self, url: str, value: str) -> httpx.Response:
        return self._with_login(
            lambda token: self._ask(
                "POST", url, params={"api-version": _AZURE_API},
                headers={"Authorization": f"Bearer {token}"}, json={"alg": _AZURE_WAY, "value": value},
            )
        )  # fmt: skip

    def _why(self, answer: httpx.Response) -> object:
        return clients._of(answer, "error", "innererror", "code") or clients._of(
            answer, "error", "code"
        )


class AwsKeys(KeyClient, clients.Aws):
    """https://docs.aws.amazon.com/kms/latest/APIReference/API_Decrypt.html"""

    _DOWN: Final = frozenset(
        {
            "DependencyTimeoutException", "KeyUnavailableException", "KMSInternalException",
            "ThrottlingException", "LimitExceededException",
        }
    )  # fmt: skip

    def _lock(self, content: bytes, server: str) -> Box:
        body = {
            "KeyId": self._key,
            "Plaintext": _b64(content),
            "EncryptionContext": {"server": server},
        }
        return {"locked": self._answer(self._do("Encrypt", body), "CiphertextBlob")}

    def _open(self, box: Box, server: str) -> bytes:
        body = {
            "KeyId": self._key, "CiphertextBlob": box["locked"], "EncryptionContext": {"server": server},
        }  # fmt: skip
        return _bytes(self._answer(self._do("Decrypt", body), "Plaintext"))

    def _do(self, what: str, body: Any) -> httpx.Response:
        answer = self._with_login(
            lambda keys: self._signed(keys, "kms", f"TrentService.{what}", body)
        )
        if (code := clients._aws_code(answer)) in self._DOWN:
            raise VaultUnavailableError(f"{self._name} answered with {code}.")
        return answer

    def _why(self, answer: httpx.Response) -> object:
        return clients._aws_code(answer)


class GoogleKeys(KeyClient, clients.Google):
    """https://docs.cloud.google.com/kms/docs/reference/rest/v1/projects.locations.keyRings.cryptoKeys/decrypt"""

    def _lock(self, content: bytes, server: str) -> Box:
        body = {"plaintext": _b64(content), "additionalAuthenticatedData": _b64(server.encode())}
        answer = self._do("encrypt", body)
        return {"locked": self._answer(answer, "ciphertext"), "key": self._answer(answer, "name")}

    def _open(self, box: Box, server: str) -> bytes:
        body = {"ciphertext": box["locked"], "additionalAuthenticatedData": _b64(server.encode())}
        return _bytes(self._answer(self._do("decrypt", body), "plaintext"))

    def _do(self, what: str, body: Any) -> httpx.Response:
        url = f"{self._settings.address}/v1/{self._key}:{what}"
        return self._with_login(
            lambda token: self._ask(
                "POST", url, headers={"Authorization": f"Bearer {token}"}, json=body
            )
        )

    def _why(self, answer: httpx.Response) -> object:
        return clients._of(answer, "error", "status")


CLIENTS: Final[Mapping[Kind, type[KeyClient]]] = {
    "hashicorp": Transit, "azure": AzureKeys, "aws": AwsKeys, "google": GoogleKeys,
}  # fmt: skip


def version_in(box: Box) -> str:
    """Which version of its key the service used, if it says so: `vault:v3:…`, or the end of a name."""
    if name := box.get("key"):
        return name.rpartition("/")[2]
    parts = box["locked"].split(":")
    return parts[1] if len(parts) == 3 and parts[1].startswith("v") else ""


def _b64(content: bytes) -> str:
    return base64.b64encode(content).decode()


def _url64(content: bytes) -> str:
    return base64.urlsafe_b64encode(content).rstrip(b"=").decode()


def _bytes(text: str) -> bytes:
    """Both ways to write Base64. Azure leaves out the “=” at the end."""
    try:
        return base64.b64decode(text.replace("-", "+").replace("_", "/") + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        raise KeyServiceRefusedError("The key service sent something that is no key.") from None
