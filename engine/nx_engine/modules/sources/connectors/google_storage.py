"""Google Cloud Storage, asked in its own language, the JSON API.

Three questions are enough: which buckets a project has, what a bucket holds, and one file. The
choices and the pages of Google behind them are in ``docs/decisions/E08.8.md``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, ClassVar
from urllib.parse import quote

import httpx

from nx_engine.modules.sources import problems
from nx_engine.modules.sources.connectors import google
from nx_engine.modules.sources.connectors.base import (
    Access,
    ConnectionProblemError,
    Place,
    PlaceKind,
)
from nx_engine.modules.sources.connectors.objects import ListPage, ObjectStore, StoredObject
from nx_engine.modules.sources.connectors.web import BearerAuth, GivesTokens, Web, read_json
from nx_engine.modules.sources.problems import Problem

SERVICE = "Google Cloud Storage"
HOST = "storage.googleapis.com"
SCOPES = ("https://www.googleapis.com/auth/devstorage.read_only",)
READER_ROLE = "Storage Object Viewer"
_API = f"https://{HOST}/storage/v1/b"
_ON_A_PAGE = 1000
_FIELDS = "nextPageToken,prefixes,items(name,size,generation,timeCreated)"


class GoogleStorageConnector(ObjectStore):
    kind: ClassVar[str] = "google_storage"
    service = SERVICE
    place_kind = PlaceKind.BUCKET

    def __init__(
        self,
        access: Access,
        tokens: GivesTokens,
        *,
        project: Callable[[], str | None] = lambda: None,
        bucket: str = "",
        prefix: str = "",
    ) -> None:
        """``project`` is only asked for the list of all buckets."""
        web = Web(
            access,
            service=SERVICE,
            auth=BearerAuth(tokens, host=HOST, service=SERVICE),
            # A file that its owner stored packed comes as it is, and is not unpacked on the way.
            # https://docs.cloud.google.com/storage/docs/transcoding
            headers={"Accept-Encoding": "gzip"},
            is_busy=google.is_busy,
        )
        super().__init__(access, web, place=bucket, prefix=prefix)
        self._tokens = tokens
        self._project = project

    def close(self) -> None:
        super().close()
        self._tokens.close()

    def _page(
        self,
        place: str,
        prefix: str,
        after: str | None,
        *,
        by_folder: bool = False,
        limit: int | None = None,
    ) -> ListPage:
        question = {"maxResults": str(limit or _ON_A_PAGE), "fields": _FIELDS}
        if prefix:
            question["prefix"] = prefix
        if after is not None:
            question["pageToken"] = after
        if by_folder:
            question["delimiter"] = "/"
        found = self._ask(f"{_API}/{quote(place, safe='')}/o", question, place)
        return ListPage(
            [_as_object(entry) for entry in found.get("items", ())],
            [str(folder) for folder in found.get("prefixes", ())],
            found.get("nextPageToken") or None,
        )

    def _address(self, key: str) -> str:
        bucket = quote(self._place, safe="")
        # Here a “/” in the name is not a part of the path.
        return f"{_API}/{bucket}/o/{quote(key, safe='')}?alt=media"

    def _only(self, key: str, version: str) -> tuple[str, dict[str, str]]:
        return f"{self._address(key)}&ifGenerationMatch={quote(version)}", {}

    def _all_places(self) -> list[Place]:
        project = self._project()
        if not project:
            raise ConnectionProblemError(
                "The app does not know which Google Cloud project your buckets are in.",
                "Open the source, choose Change, and enter the ID of the project or the name of "
                "the bucket.",
                code="list_not_allowed",
            )
        places: list[Place] = []
        after: str | None = None
        while True:
            question = {"project": project, "fields": "nextPageToken,items(name)"}
            if after is not None:
                question["pageToken"] = after
            found = self._ask(_API, question, "")
            places += [self._place_line(str(item["name"])) for item in found.get("items", ())]
            following = found.get("nextPageToken")
            if not following or following == after:
                return places
            after = following

    def _place_settings(self, place: str, prefix: str) -> dict[str, str]:
        return {"bucket": place, "prefix": prefix}

    def _ask(self, url: str, question: Mapping[str, str], place: str) -> dict[str, Any]:
        response = self._web.get(url, question)
        if not response.is_success:
            raise self._refusal(response, place)
        return read_json(response, SERVICE)

    # When the store says no

    def _problem_of(self, response: httpx.Response, key: str) -> Problem:
        error = google.error_of(response)
        if response.status_code == httpx.codes.NOT_FOUND:
            return problems.gone()
        if response.status_code == httpx.codes.FORBIDDEN:
            return problems.no_permission(ask_for=self._needs())
        return problems.refused_by_source(
            f"status {response.status_code}{f', {error.reason}' if error.reason else ''}"
        )

    def _needs(self) -> str:
        return f"the role “{READER_ROLE}” on the bucket “{self._place}”"

    def _refusal(self, response: httpx.Response, place: str) -> ConnectionProblemError:
        error = google.error_of(response)
        if error.is_switched_off:
            return google.switched_off("Cloud Storage API")
        if error.status == httpx.codes.NOT_FOUND:
            return ConnectionProblemError(
                f"{SERVICE} has no bucket “{place}”."
                if place
                else "Google Cloud has no such project.",
                "Check the name, or choose the bucket again.",
                code="place_not_found",
            )
        if error.status in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
            if not place:
                return ConnectionProblemError(
                    "The app may not list the buckets of this project. It does not need to.",
                    "Open the source, choose Change, and enter the name of the bucket.",
                    code="list_not_allowed",
                )
            return ConnectionProblemError(
                f"The app may not list the files in the bucket “{place}”.",
                f"Ask the owner of the bucket for {self._needs()}. The guide of this source says "
                "how.",
                code="not_allowed",
            )
        return ConnectionProblemError(
            f"{SERVICE} did not answer the question (status {error.status}"
            f"{f', {error.reason}' if error.reason else ''}). It says: "
            f"{error.message or 'nothing more'}",
            "Try again later. If this happens again, show this message to your administrator.",
            code="refused",
        )


def _as_object(entry: Mapping[str, Any]) -> StoredObject:
    size = str(entry.get("size", ""))
    return StoredObject(
        key=str(entry.get("name", "")),
        size=int(size) if size.isdecimal() else None,
        version=entry.get("generation"),
        # “updated” also changes with a label or the storage class.
        modified_at=_time(entry.get("timeCreated")),
    )


def _time(text: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None
