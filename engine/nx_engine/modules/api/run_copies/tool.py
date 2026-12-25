"""What MLflow and Weights & Biases have in common for this app."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, Self

import httpx

from nx_engine.contracts.security import (
    Egress,
    EgressPurpose,
    EgressRefusedError,
    SecurityError,
)
from nx_engine.contracts.training import RunState

from .facts import Results, Row, Value

log = logging.getLogger(__name__)

TIMEOUT = httpx.Timeout(20.0, connect=10.0)
"""(proposed) Seconds. Training never waits for this."""
ROWS_AT_ONCE = 100
"""One step has at most nine numbers, and MLflow takes 1,000 at once."""
MOST_NOTES = 50


class Kind(StrEnum):
    MLFLOW = "mlflow"
    WANDB = "wandb"


NAMES = {Kind.MLFLOW: "MLflow", Kind.WANDB: "Weights & Biases"}


class Trouble(StrEnum):
    """Why nothing arrives. The app tries again after each of them."""

    NO_ANSWER = "no_answer"
    KEY = "key"
    ADDRESS = "address"
    """The app may not connect to it, or it leads to another place than the user confirmed."""
    PLACE = "place"
    """The experiment or the project cannot be used."""
    NOT_THE_TOOL = "not_the_tool"


class ToolError(Exception):
    """The tool takes nothing now. The text never holds the key."""

    def __init__(
        self, trouble: Trouble, detail: str, next_step: str, *, wait_seconds: float | None = None
    ) -> None:
        super().__init__(detail)
        self.trouble = trouble
        self.detail = detail
        self.next_step = next_step
        self.wait_seconds = wait_seconds


class RunGoneError(Exception):
    """Somebody deleted this run in the tool. The other runs go on."""


class RefusedValueError(Exception):
    """The tool answered that a name or a value is wrong."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Remote:
    """Where the run is in the tool."""

    id: str
    place: str
    """The ID of the experiment, or `<entity>/<project>`."""
    url: str


@dataclass(slots=True, kw_only=True)
class Progress:
    """How far one run is. It is stored after each part, so that a restart goes on from there."""

    after_seq: int = 0
    """The last event of the run that has arrived."""
    state: str = ""
    about: str = ""
    results: str = ""
    """Digests of the settings with the links, and of the results, that arrived last."""
    points: int = 0
    farthest: dict[str, int] = field(default_factory=dict)
    """The highest step of each stage and part that has arrived."""
    line: int = 0
    """Weights & Biases: how many lines the run has there."""
    next_step: int = 0
    before_stage: int = 0
    """Weights & Biases: the steps of the earlier stages, because its steps only go up."""
    stage: int = 0
    last: dict[str, float] = field(default_factory=dict)
    """Weights & Biases: the newest number of each name, for its table of runs."""
    notes: list[str] = field(default_factory=list)
    """What is different in the tool, in words."""

    def note(self, text: str) -> None:
        if text not in self.notes and len(self.notes) < MOST_NOTES:
            self.notes.append(text)

    def copy(self) -> Progress:
        return replace(
            self, farthest=dict(self.farthest), last=dict(self.last), notes=list(self.notes)
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class RunHead:
    """What the tool needs to know about a run before the first number."""

    run_id: str
    name: str
    created_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class Parcel:
    """One part of a run on its way. None means that there is nothing new."""

    state: RunState
    ended_at: datetime | None = None
    rows: Sequence[Row] = ()
    settings: Mapping[str, Value] | None = None
    links: Mapping[str, str] | None = None
    """The settings and the links always come together, unless the user does not want one of them sent."""
    results: Results | None = None


class Tool(Protocol):
    def check(self) -> None:
        """Is it there, and does it take the key? Creates nothing."""
        ...

    def open(self, head: RunHead) -> Remote:
        """Find the run, or make it. Asking twice never makes two."""
        ...

    def send(self, remote: Remote, parcel: Parcel, progress: Progress) -> None:
        """Take the parcel there, and write into `progress` what the tool knows now."""
        ...

    def still_here(self, remote: Remote) -> None:
        """Say that the run is at work, when there is nothing new."""
        ...


class Line:
    """The connection to one tool. Each request goes through the check of outgoing connections."""

    def __init__(
        self,
        egress: Egress,
        kind: Kind,
        address: str,
        auth: httpx.Auth | None,
        *,
        mask: Callable[[str], str],
    ) -> None:
        self.kind = kind
        self.name = NAMES[kind]
        self.address = address
        self._mask = mask
        self._http = egress.client(
            EgressPurpose.EXPORT,
            auth=auth,
            timeout=TIMEOUT,
            headers={"Accept": "application/json"},
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_error: object) -> None:
        self._http.close()

    def ask(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, Any] | None = None,
        query: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        """The answer, also one that says no. Raises `ToolError` when nobody can work with it."""
        try:
            answer = self._http.request(
                method, f"{self.address}/{path}", json=body, params=query, follow_redirects=False
            )
        except EgressRefusedError as error:
            raise ToolError(Trouble.ADDRESS, error.detail, error.next_step) from None
        except SecurityError as error:
            raise ToolError(Trouble.NO_ANSWER, error.detail, error.next_step) from None
        except httpx.HTTPError as error:
            log.info("%s did not answer: %s", self.name, type(error).__name__)
            raise ToolError(
                Trouble.NO_ANSWER,
                f"{self.name} does not answer.",
                "Nothing is lost: the app keeps the runs and tries again by itself. "
                f"If this stays, check that {self.name} runs and that the address is right.",
            ) from None
        if answer.status_code in (401, 403):
            raise ToolError(
                Trouble.KEY,
                f"{self.name} does not take the key any more, or the key may not write there."
                if answer.request.headers.get("authorization")
                else f"{self.name} asks for a key.",
                "Enter a key that works. Training goes on, and the runs follow later.",
            )
        if answer.status_code == 429 or answer.status_code >= 500:
            raise ToolError(
                Trouble.NO_ANSWER,
                f"{self.name} takes nothing at the moment (status {answer.status_code}).",
                "Nothing is lost: the app keeps the runs and tries again by itself.",
                wait_seconds=_seconds(answer.headers.get("retry-after")),
            )
        if answer.is_redirect:
            raise self.not_the_tool()
        return answer

    def read(self, answer: httpx.Response) -> dict[str, Any]:
        """The JSON object in an answer."""
        try:
            found = answer.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            found = None
        if not isinstance(found, dict):
            raise self.not_the_tool()
        return found

    def not_the_tool(self) -> ToolError:
        return ToolError(
            Trouble.NOT_THE_TOOL,
            f"The address answers, but not like {self.name}.",
            "Check the address. If a login page stands in front of it, ask your administrator for an address "
            "that takes a key.",
        )

    def words(self, answer: Mapping[str, Any], name: str) -> str:
        """A short text of the tool, without secrets and on one line."""
        text = self._mask(str(answer.get(name, "")))
        return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:200]


def _seconds(text: str | None) -> float | None:
    return float(text) if text and text.isascii() and text.isdigit() else None


def shorter(value: str, most: int) -> str:
    return value if len(value) <= most else value[: most - 1] + "…"


def own_names(
    names: Sequence[str], rule: Callable[[str], str], taken: Sequence[str] = ()
) -> dict[str, str]:
    """The name in the tool for each name in the app. Two names never become one."""
    used = set(taken)
    found: dict[str, str] = {}
    for name in names:
        first = changed = rule(name)
        number = 2
        while changed in used:
            changed, number = f"{first}_{number}", number + 1
        used.add(changed)
        found[name] = changed
    return found
