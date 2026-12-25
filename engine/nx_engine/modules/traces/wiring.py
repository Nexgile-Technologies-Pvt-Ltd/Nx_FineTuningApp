"""Connects this module to the core and to `curation`, for the open workspace."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol, cast

from nx_engine.contracts.curation import Curation
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.router import Router
from nx_engine.contracts.security import Security
from nx_engine.contracts.traces import Traces
from nx_engine.core import db, events, registry
from nx_engine.core.types import utc_now
from nx_engine.modules.traces.ports import Cleaned, Ports
from nx_engine.modules.traces.service import TracesService
from nx_engine.modules.traces.ticker import Ticker

NO_CLEAN_UP = (
    "The app cannot remove personal data from requests yet, so it stores none of them. The agents"
    " go on working."
)


class _CleanTexts(Protocol):
    """What `curation` was asked for on issue 10, until it is part of its contract."""

    def __call__(self, project_id: str, texts: Sequence[str]) -> Any: ...


class CurationCleaner:
    """The clean-up of `curation`, by the rules that the project has there."""

    def problem(self) -> str | None:
        return NO_CLEAN_UP if self._call() is None else None

    def clean(self, project_id: str, texts: Sequence[str]) -> Cleaned:
        call = self._call()
        if call is None:
            raise RuntimeError(NO_CLEAN_UP)
        found = call(project_id, texts)
        return Cleaned(
            tuple(found.texts),
            dict(found.redactions),
            tuple(found.hold_for),
            tuple(found.unchecked_languages),
            found.allows_unchecked_language,
            found.redaction_version,
        )

    @staticmethod
    def _call() -> _CleanTexts | None:
        return cast("_CleanTexts | None", getattr(registry.get(Curation), "clean_texts", None))


_ticker: Ticker | None = None


def connect() -> TracesService:
    return TracesService(
        Ports(
            session=db.session,
            read_session=db.read_session,
            publish=events.publish,
            security=registry.get(Security),
            projects=lambda: registry.get(Projects),
            router=lambda: registry.get(Router),
            cleaner=CurationCleaner(),
            now=utc_now,
        )
    )


def begin() -> None:
    """The workspace is open: the regular work begins, and the others learn what is kept here."""
    global _ticker
    service = registry.get(Traces)
    if not isinstance(service, TracesService):
        return  # its stand-in plays this module
    registry.get(Projects).register(service.of_a_project)
    registry.get(Security).retention.register(service.keeper)
    _ticker = Ticker([service.capture.try_again, service.forgetting.clean_up])
    _ticker.start()


def disconnect() -> None:
    global _ticker
    if _ticker is not None:
        _ticker.close()
        _ticker = None
