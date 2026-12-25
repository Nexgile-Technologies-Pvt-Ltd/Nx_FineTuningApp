"""A small client for the Kubernetes API: only the calls that this module needs.

The official client brings about 60 classes for each version of Kubernetes and its own HTTP
library. These are five kinds of requests with JSON
(https://kubernetes.io/docs/reference/using-api/api-concepts/).
"""

from __future__ import annotations

import json
import ssl
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, contextmanager, suppress
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from nx_engine.contracts.compute import ClusterAddress, ComputeError, TargetUnreachableError
from nx_engine.contracts.security import (
    EgressPurpose,
    EgressRefusedError,
    OpenConnection,
    Security,
)
from nx_engine.modules.compute.cluster.settings import ClusterSettings

MANAGER = "nx-finetuning"
"""The name under which Kubernetes keeps who set which field."""
_SECONDS = 15.0
_LOOK_AGAIN_SECONDS = 60.0
"""When nobody answers, the app looks the address up again after this long (proposed)."""

Thing = dict[str, Any]


class ClusterUnreachableError(TargetUnreachableError):
    code = "compute.cluster_unreachable"
    next_step = "Ask the administrator whether the Kubernetes API of the cluster works."


class ClusterRightsError(ComputeError):
    code = "compute.cluster_rights"
    next_step = "Ask the administrator of the cluster to give this server the rights for runs."


class QueueMissingError(ComputeError):
    """Kueue is not installed, or its version is too old."""

    code = "compute.cluster_without_kueue"
    next_step = "Ask the administrator of the cluster to install Kueue 0.21 or later."


class RefusedByClusterError(ComputeError):
    """Kubernetes did not accept it."""

    code = "compute.cluster_refused"

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"The cluster did not accept a request of the app: {detail[:300]}")
        self.status = status


KUEUE = "/apis/kueue.x-k8s.io/v1beta2"


@dataclass(frozen=True, slots=True)
class Reply:
    """What a program in a pod answers, while it still arrives."""

    _answer: httpx.Response
    _connection: OpenConnection

    @property
    def status(self) -> int:
        return self._answer.status_code

    @property
    def headers(self) -> Mapping[str, str]:
        return dict(self._answer.headers)

    def pieces(self) -> Iterator[bytes]:
        for piece in self._answer.iter_bytes():
            self._connection.count(received=len(piece))
            yield piece


class KubeClient:
    """For all threads. A thread of its own does the work, because `security.egress` allows a
    connection only to the thread that asked for it."""

    def __init__(
        self,
        api: str,
        security: Callable[[], Security],
        *,
        token: Callable[[], str],
        certificates: Callable[[], ssl.SSLContext],
        purpose: EgressPurpose,
        note: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """`transport` replaces the cluster, for tests. `note` stands beside the address on the
        screen of the allowed connections."""
        self._api = api
        self._security = security
        self._token = token
        self._certificates = certificates
        self._purpose = purpose
        self._note = note
        self._transport = transport
        self._thread = ThreadPoolExecutor(1, "cluster-api")
        self._opened_at = 0.0
        self._http: httpx.Client | None = None
        self._lock = threading.Lock()
        self._streams: httpx.Client | None = None
        """For `stream`, which works in the thread of its caller."""
        self._entrance: AbstractContextManager[OpenConnection] | None = None
        self._connection: OpenConnection | None = None

    def close(self) -> None:
        with suppress(RuntimeError):  # It was closed before.
            self._thread.submit(self._close).result()
        self._thread.shutdown()
        with self._lock:
            if self._streams is not None:
                self._streams.close()

    def _close(self) -> None:
        if self._http is not None:
            self._http.close()
        if self._entrance is not None:
            self._entrance.__exit__(None, None, None)
        self._http = self._entrance = self._connection = None

    # --- requests ---

    def get(self, path: str) -> Thing | None:
        """None when it does not exist."""
        return self._ask("GET", path, missing_is_fine=True)

    def list(self, path: str, labels: Mapping[str, str] | None = None) -> Sequence[Thing]:
        query = {"labelSelector": ",".join(f"{k}={v}" for k, v in labels.items())} if labels else {}
        found = self._ask("GET", path, query=query)
        assert found is not None
        return list(found.get("items") or ())

    def create(self, path: str, thing: Thing) -> Thing | None:
        """None when something with this name exists."""
        try:
            return self._ask("POST", path, thing)
        except RefusedByClusterError as error:
            if error.status == httpx.codes.CONFLICT:
                return None
            raise

    def apply(self, path: str, thing: Thing) -> Thing:
        """Make it, or change it to this."""
        name = quote(thing["metadata"]["name"])
        found = self._ask(
            "PATCH",
            f"{path}/{name}",
            thing,
            query={"fieldManager": MANAGER, "force": "true"},
            content_type="application/apply-patch+yaml",
        )
        assert found is not None
        return found

    def change(self, path: str, difference: Thing) -> Thing | None:
        """None when it does not exist."""
        return self._ask(
            "PATCH",
            path,
            difference,
            content_type="application/merge-patch+json",
            missing_is_fine=True,
        )

    def delete(self, path: str) -> None:
        """With everything that belongs to it. Also fine when it does not exist."""
        self._ask("DELETE", path, {"propagationPolicy": "Background"}, missing_is_fine=True)

    def _ask(
        self,
        method: str,
        path: str,
        body: Thing | None = None,
        *,
        query: Mapping[str, str] | None = None,
        content_type: str = "application/json",
        missing_is_fine: bool = False,
    ) -> Thing | None:
        content = None if body is None else json.dumps(body).encode()
        headers = {"Content-Type": content_type}
        answer = self._request(method, path, content, query=query, headers=headers)
        if answer.is_success:
            return dict(answer.json())
        _refused(answer, path, missing_is_fine)
        return None

    def send(
        self,
        method: str,
        path: str,
        content: bytes = b"",
        *,
        headers: Mapping[str, str] | None = None,
        seconds: float = _SECONDS,
    ) -> tuple[int, bytes]:
        """Through the API to a program in a pod, which gives the status and the answer. Raises
        only when the cluster itself does not answer or does not allow it."""
        answer = self._request(method, path, content, headers=headers or {}, seconds=seconds)
        if answer.status_code in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
            _refused(answer, path, missing_is_fine=False)
        return answer.status_code, answer.content

    @contextmanager
    def stream(
        self, method: str, path: str, content: bytes, *, headers: Mapping[str, str], seconds: float
    ) -> Iterator[Reply]:
        """Like `send`, piece by piece, and for many threads at the same time."""
        mine = {"Authorization": f"Bearer {self._token()}", **headers}
        with self._lock:
            if self._streams is None:
                self._streams = self._client()
            http = self._streams
        try:
            with (
                self._allowed() as connection,
                http.stream(method, path, content=content, headers=mine, timeout=seconds) as answer,
            ):
                connection.count(sent=len(content))
                if answer.status_code in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
                    answer.read()
                    _refused(answer, path, missing_is_fine=False)
                yield Reply(answer, connection)
        except httpx.HTTPError as error:
            raise ClusterUnreachableError(
                f"The cluster does not answer ({type(error).__name__})."
            ) from None

    def _client(self) -> httpx.Client:
        # egress: allowed, noted and counted by the connection of `security.egress` around each
        # use. The shared client does not know the certificates of the cluster.
        return httpx.Client(  # egress: see above
            base_url=self._api,
            timeout=_SECONDS,
            transport=self._transport,
            trust_env=False,
            verify=self._certificates() if self._transport is None else True,
        )

    def _request(
        self,
        method: str,
        path: str,
        content: bytes | None,
        *,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str],
        seconds: float = _SECONDS,
    ) -> httpx.Response:
        def ask() -> httpx.Response:
            http, connection = self._opened()
            mine = {"Authorization": f"Bearer {self._token()}", **headers}
            try:
                answer = http.request(
                    method, path, content=content, params=query, headers=mine, timeout=seconds
                )
            except httpx.ConnectError:
                if time.monotonic() - self._opened_at > _LOOK_AGAIN_SECONDS:
                    self._close()
                raise
            connection.count(sent=len(answer.request.content), received=len(answer.content))
            return answer

        try:
            asked = self._thread.submit(ask)
        except RuntimeError:
            raise ClusterUnreachableError("The app is closing.") from None
        try:
            return asked.result()
        except httpx.HTTPError as error:
            raise ClusterUnreachableError(
                f"The cluster does not answer ({type(error).__name__})."
            ) from None

    def _opened(self) -> tuple[httpx.Client, OpenConnection]:
        if self._http is None or self._connection is None:
            http = self._client()
            entrance = self._allowed()
            self._opened_at = time.monotonic()
            self._connection = entrance.__enter__()
            self._entrance = entrance
            self._http = http
        return self._http, self._connection

    def _allowed(self) -> AbstractContextManager[OpenConnection]:
        """Somebody who may do so has named this cluster, so it is allowed now. A rule of the
        company still wins: then this raises the refusal."""
        egress = self._security().egress
        address = self._api
        try:
            egress.check(address, self._purpose)
        except EgressRefusedError as refusal:
            if not refusal.can_be_allowed:
                raise
            parts = urlsplit(address)
            egress.allow(
                parts.hostname or "",
                parts.port or 443,
                self._purpose,
                internal=True,
                note=self._note,
            )
        return egress.connection(address, self._purpose)


class Kube(KubeClient):
    """The cluster of this server, for runs."""

    def __init__(
        self,
        settings: ClusterSettings,
        security: Callable[[], Security],
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._settings = settings
        super().__init__(
            settings.api,
            security,
            token=self._read_token,
            certificates=self._read_certificates,
            purpose=EgressPurpose.TRAINING_SERVER,
            note="The cluster of this server, from the settings of the installation.",
            transport=transport,
        )

    def _read_token(self) -> str:
        """Kubernetes writes a new one into the file about once an hour."""
        try:
            return self._settings.token_file.read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            raise ClusterRightsError(
                "This server has no account for the Kubernetes API of its cluster."
            ) from None

    def _read_certificates(self) -> ssl.SSLContext:
        try:
            return ssl.create_default_context(cafile=str(self._settings.ca_file))
        except (OSError, ssl.SSLError):
            raise ClusterRightsError(
                "The certificate of the Kubernetes API is missing on this server."
            ) from None


def open_cluster(
    address: ClusterAddress,
    security: Callable[[], Security],
    *,
    for_questions: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> KubeClient:
    """A cluster of the customer, to which models are sent (SRV-9)."""

    def certificates() -> ssl.SSLContext:
        try:
            return ssl.create_default_context(cadata=address.certificate or None)
        except ssl.SSLError:
            raise ClusterRightsError(
                "The certificate of this cluster is not valid.",
                next_step="Enter the text that begins with “-----BEGIN CERTIFICATE-----”.",
            ) from None

    return KubeClient(
        address.api,
        security,
        token=lambda: address.token,
        certificates=certificates,
        purpose=EgressPurpose.MODEL_CALL if for_questions else EgressPurpose.EXPORT,
        note=address.note,
        transport=transport,
    )


def _refused(answer: httpx.Response, path: str, missing_is_fine: bool) -> None:
    """Only something that does not exist is fine. Raises for everything else."""
    try:
        detail = str(answer.json().get("message") or "")
    except (ValueError, AttributeError):
        detail = ""
    status = answer.status_code
    if status == httpx.codes.NOT_FOUND:
        # Without a name in the answer, the kind itself is not known here.
        is_kind = "could not find the requested resource" in detail or not detail
        if is_kind and path.startswith("/apis/kueue"):
            raise QueueMissingError(
                "The cluster has no queue for runs: Kueue is missing, or it is too old."
            )
        if missing_is_fine and not is_kind:
            return
    if status in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
        raise ClusterRightsError(f"The cluster does not allow this server to do that: {detail}")
    if status == httpx.codes.TOO_MANY_REQUESTS or status >= 500:
        raise ClusterUnreachableError(f"The cluster does not answer (status {status}).")
    raise RefusedByClusterError(status, detail or f"status {status}")
