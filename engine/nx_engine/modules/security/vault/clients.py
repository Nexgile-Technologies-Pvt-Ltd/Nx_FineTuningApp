"""How the app reads one secret from each kind of vault.

Each client logs in when it needs to, keeps the login in memory until shortly before its end, and logs in
again when the vault does not accept it any more. It never keeps the secrets that it reads.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, Final
from urllib.parse import quote
from xml.etree import ElementTree

import httpx

from nx_engine.contracts.security import (
    EgressPurpose,
    EgressRefusedError,
    Secret,
    SecretNotInVaultError,
    VaultRefusedError,
    VaultUnavailableError,
)
from nx_engine.modules.security.egress.service import EgressService
from nx_engine.modules.security.vault.settings import (
    CLOUD_COMPUTER,
    GOOGLE_LOGIN,
    Kind,
    VaultSettings,
    aws_address,
    azure_cloud,
)

TIME_LIMIT: Final = 5.0
"""Seconds for each step of a request (proposed)."""
_LONGEST_LOGIN: Final = 3600.0
_USED_UP: Final = 0.8
"""A login is renewed after this part of its time."""
KUBERNETES_TOKEN: Final = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")
_AZURE_API: Final = "2025-07-01"
_CODE: Final = re.compile(r"[A-Za-z][A-Za-z0-9_.]{1,79}")


class LoginRefusedError(VaultRefusedError):
    """The vault does not let the app in at all, so nothing in it can be read."""

    next_step = (
        "Ask an admin of this app to correct the login under Security, “Passwords and keys”."
    )


@dataclass(frozen=True, slots=True)
class _Login:
    token: Any
    until: float


class Client(ABC):
    purpose: ClassVar[EgressPurpose] = EgressPurpose.VAULT

    def __init__(
        self,
        name: str,
        settings: VaultSettings,
        credential: Callable[[], Secret],
        egress: EgressService,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._name = f"The vault “{name}”"
        self._settings = settings
        self._credential = credential
        self._http = egress.client(self.purpose, timeout=TIME_LIMIT)
        self._clock = clock
        self._login: _Login | None = None

    def close(self) -> None:
        self._http.close()

    def forget_login(self) -> None:
        self._login = None

    @abstractmethod
    def read(self, path: str, field: str | None) -> str:
        """Raises VaultUnavailableError, VaultRefusedError or SecretNotInVaultError."""

    @abstractmethod
    def _log_in(self) -> tuple[Any, float]:
        """The login, and for how many seconds it is good."""

    def _refuses_login(self, answer: httpx.Response) -> bool:
        return answer.status_code in {401, 403}

    def _with_login(self, send: Callable[[Any], httpx.Response]) -> httpx.Response:
        """The login can end early, for example when an admin of the vault takes it back. So a refusal
        with an earlier login counts only when a new login is refused too."""
        before = self._login
        if before and self._clock() < before.until:
            answer = send(before.token)
            if not self._refuses_login(answer):
                return answer
        self._login = None
        token, seconds = self._log_in()
        self._login = _Login(token, self._clock() + min(seconds, _LONGEST_LOGIN) * _USED_UP)
        return send(token)

    def _ask(self, method: str, url: str, **more: Any) -> httpx.Response:
        try:
            answer = self._http.request(method, url, **more)
        except EgressRefusedError as error:
            raise VaultUnavailableError(error.detail, next_step=error.next_step) from None
        except httpx.TimeoutException:
            raise VaultUnavailableError(f"{self._name} did not answer in time.") from None
        except httpx.HTTPError as error:
            why = "Its certificate is not valid. " if "CERTIFICATE_VERIFY" in str(error) else ""
            raise VaultUnavailableError(
                f"The app cannot reach {self._its}. {why}".strip()
            ) from None
        if answer.is_redirect:
            # Not followed: the login would go to an address that nobody has allowed.
            raise VaultUnavailableError(
                f"{self._name} sends the app on to another address.",
                next_step="Enter the address behind which the vault answers itself.",
            )
        if answer.status_code >= 500 or answer.status_code == 429:
            raise VaultUnavailableError(f"{self._name} answered with HTTP {answer.status_code}.")
        return answer

    @property
    def _its(self) -> str:
        return self._name[0].lower() + self._name[1:]

    def _login_refused(self, code: str = "") -> LoginRefusedError:
        return LoginRefusedError(
            f"{self._name} does not accept the login of this app{_said(code)}."
        )

    def _path_refused(self, path: str, code: str = "") -> VaultRefusedError:
        return VaultRefusedError(f"{self._name} does not let this app read “{path}”{_said(code)}.")

    def _missing(self, path: str) -> SecretNotInVaultError:
        return SecretNotInVaultError(f"{self._name} has no secret “{path}”.")

    def _field(self, text: str, path: str, field: str | None) -> str:
        """For the vaults that keep one text for each secret. Many teams put JSON into it."""
        if field is None:
            return text
        try:
            fields = json.loads(text)
        except ValueError:
            fields = None
        if not isinstance(fields, dict):
            raise SecretNotInVaultError(
                f"The secret “{path}” has no fields. It is one text.",
                next_step=f"Leave out “#{field}” at the end of the reference.",
            )
        return self._pick(fields, path, field)

    def _pick(self, fields: Mapping[str, Any], path: str, field: str | None) -> str:
        names = ", ".join(f"“{name}”" for name in list(fields)[:10])
        if field is None:
            if len(fields) != 1:
                raise SecretNotInVaultError(
                    f"The secret “{path}” has these fields: {names}. The reference does not say which "
                    "one it means.",
                    next_step="Add “#” and the name of the field to the reference.",
                )
            field = next(iter(fields))
        if fields.get(field) is None:
            raise SecretNotInVaultError(f"The secret “{path}” has no field “{field}”.")
        value = fields[field]
        return value if isinstance(value, str) else json.dumps(value)


class Hashicorp(Client):
    """HashiCorp Vault and OpenBao, with the secrets engine KV.

    https://developer.hashicorp.com/vault/api-docs/secret/kv/kv-v2"""

    def read(self, path: str, field: str | None) -> str:
        it = self._settings
        middle = "/data/" if it.version == 2 else "/"
        url = f"{quote(it.mount)}{middle}{quote(path)}"
        answer = self._with_login(lambda token: self._call("GET", url, token))
        if answer.status_code == 404:  # also when its last version was deleted
            raise self._missing(path)
        if answer.status_code != 200:
            raise self._path_refused(path)
        fields = _of(answer, "data", *(["data"] if it.version == 2 else []))
        if not isinstance(fields, dict) or not fields:
            raise self._missing(path)
        return self._pick(fields, path, field)

    def _call(self, method: str, path: str, token: str | None, body: Any = None) -> httpx.Response:
        headers = {"X-Vault-Request": "true"}
        if token:
            headers["X-Vault-Token"] = token
        if self._settings.namespace:
            headers["X-Vault-Namespace"] = self._settings.namespace
        return self._ask(method, f"{self._settings.address}/v1/{path}", headers=headers, json=body)

    def _log_in(self) -> tuple[Any, float]:
        it = self._settings
        if it.way == "token":
            return self._with_a_token()
        if it.way == "credential":
            # https://developer.hashicorp.com/vault/api-docs/auth/approle
            body = {"role_id": it.client_id, "secret_id": self._credential().reveal()}
        else:
            # https://developer.hashicorp.com/vault/api-docs/auth/kubernetes
            body = {"role": it.role, "jwt": self._from_the_cluster()}
        answer = self._call("POST", f"auth/{quote(it.login_path)}/login", None, body)
        token = _of(answer, "auth", "client_token")
        if answer.status_code != 200 or not isinstance(token, str):
            raise self._login_refused()
        return token, _seconds(_of(answer, "auth", "lease_duration"))

    def _with_a_token(self) -> tuple[Any, float]:
        """A token has an end too. The app moves it when the vault lets it, so nobody has to think of it.

        https://developer.hashicorp.com/vault/api-docs/auth/token"""
        token = self._credential().reveal()
        answer = self._call("GET", "auth/token/lookup-self", token)
        if answer.status_code != 200:
            raise LoginRefusedError(
                f"{self._name} does not accept the token of this app.",
                next_step="Make a new token. Its policies have to let it look itself up, as the policy "
                "“default” does.",
            )
        if "root" in (_of(answer, "data", "policies") or ()):
            raise LoginRefusedError(
                "This is a root token. It opens the whole vault, so the app does not use it.",
                next_step="Make a token whose policy lets it read only what this app needs.",
            )
        left, whole = (_of(answer, "data", key) or 0 for key in ("ttl", "creation_ttl"))
        if _of(answer, "data", "renewable") and left < whole / 2:
            self._call("POST", "auth/token/renew-self", token, {})
        return token, _seconds(left / 3)

    def _from_the_cluster(self) -> str:
        try:
            return KUBERNETES_TOKEN.read_text("utf-8").strip()
        except OSError:
            raise LoginRefusedError(
                "This app does not run in a Kubernetes cluster, or the cluster does not tell it who it is.",
                next_step="Choose another login for this vault, or give the pod a service account.",
            ) from None


class Azure(Client):
    """https://learn.microsoft.com/en-us/rest/api/keyvault/secrets/get-secret/get-secret"""

    def read(self, path: str, field: str | None) -> str:
        url = f"{self._settings.address}/secrets/{path}"
        answer = self._with_login(
            lambda token: self._ask(
                "GET", url, params={"api-version": _AZURE_API},
                headers={"Authorization": f"Bearer {token}"},
            )
        )  # fmt: skip
        if answer.status_code == 404:
            raise self._missing(path)
        value = _of(answer, "value")
        if answer.status_code != 200 or not isinstance(value, str):
            raise self._path_refused(path, _of(answer, "error", "code"))
        return self._field(value, path, field)

    def _log_in(self) -> tuple[Any, float]:
        it, cloud = self._settings, azure_cloud(self._settings.address)
        assert cloud is not None
        file = os.environ.get("AZURE_FEDERATED_TOKEN_FILE")
        if it.way == "computer" and not file:
            return self._of_this_computer(cloud.resource)
        body = {"scope": f"{cloud.resource}/.default", "grant_type": "client_credentials"}
        tenant = it.tenant or os.environ.get("AZURE_TENANT_ID", "")
        body["client_id"] = it.client_id or os.environ.get("AZURE_CLIENT_ID", "")
        if it.way == "credential":
            body["client_secret"] = self._credential().reveal()
        else:
            # https://azure.github.io/azure-workload-identity/docs/installation/mutating-admission-webhook.html
            body["client_assertion_type"] = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
            body["client_assertion"] = self._read_file(str(file))
        # https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-client-creds-grant-flow
        answer = self._ask(
            "POST", f"{cloud.login}/{quote(tenant, safe='')}/oauth2/v2.0/token", data=body
        )
        return self._token_in(answer)

    def _of_this_computer(self, resource: str) -> tuple[Any, float]:
        """https://learn.microsoft.com/en-us/entra/identity/managed-identities-azure-resources/how-to-use-vm-token"""
        asked = {"api-version": "2018-02-01", "resource": resource}
        if self._settings.client_id:
            asked["client_id"] = self._settings.client_id
        url = f"{CLOUD_COMPUTER}/metadata/identity/oauth2/token"
        return self._token_in(self._ask("GET", url, params=asked, headers={"Metadata": "true"}))

    def _token_in(self, answer: httpx.Response) -> tuple[Any, float]:
        token = _of(answer, "access_token")
        if answer.status_code != 200 or not isinstance(token, str):
            number = re.search(r"AADSTS\d+", str(_of(answer, "error_description")))
            raise self._login_refused(number[0] if number else _of(answer, "error"))
        return token, _seconds(_of(answer, "expires_in"))

    def _read_file(self, file: str) -> str:
        try:
            return Path(file).read_text("utf-8").strip()
        except OSError:
            raise self._login_refused() from None


class Aws(Client):
    """https://docs.aws.amazon.com/secretsmanager/latest/apireference/API_GetSecretValue.html"""

    _LOGIN: Final = frozenset(
        {
            "UnrecognizedClientException", "InvalidSignatureException", "ExpiredTokenException",
            "InvalidClientTokenId", "IncompleteSignature", "MissingAuthenticationToken",
        }
    )  # fmt: skip
    _GONE: Final = frozenset({"ResourceNotFoundException", "InvalidRequestException"})
    """The second one: somebody has marked it for deletion."""

    def read(self, path: str, field: str | None) -> str:
        answer = self._with_login(lambda keys: self._get(keys, path))
        code = _aws_code(answer)
        if code in self._GONE:
            raise self._missing(path)
        if code in self._LOGIN:
            raise self._login_refused(code)
        if code in {"ThrottlingException", "InternalServiceError"}:
            raise VaultUnavailableError(f"{self._name} answered with {code}.")
        if answer.status_code != 200:
            raise self._path_refused(path, code)
        text = _of(answer, "SecretString")
        if not isinstance(text, str):
            text = _decoded(_of(answer, "SecretBinary"))
        if text is None:
            raise SecretNotInVaultError(f"The secret “{path}” is not a text.")
        return self._field(text, path, field)

    def _refuses_login(self, answer: httpx.Response) -> bool:
        return _aws_code(answer) in self._LOGIN

    def _get(self, keys: tuple[str, str, str | None], path: str) -> httpx.Response:
        return self._signed(
            keys, "secretsmanager", "secretsmanager.GetSecretValue", {"SecretId": path}
        )

    def _signed(
        self, keys: tuple[str, str, str | None], service: str, target: str, asked: Any
    ) -> httpx.Response:
        from botocore.auth import SigV4Auth  # egress: only makes a signature
        from botocore.awsrequest import AWSRequest  # egress: only holds a question
        from botocore.credentials import Credentials  # egress: only holds three texts

        url, body = f"{self._settings.address}/", json.dumps(asked)
        question = AWSRequest(
            method="POST", url=url, data=body,
            headers={
                "Content-Type": "application/x-amz-json-1.1",
                "X-Amz-Target": target,
            },
        )  # fmt: skip
        SigV4Auth(Credentials(*keys), service, self._settings.region).add_auth(question)
        return self._ask("POST", url, content=body, headers=dict(question.headers.items()))

    def _log_in(self) -> tuple[Any, float]:
        if self._settings.way == "credential":
            return (self._settings.client_id, self._credential().reveal(), None), _LONGEST_LOGIN
        role, file = (os.environ.get(it) for it in ("AWS_ROLE_ARN", "AWS_WEB_IDENTITY_TOKEN_FILE"))
        try:
            token = Path(file).read_text("utf-8").strip() if role and file else ""
        except OSError:
            token = ""
        if not token:
            raise LoginRefusedError(
                "AWS does not tell this app who it is. The service account of the pod has no role.",
                next_step="Give it an IAM role, or choose the login with an access key.",
            )
        # https://docs.aws.amazon.com/STS/latest/APIReference/API_AssumeRoleWithWebIdentity.html
        answer = self._ask(
            "POST", f"{aws_address('sts', self._settings.region)}/",
            data={
                "Action": "AssumeRoleWithWebIdentity", "Version": "2011-06-15", "RoleArn": role,
                "RoleSessionName": "nx-finetuningapp", "WebIdentityToken": token,
            },
        )  # fmt: skip
        found = _xml(answer)
        if answer.status_code != 200 or "SecretAccessKey" not in found:
            raise self._login_refused(found.get("Code", ""))
        ends = datetime.fromisoformat(found["Expiration"])
        keys = (found["AccessKeyId"], found["SecretAccessKey"], found["SessionToken"])
        return keys, max((ends - datetime.now(UTC)).total_seconds(), 0.0)


class Google(Client):
    """https://docs.cloud.google.com/secret-manager/docs/reference/rest/v1/projects.secrets.versions/access"""

    def read(self, path: str, field: str | None) -> str:
        it = self._settings
        url = f"{it.address}/v1/projects/{it.google_project}/secrets/{path}/versions/latest:access"
        answer = self._with_login(
            lambda token: self._ask("GET", url, headers={"Authorization": f"Bearer {token}"})
        )
        code = _of(answer, "error", "status")
        if (
            answer.status_code == 404 or code == "FAILED_PRECONDITION"
        ):  # its last version is switched off
            raise self._missing(path)
        if answer.status_code == 401:
            raise self._login_refused(code)
        if answer.status_code != 200:
            raise self._path_refused(path, code)
        text = _decoded(_of(answer, "payload", "data"))
        if text is None:
            raise SecretNotInVaultError(f"The secret “{path}” is not a text.")
        return self._field(text, path, field)

    def _log_in(self) -> tuple[Any, float]:
        if self._settings.way == "credential":
            body = {
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": _google_ticket(self._credential().reveal(), int(time.time())),
            }
            answer = self._ask("POST", GOOGLE_LOGIN, data=body)
        else:
            # https://docs.cloud.google.com/compute/docs/access/authenticate-workloads
            url = f"{CLOUD_COMPUTER}/computeMetadata/v1/instance/service-accounts/default/token"
            answer = self._ask("GET", url, headers={"Metadata-Flavor": "Google"})
        token = _of(answer, "access_token")
        if answer.status_code != 200 or not isinstance(token, str):
            raise self._login_refused(_of(answer, "error"))
        return token, _seconds(_of(answer, "expires_in"))


CLIENTS: Final[Mapping[Kind, type[Client]]] = {
    "hashicorp": Hashicorp, "azure": Azure, "aws": Aws, "google": Google,
}  # fmt: skip


def _google_ticket(account: str, now: int) -> str:
    """https://developers.google.com/identity/protocols/oauth2/service-account"""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    try:
        found = json.loads(account)
        key = serialization.load_pem_private_key(found["private_key"].encode(), None)
        head = {"alg": "RS256", "typ": "JWT", "kid": found["private_key_id"]}
        claims = {
            "iss": found["client_email"], "aud": GOOGLE_LOGIN, "iat": now, "exp": now + 3600,
            "scope": "https://www.googleapis.com/auth/cloud-platform",
        }  # fmt: skip
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise LoginRefusedError(
            "This is not the key of a service account in Google Cloud.",
            next_step="Paste the whole JSON file that Google Cloud gives for the key.",
        ) from None
    text = b".".join(_url64(json.dumps(it).encode()) for it in (head, claims))
    signature = key.sign(text, padding.PKCS1v15(), hashes.SHA256())
    return (text + b"." + _url64(signature)).decode()


def _url64(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def _of(answer: httpx.Response, *keys: str) -> Any:
    """One value in the JSON of the answer, or None."""
    try:
        found = answer.json()
    except ValueError:
        return None
    for key in keys:
        found = found.get(key) if isinstance(found, dict) else None
    return found


def _said(code: object) -> str:
    """Only a short code. The rest of what a server answers could be anything."""
    return f" ({code})" if isinstance(code, str) and _CODE.fullmatch(code) else ""


def _seconds(value: object) -> float:
    """How long a login is good. 0 in HashiCorp Vault means that it has no end."""
    try:
        return float(value) or _LONGEST_LOGIN  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 60.0


def _decoded(text: object) -> str | None:
    try:
        return base64.b64decode(text, validate=True).decode() if isinstance(text, str) else None
    except (binascii.Error, UnicodeDecodeError):
        return None


def _aws_code(answer: httpx.Response) -> str:
    if answer.status_code == 200:
        return ""
    return str(_of(answer, "__type") or "").rpartition("#")[2]


def _xml(answer: httpx.Response) -> dict[str, str]:
    """Every text in the answer of STS, by the name of its element."""
    if b"<!" in answer.content:  # no document type, so no entities
        return {}
    try:
        root = ElementTree.fromstring(answer.content)  # noqa: S314 - it has no entities
    except ElementTree.ParseError:
        return {}
    return {it.tag.rpartition("}")[2]: it.text or "" for it in root.iter()}
