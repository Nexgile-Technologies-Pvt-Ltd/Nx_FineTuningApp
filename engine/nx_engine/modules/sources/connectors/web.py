"""Reading from a service on the internet, politely.

``Web`` can only send GET, so nothing at the source can change (SRC-7). It waits when the
service says to slow down, tries again when the connection breaks, and turns every other
failure into words with a next step.
"""

from __future__ import annotations

import json
import logging
import random
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from nx_engine.contracts.security import EgressPurpose, EgressRefusedError
from nx_engine.modules.sources.connectors.base import Access, ConnectionProblemError

#: Together, so long may a service ask to wait for one answer (proposed).
MAX_WAIT_SECONDS = 1800.0
#: How often one question is asked again when no answer came, or an error of the service.
TRIES = 6
_SLOW_DOWN = frozenset({429, 503})
_BROKEN = frozenset({500, 502, 504})
_BLOCK_BYTES = 256 * 1024
_TIMEOUT = httpx.Timeout(60.0, connect=20.0)


_here = threading.local()


def _without_names(record: logging.LogRecord) -> bool:
    """httpx writes each address into the log. Behind the “?” can be a key to the files, as in a
    shared access signature, or in the download address that SharePoint gives out. And for a
    source, the path names the documents of the company."""
    if isinstance(record.args, tuple):
        reads_a_source = getattr(_here, "reads_a_source", False)
        record.args = tuple(
            _shorter(arg, reads_a_source) if isinstance(arg, httpx.URL) else arg
            for arg in record.args
        )
    return True


def _shorter(url: httpx.URL, reads_a_source: bool) -> object:
    if reads_a_source:
        return f"{url.scheme}://{url.netloc.decode()}/…"
    return url.copy_with(query=None)


logging.getLogger("httpx").addFilter(_without_names)


class Web:
    def __init__(
        self,
        access: Access,
        *,
        service: str,
        auth: httpx.Auth,
        headers: Mapping[str, str] | None = None,
        follow_redirects: bool = False,
    ) -> None:
        self._access = access
        self._service = service
        self._auth = auth
        self._http = access.security.egress.client(
            EgressPurpose.SOURCE_SYNC,
            timeout=_TIMEOUT,
            headers=dict(headers or {}),
            follow_redirects=follow_redirects,
        )

    def get(
        self,
        url: str,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        """The whole answer, whatever its status is."""
        for _ in range(TRIES):
            with self.stream(url, params, headers) as response:
                try:
                    response.read()
                except httpx.TransportError:
                    continue
                return response
        raise self._no_answer()

    @contextmanager
    def stream(
        self,
        url: str,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Iterator[httpx.Response]:
        """The answer without its body. A broken body raises ``httpx.TransportError``."""
        response = self._ask(url, params, headers)
        try:
            yield response
        finally:
            response.close()

    def close(self) -> None:
        self._http.close()

    def _ask(
        self, url: str, params: Mapping[str, str] | None, headers: Mapping[str, str] | None
    ) -> httpx.Response:
        waited = 0.0
        failures = 0
        while True:
            self._access.stop_if_asked()
            pause: float | None = None
            try:
                response = self._send(url, params, headers)
            except EgressRefusedError as error:
                raise refused(error) from None
            except (httpx.TransportError, httpx.TooManyRedirects) as error:
                failures += 1
                if failures >= TRIES:
                    raise self._no_answer() from error
            else:
                if response.status_code not in _SLOW_DOWN | _BROKEN:
                    return response
                pause = _asked_to_wait(response)
                if pause is None:
                    failures += 1
                    if failures >= TRIES:
                        return response
                response.close()
            if pause is None:
                # 1, 2, 4 … seconds, and never at the same moment as others.
                pause = 2.0 ** (failures - 1) + random.random()
            if waited + pause > MAX_WAIT_SECONDS:
                raise ConnectionProblemError(
                    f"{self._service} limits how fast this app may read, and asks to wait longer "
                    f"than {MAX_WAIT_SECONDS / 60:.0f} minutes.",
                    "Sync again later. Files that were already read are kept.",
                    code="slowed_down",
                )
            waited += pause
            self._access.wait(pause)

    def _send(
        self, url: str, params: Mapping[str, str] | None, headers: Mapping[str, str] | None
    ) -> httpx.Response:
        request = self._http.build_request("GET", url, params=params, headers=headers)
        _here.reads_a_source = True
        try:
            return self._http.send(request, auth=self._auth, stream=True)
        finally:
            _here.reads_a_source = False

    def _no_answer(self) -> ConnectionProblemError:
        return ConnectionProblemError(
            f"{self._service} does not answer.",
            "Check your connection, then try again. Files that were already read are kept.",
            code="no_answer",
        )


class Body:
    """The content of an answer as a ``ReadStream``."""

    def __init__(self, response: httpx.Response, *, as_stored: bool = False) -> None:
        """``as_stored`` does not unpack a file that its owner stored packed."""
        blocks = response.iter_raw if as_stored else response.iter_bytes
        self._source = blocks(_BLOCK_BYTES)
        self._left = b""

    def read(self, size: int = -1, /) -> bytes:
        parts = [self._left]
        have = len(self._left)
        while size < 0 or have < size:
            block = next(self._source, None)
            if block is None:
                break
            parts.append(block)
            have += len(block)
        whole = b"".join(parts)
        if size < 0:
            self._left = b""
            return whole
        self._left = whole[size:]
        return whole[:size]


def refused(error: EgressRefusedError) -> ConnectionProblemError:
    """The user has not allowed the address yet, or took it back."""
    return ConnectionProblemError(str(error.detail), error.next_step or "", code="address_refused")


def read_json(response: httpx.Response, service: str) -> dict[str, Any]:
    try:
        found = response.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        found = None
    if not isinstance(found, dict):
        raise ConnectionProblemError(
            f"{service} gave an answer that the app does not understand.",
            "Check whether a proxy or a sign-in page of your network answers in its place.",
            code="answer_not_understood",
        )
    return found


def _asked_to_wait(response: httpx.Response) -> float | None:
    """Seconds, from a header that holds seconds or a date."""
    value = response.headers.get("Retry-After", "").strip()
    if not value:
        return None
    if value.isdigit():
        return max(float(value), 1.0)
    try:
        until = parsedate_to_datetime(value)
    except ValueError:
        return None
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)
    return max((until - datetime.now(UTC)).total_seconds(), 1.0)
