"""Connects this module to the core and to `curation`, for the open workspace."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import suppress
from typing import Any, Protocol, cast

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.curation import Curation
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import Gates, Registry
from nx_engine.contracts.router import Router
from nx_engine.contracts.security import Security
from nx_engine.contracts.traces import Traces
from nx_engine.core import db, events, jobs, registry
from nx_engine.core.types import utc_now
from nx_engine.modules.traces.ports import Cleaned, Ports
from nx_engine.modules.traces.rewriting import Rewriting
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


class _Jobs:
    """The jobs of the core, as this module needs them."""

    submit = staticmethod(jobs.submit)

    @staticmethod
    def is_active(job_id: str) -> bool:
        try:
            return jobs.get(job_id).state in jobs.ACTIVE
        except jobs.JobNotFoundError:
            return False

    @staticmethod
    def cancel(job_id: str) -> None:
        with suppress(jobs.JobNotFoundError, jobs.JobStateError):
            jobs.cancel(job_id)


_ticker: Ticker | None = None
_comparing: Ticker | None = None
_rewriting: Rewriting | None = None


def _router() -> Router:
    return registry.get(Router)


def connect() -> TracesService:
    return TracesService(
        Ports(
            session=db.session,
            read_session=db.read_session,
            publish=events.publish,
            security=registry.get(Security),
            projects=lambda: registry.get(Projects),
            router=lambda: _router(),
            versions=lambda: registry.get(Registry),
            datasets=lambda: registry.get(Datasets),
            catalogue=lambda: registry.get(Catalogue),
            llm=lambda: registry.get(Llm),
            gates=lambda: registry.get(Gates),
            cleaner=CurationCleaner(),
            jobs=_Jobs(),
            now=utc_now,
        )
    )


def service() -> TracesService:
    found = registry.get(Traces)
    if not isinstance(found, TracesService):
        raise RuntimeError("the module `traces` is played by its stand-in")
    return found


def begin() -> None:
    """The workspace is open: the regular work begins, and the others learn what is kept here."""
    global _ticker, _comparing, _rewriting
    if not isinstance(registry.get(Traces), TracesService):
        return  # its stand-in plays this module
    here = service()
    _rewriting = here.rewriting
    registry.get(Projects).register(here.of_a_project)
    registry.get(Security).retention.register(here.keeper)
    _ticker = Ticker(
        [
            here.capture.try_again,
            here.forgetting.clean_up,
            here.imports.end_lost,
            here.imports.drop_old,
        ]
    )
    # A large import takes minutes to compare, and nothing else may wait for it.
    _comparing = Ticker([here.cases.compare_new])
    _ticker.start()
    _comparing.start()


def disconnect() -> None:
    global _ticker, _comparing, _rewriting
    if _rewriting is not None:
        _rewriting.close()
    _rewriting = None
    for ticker in (_ticker, _comparing):
        if ticker is not None:
            ticker.close()
    _ticker = _comparing = None
