"""A small client for the Kubernetes API: only the calls that this module needs.

The official client brings about 60 classes for each version of Kubernetes and its own HTTP
library. These are five kinds of requests with JSON
(https://kubernetes.io/docs/reference/using-api/api-concepts/).
"""

from __future__ import annotations

import ssl
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, suppress
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from nx_engine.contracts.compute import ComputeError, TargetUnreachableError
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


class Kube:
    """For all threads. A thread of its own does the work, because `security.egress` allows a
    connection only to the thread that asked for it."""

    def __init__(
        self,
        settings: ClusterSettings,
        security: Callable[[], Security],
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """`transport` replaces the cluster, for tests."""
        self._settings = settings
        self._security = security
        self._transport = transport
        self._thread = ThreadPoolExecutor(1, "cluster-api")
        self._opened_at = 0.0
        self._http: httpx.Client | None = None
        self._entrance: AbstractContextManager[OpenConnection] | None = None
        self._connection: OpenConnection | None = None

    def close(self) -> None:
        with suppress(RuntimeError):  # It was closed before.
            self._thread.submit(self._close).result()
        self._thread.shutdown()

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
        def ask() -> httpx.Response:
            http, connection = self._opened()
            token = self._token()
            headers = {"Authorization": f"Bearer {token}", "Content-Type": content_type}
            try:
                answer = http.request(method, path, json=body, params=query, headers=headers)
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
            answer = asked.result()
        except httpx.HTTPError as error:
            raise ClusterUnreachableError(
                f"The cluster does not answer ({type(error).__name__})."
            ) from None
        if answer.is_success:
            return dict(answer.json())
        _refused(answer, path, missing_is_fine)
        return None

    def _token(self) -> str:
        """Kubernetes writes a new one into the file about once an hour."""
        try:
            return self._settings.token_file.read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            raise ClusterRightsError(
                "This server has no account for the Kubernetes API of its cluster."
            ) from None

    def _opened(self) -> tuple[httpx.Client, OpenConnection]:
        if self._http is None or self._connection is None:
            certificates = self._certificates() if self._transport is None else True
            entrance = self._allowed()
            self._opened_at = time.monotonic()
            self._connection = entrance.__enter__()
            self._entrance = entrance
            # egress: allowed, noted and counted by the connection above. The shared client
            # does not know the certificates of the cluster.
            self._http = httpx.Client(  # egress: see above
                base_url=self._settings.api,
                timeout=_SECONDS,
                transport=self._transport,
                trust_env=False,
                verify=certificates,
            )
        return self._http, self._connection

    def _allowed(self) -> AbstractContextManager[OpenConnection]:
        """The administrator named this cluster in the settings of the installation."""
        egress = self._security().egress
        address = self._settings.api
        try:
            egress.check(address, EgressPurpose.TRAINING_SERVER)
        except EgressRefusedError as refusal:
            if not refusal.can_be_allowed:
                raise
            parts = urlsplit(address)
            egress.allow(
                parts.hostname or "",
                parts.port or 443,
                EgressPurpose.TRAINING_SERVER,
                internal=True,
                note="The cluster of this server, from the settings of the installation.",
            )
        return egress.connection(address, EgressPurpose.TRAINING_SERVER)

    def _certificates(self) -> ssl.SSLContext:
        try:
            return ssl.create_default_context(cafile=str(self._settings.ca_file))
        except (OSError, ssl.SSLError):
            raise ClusterRightsError(
                "The certificate of the Kubernetes API is missing on this server."
            ) from None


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
