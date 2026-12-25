"""The real client on a real SQLite file, with the real catalogue, ledger and price book.

The model services are local stand-ins, and so are the secret store, the activity log and the
part that starts model servers.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any

from nx_engine.contracts import serving
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.cost import Cost, CostEntry
from nx_engine.contracts.llm import CallContext, GenerateRequest, Message
from nx_engine.contracts.pricing import Pricing
from nx_engine.contracts.security import AuditEntry
from nx_engine.contracts.serving import Endpoint, EndpointState, Engine, ModelRef
from nx_engine.core import db, registry
from nx_engine.core.types import utc_now
from nx_engine.fakes.registry import FakeRegistry
from nx_engine.fakes.security import FakeAudit, FakeSecrets
from nx_engine.fakes.serving import FakeServing
from nx_engine.modules.llm.answers import Answers
from nx_engine.modules.llm.connections import (
    Connection,
    ConnectionDraft,
    Connections,
    OfferedModel,
)
from nx_engine.modules.llm.kinds import ConnectionKind
from nx_engine.modules.llm.sender import Sender
from nx_engine.modules.llm.service import LlmService
from nx_engine.modules.llm.targets import Targets

from .stand_in import QUICK, StandIn, StreamingEgress

OPEN = "granite-4.2-30b"
SMALL = "granite-4.2-3b"
CLAUDE = "claude-opus-5-6"
SECRET_PROMPT = "TOP SECRET PROMPT"
SECRET_ANSWER = "TOP SECRET ANSWER"


class LocalServing(FakeServing):
    """Its model servers are stand-ins that really answer."""

    def __init__(self, server: StandIn | None = None) -> None:
        super().__init__()
        self.server = server
        self.started: list[ModelRef] = []
        self.states: list[EndpointState] = [EndpointState.READY]
        """What `start` and then each `get` says. The last one stays."""

        self.engine = Engine.LLAMA_CPP
        self.context_tokens: int | None = 4096
        self.live: set[str] = set()
        """The endpoints that answer real users."""

    def _now(self, endpoint: Endpoint) -> Endpoint:
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        reason = "Sample: too little memory." if state is EndpointState.FAILED else None
        return replace(
            endpoint,
            purpose=serving.Purpose.PRODUCTION if endpoint.id in self.live else endpoint.purpose,
            base_url=self.server.url if self.server else endpoint.base_url,
            state=state,
            engine=self.engine,
            context_tokens=self.context_tokens,
            reason=reason,
        )

    def start(self, model_ref: ModelRef, purpose: serving.Purpose) -> Endpoint:
        self.started.append(model_ref)
        return self._now(super().start(model_ref, purpose))

    def get(self, endpoint_id: str) -> Endpoint:
        return self._now(super().get(endpoint_id))


class World:
    """Needs the `workspace` fixture, which opens the database."""

    def __init__(self) -> None:
        self.time: datetime | None = None
        self.catalogue = registry.get(Catalogue)
        self.cost = registry.get(Cost)
        self.audit = FakeAudit()
        self.secrets = FakeSecrets()
        self.egress = StreamingEgress()
        self.serving = LocalServing()
        self.versions = FakeRegistry(samples=False)
        self.gpu: str | None = None
        """What answers on this computer. None means its processor."""
        self.sender = Sender(self.egress, QUICK)
        self.connections = Connections(
            session=db.session,
            read_session=db.read_session,
            catalogue=self.catalogue,
            audit=self.audit,
            secrets=self.secrets,
            egress=self.egress,
            sender=self.sender,
            now=self.now,
        )
        self.answers = Answers(db.session, db.read_session, self.now)
        self.llm = LlmService(
            catalogue=self.catalogue,
            cost=self.cost,
            pricing=registry.get(Pricing),
            audit=self.audit,
            egress=self.egress,
            sender=self.sender,
            connections=self.connections,
            targets=Targets(
                self.catalogue,
                self.connections,
                get_serving=lambda: self.serving,
                get_versions=lambda: self.versions,
                this_gpu=lambda: self.gpu,
            ),
            answers=self.answers,
            now=self.now,
        )

    def now(self) -> datetime:
        return self.time or utc_now()

    def connect(
        self,
        server: StandIn,
        *models: str,
        kind: ConnectionKind = ConnectionKind.COMPATIBLE,
        **changes: Any,
    ) -> Connection:
        offered = tuple(OfferedModel(model_id=m, service_name=f"sample/{m}") for m in models)
        draft = ConnectionDraft(
            name="Sample service",
            kind=kind,
            base_url=server.url if kind is not ConnectionKind.ANTHROPIC else server.url[:-3],
            models=offered or None,
            key="sample-key-0001",
            allow_address=True,
            internal=True,
        )
        return self.connections.add(replace(draft, **changes))

    @property
    def ledger(self) -> Sequence[CostEntry]:
        return [item.entry for item in self.cost.entries().items]

    @property
    def calls(self) -> Sequence[AuditEntry]:
        return [entry for entry in self.audit.entries if entry.action.startswith("llm.call")]


def ask(model_id: str = OPEN, text: str = SECRET_PROMPT, **changes: Any) -> GenerateRequest:
    request = GenerateRequest(
        model_id=model_id,
        messages=(Message(role="user", content=text),),
        context=CallContext(prompt_version="sample/1"),
    )
    return replace(request, **changes)
