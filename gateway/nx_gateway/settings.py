"""The settings that the engine sends, as a whole, each time something changes.

A field that this gateway does not know makes the whole file invalid. Leaving it
out quietly could mean that a rule from a newer engine is not followed.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

SCHEMA = "nx.gateway/v1"

#: Not registered for any service in the IANA list, read on 2026-12-25, and below the
#: range from which the three operating systems give ports to other programs.
DEFAULT_PORT = 17860

Id = Annotated[str, Field(min_length=1, max_length=200)]
Slug = Annotated[str, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=100)]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelKind(StrEnum):
    TUNED = "tuned"
    OPEN = "open"
    FRONTIER = "frontier"


class Listen(_Frozen):
    port: Annotated[int, Field(ge=1, le=65535)] = DEFAULT_PORT
    network_access: bool = False
    """False: only programs on this computer can reach the gateway."""


class Limits(_Frozen):
    """All starting values are proposed."""

    max_request_bytes: Annotated[int, Field(ge=1)] = 32 * 1024 * 1024
    max_answer_bytes: Annotated[int, Field(ge=1)] = 64 * 1024 * 1024
    receive_seconds: Annotated[float, Field(gt=0)] = 60
    """How long a caller may take to send its request."""


class Timeouts(_Frozen):
    """A slow model is not a broken one, so waiting has limits of its own."""

    connect_seconds: Annotated[float, Field(gt=0)] = 5
    first_byte_seconds: Annotated[float, Field(gt=0)] = 300
    """From the end of the request to the start of the answer. Long, because a model
    on a normal computer may read a long prompt for minutes."""
    idle_seconds: Annotated[float, Field(gt=0)] = 60
    """Between two pieces of an answer."""
    total_seconds: Annotated[float, Field(gt=0)] = 1800


class Target(_Frozen):
    """One way to reach one model."""

    id: Id
    name: str
    kind: ModelKind
    base_url: str
    upstream_model: str
    model_id: str | None = None
    line_id: str | None = None
    version_id: str | None = None
    region: str | None = None
    secret: str | None = None
    """The name of the key in ``Bundle.secrets``. Never the key itself."""
    stream_usage: bool = True
    """Ask for the token count at the end of a stream. Turn it off for a service that
    refuses ``stream_options``. Then the cost of streams is unknown."""
    timeouts: Timeouts = Timeouts()

    @model_validator(mode="after")
    def _address(self) -> Self:
        parts = urlsplit(self.base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("base_url must start with http:// or https:// and name a computer")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("base_url must not hold a user, a password or a query")
        return self

    @property
    def is_local(self) -> bool:
        return urlsplit(self.base_url).hostname in ("127.0.0.1", "::1", "localhost")


class Agent(_Frozen):
    id: Id
    slug: Slug
    """Part of the agent's address. It never changes, also not with a new name."""
    name: str
    project_id: str
    target_id: Id
    """The model behind the address."""


class Key(_Frozen):
    id: Id
    agent_id: Id
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    """The SHA-256 of the key. The key itself is nowhere."""
    expires_at: datetime | None = None
    is_test: bool = False


class Settings(_Frozen):
    schema_name: Annotated[Literal["nx.gateway/v1"], Field(alias="schema")] = "nx.gateway/v1"
    revision: Annotated[int, Field(ge=0)] = 0
    listen: Listen = Listen()
    limits: Limits = Limits()
    targets: tuple[Target, ...] = ()
    agents: tuple[Agent, ...] = ()
    keys: tuple[Key, ...] = ()

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    @model_validator(mode="after")
    def _fits_together(self) -> Self:
        targets = _unique("target", [t.id for t in self.targets])
        agents = _unique("agent", [a.id for a in self.agents])
        _unique("agent address", [a.slug for a in self.agents])
        _unique("key", [k.id for k in self.keys])
        _unique("key digest", [k.digest for k in self.keys])
        for agent in self.agents:
            if agent.target_id not in targets:
                raise ValueError(f"agent {agent.id} names the unknown target {agent.target_id}")
        for key in self.keys:
            if key.agent_id not in agents:
                raise ValueError(f"key {key.id} names the unknown agent {key.agent_id}")
        return self


class Bundle(_Frozen):
    """What the engine sends: the settings, and beside them the keys of the services.

    The keys stay in memory. Only ``settings`` is ever written to disk.
    """

    settings: Settings
    secrets: dict[str, SecretStr] = {}


def _unique(what: str, values: list[str]) -> set[str]:
    found = set(values)
    if len(found) != len(values):
        raise ValueError(f"the same {what} appears twice")
    return found
