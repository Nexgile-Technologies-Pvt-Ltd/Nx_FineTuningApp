"""Connects this module to the core and to `curation`, for the open workspace."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from contextlib import suppress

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
from nx_engine.modules.traces.service import TracesService
from nx_engine.modules.traces.ticker import Ticker
from nx_engine.modules.traces.work import Followed

NO_CLEAN_UP = (
    "“Curation” removes personal data from requests, and it is switched off. So the app stores none"
    " of them. The agents go on working."
)


class CurationCleaner:
    """The clean-up of `curation`, by the rules that the project has there."""

    def problem(self) -> str | None:
        # Its stand-in misses most personal data, so nothing real may go through it.
        return None if registry.current().source("curation") == "real" else NO_CLEAN_UP

    def clean(self, project_id: str, texts: Sequence[str]) -> Cleaned:
        if (problem := self.problem()) is not None:
            raise RuntimeError(problem)
        found = registry.get(Curation).clean_texts(project_id, texts)
        return Cleaned(
            found.texts,
            found.redactions,
            found.hold_for,
            found.unchecked_languages,
            found.allows_unchecked_language,
            found.redaction_version,
        )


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
_works: Collection[Followed] = ()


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
    global _ticker, _comparing, _works
    if not isinstance(registry.get(Traces), TracesService):
        return  # its stand-in plays this module
    here = service()
    _works = here.works.values()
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
    global _ticker, _comparing, _works
    for work in _works:
        work.close()
    _works = ()
    for ticker in (_ticker, _comparing):
        if ticker is not None:
            ticker.close()
    _ticker = _comparing = None
