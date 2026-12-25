"""Makes sure that a local model runs while somebody asks it, and stops it afterwards."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import timedelta

from nx_engine.contracts.catalogue import Catalogue, CatalogueError, ModelKind
from nx_engine.contracts.catalogue import Purpose as LicencePurpose
from nx_engine.contracts.llm import CallContext, CancelToken, Llm, Place
from nx_engine.contracts.serving import (
    Endpoint,
    EndpointState,
    ModelRef,
    Serving,
    ServingError,
)
from nx_engine.contracts.serving import Purpose as ServingPurpose

LOADING_LIMIT = timedelta(minutes=15)
"""How long a local model may take to load (proposed)."""


class PauseError(Exception):
    """The run cannot go on now, and can later. `reason` says what has to happen."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class NotUsableError(Exception):
    """This model cannot answer. `later` is True when that may change by itself."""

    def __init__(self, reason: str, *, later: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.later = later


class Servers:
    def __init__(self, catalogue: Catalogue, serving: Serving, llm: Llm) -> None:
        self._catalogue = catalogue
        self._serving = serving
        self._llm = llm

    def is_hosted(self, model_id: str) -> bool:
        """An unknown model counts as hosted, because nobody can say that it stays the same."""
        try:
            return self._catalogue.get_model(model_id).kind is ModelKind.HOSTED
        except CatalogueError:
            return True

    @contextmanager
    def ready(
        self,
        model_id: str,
        context: CallContext,
        cancel: CancelToken,
        *,
        is_version: bool,
        hosted: bool,
    ) -> Iterator[None]:
        """A server that was already there stays. One that starts here stops again.

        Raises NotUsableError, also when `cancel` ended the wait: look at the token first.
        """
        if hosted:
            yield
            return
        decision = self._catalogue.licence_check(
            model_id,
            LicencePurpose.BASE,
            project_id=context.project_id,
            line_id=context.line_id,
            job_id=context.job_id,
        )
        if not decision.allowed:
            raise NotUsableError(f"{decision.reason} {decision.next_step}".strip())
        if not is_version and self._llm.find_route(model_id).place is Place.CONNECTION:
            yield  # A program of the user runs it, and `llm` asks that one first.
            return
        ref = ModelRef.version(model_id) if is_version else ModelRef.base(model_id)
        started: str | None = None

        def stop() -> None:
            if started is not None:
                # It may have stopped by itself. The result of the run does not depend on it.
                with suppress(ServingError):
                    self._serving.stop(started)

        try:
            endpoint = self._running(ref)
            if endpoint is None:
                endpoint = self._serving.start(ref, ServingPurpose.EVALUATION)
                started = endpoint.id
            undo = cancel.on_cancel(stop)  # A cancel ends the wait for a slow start.
            try:
                self._serving.wait_until_ready(endpoint.id, LOADING_LIMIT)
            finally:
                undo()
        except ServingError as problem:
            stop()
            raise NotUsableError(f"{problem.detail} {problem.next_step}".strip()) from None
        try:
            yield
        finally:
            stop()

    def _running(self, ref: ModelRef) -> Endpoint | None:
        usable = (EndpointState.STARTING, EndpointState.READY)
        return next(
            (e for e in self._serving.endpoints() if e.model == ref and e.state in usable), None
        )

    @contextmanager
    def judge_ready(
        self, model_id: str, context: CallContext, cancel: CancelToken
    ) -> Iterator[None]:
        """Raises PauseError, because a judge that is not there says nothing about the answers."""
        try:
            kind = self._catalogue.get_model(model_id).kind
            if kind is ModelKind.TUNED:
                raise PauseError(
                    "A version that was trained here cannot judge. Choose another model."
                )
            hosted = kind is ModelKind.HOSTED
            with self.ready(model_id, context, cancel, is_version=False, hosted=hosted):
                yield
        except CatalogueError as problem:
            raise PauseError(f"The judge cannot be used. {problem.detail}") from None
        except NotUsableError as problem:
            raise PauseError(f"The judge cannot be used. {problem.reason}") from None
