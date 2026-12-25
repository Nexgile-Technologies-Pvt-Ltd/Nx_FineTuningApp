"""Plays an Apache Tika server. For the made-up documents of the shared test set it gives what two
real servers have answered, see ``fixtures/sources/README.md``."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from functools import cache
from typing import Any

import httpx

from nx_engine.modules.sources.parsing.measure import DOCUMENTS

HOST = "tika.company.example"
ADDRESS = f"https://{HOST}:9998"
VERSIONS = ("3.4.0", "4.3.0")
type Answer = list[dict[str, Any]]


@cache
def recorded(version: str) -> Mapping[str, Answer]:
    """By the digest of the file."""
    answers = json.loads((DOCUMENTS / "tika.json").read_text(encoding="utf-8"))["answers"]
    folder = DOCUMENTS / "documents"
    return {
        hashlib.sha256((folder / name).read_bytes()).hexdigest(): answer
        for name, answer in answers[version].items()
    }


class StandInTika:
    """Give ``answer`` to ``FakeEgress(respond=…)``."""

    def __init__(self, version: str = VERSIONS[-1]) -> None:
        self.version = version
        self.calls: list[httpx.Request] = []
        self.troubles: list[httpx.Response | Exception] = []
        """What the next files get instead of an answer."""
        self.is_off = 0
        """How many of the next calls find nobody there."""

    @property
    def files(self) -> list[httpx.Request]:
        return [call for call in self.calls if call.method == "PUT"]

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.is_off:
            self.is_off -= 1
            raise httpx.ConnectError("nobody is there", request=request)
        if request.method == "GET" and request.url.path == "/version":
            return httpx.Response(200, text=f"Apache Tika {self.version}")
        if request.method != "PUT" or request.url.path != "/rmeta/xml":
            return httpx.Response(404)
        if self.troubles:
            trouble = self.troubles.pop(0)
            if isinstance(trouble, Exception):
                raise trouble
            return trouble
        digest = hashlib.sha256(request.read()).hexdigest()
        return httpx.Response(200, json=recorded(self.version)[digest])


def body(content: str, **more: str) -> httpx.Response:
    """An answer of version 4 with a text that a test has written."""
    page = f'<html xmlns="http://www.w3.org/1999/xhtml"><head /><body>{content}</body></html>'
    return httpx.Response(200, json=[{"tk:content": page, **more}])
