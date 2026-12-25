"""Fetches one file of a release from the update address.

The app checks the signature and the digest itself, right before it installs something. Here a file is
only bytes, and nothing of it is kept.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from urllib.parse import quote, urlsplit

import httpx

from nx_engine.contracts.desktop import (
    UpdateAddressInternalError,
    UpdateAddressInvalidError,
    UpdateAddressNotAllowedError,
    UpdateFile,
    UpdateFileMissingError,
    UpdateServerAwayError,
)
from nx_engine.contracts.security import EgressRefusal, EgressRefusedError

TIMEOUT = httpx.Timeout(30.0, connect=15.0)
NAME = re.compile(r"[\w(][\w .()+-]*(/[\w(][\w .()+-]*)*", re.ASCII)
"""A path below the update address. No part starts with a dot, so none leads out of it."""


def open_file(client: httpx.Client, address: str, name: str, start: int) -> UpdateFile:
    """Send the request and wait for the start of the answer. The client is closed with the file."""
    try:
        host = _host_of(address)
        if not NAME.fullmatch(name):
            raise UpdateFileMissingError(host, name[:100])
        headers = {"Accept-Encoding": "identity"}
        if start:
            headers["Range"] = f"bytes={start}-"
        request = client.build_request(
            "GET", f"{address.rstrip('/')}/{quote(name)}", headers=headers, timeout=TIMEOUT
        )
        try:
            answer = client.send(request, stream=True, follow_redirects=True)
        except EgressRefusedError as error:
            raise _in_our_words(error, host) from error
        except httpx.HTTPError as error:
            raise UpdateServerAwayError(host) from error
        if not answer.is_success:
            answer.close()
            if answer.status_code in (403, 404, 410):
                raise UpdateFileMissingError(host, name)
            raise UpdateServerAwayError(host)
    except BaseException:
        client.close()
        raise
    goes_on = answer.status_code == httpx.codes.PARTIAL_CONTENT
    return UpdateFile(start=start if goes_on else 0, chunks=_read(client, answer))


def _read(client: httpx.Client, answer: httpx.Response) -> Iterator[bytes]:
    try:
        yield from answer.iter_raw()
    finally:
        answer.close()
        client.close()


def _host_of(address: str) -> str:
    try:
        parts = urlsplit(address)
        fits = parts.scheme == "https" and not (
            parts.query or parts.fragment or "@" in parts.netloc
        )
        host = parts.hostname
    except ValueError:
        raise UpdateAddressInvalidError from None
    if not fits or not host:
        raise UpdateAddressInvalidError
    return host


def _in_our_words(error: EgressRefusedError, host: str) -> Exception:
    """The settings can offer to allow it. Everything else has its own sentence already."""
    host = error.host or host  # A redirect may have led to another one.
    if error.refusal is EgressRefusal.NOT_ALLOWED and error.can_be_allowed:
        return UpdateAddressNotAllowedError(host)
    if error.refusal is EgressRefusal.INTERNAL_ADDRESS and error.can_be_allowed:
        return UpdateAddressInternalError(host)
    return error
