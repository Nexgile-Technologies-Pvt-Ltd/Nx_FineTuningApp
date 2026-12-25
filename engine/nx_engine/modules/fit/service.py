"""What `fit` does. It follows ``nx_engine.contracts.fit.Fit``."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from functools import cached_property

from nx_engine.contracts.fit import FitVerdict, Override, RunKind, StartDecision
from nx_engine.contracts.pricing import Pricing
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Security
from nx_engine.core import db, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from .usage.service import UsageService


def create() -> FitService:
    """Return the implementation of this module's contract. The registry calls this once."""
    return FitService()


class FitService:
    is_sample_data = False

    def __init__(
        self,
        now: Callable[[], datetime] = utc_now,
        new_id: Callable[[], str] = new_id,
        in_background: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self._now = now
        self._new_id = new_id
        self._in_background = in_background

    @cached_property
    def usage(self) -> UsageService:
        """The imports of token use."""
        service = UsageService(
            registry.get(Pricing),
            registry.get(Projects),
            registry.get(Security).audit,
            self._now,
            self._new_id,
            copies=lambda: db.current().path.parent / "fit-usage-copies",
            in_background=self._in_background,
        )
        service.clean_up()
        return service

    # verdicts: they come with #63 (E06.5), overrides with #64 (E06.6)

    def may_start(self, line_id: str, kind: RunKind) -> StartDecision:
        return StartDecision(
            allowed=False,
            code="no_verdict",
            reason="Nobody has checked yet whether tuning is worth it for this task.",
            next_step="Run the fit check first.",
        )

    def latest_verdict(self, line_id: str) -> FitVerdict | None:
        return None

    def verdicts(self, line_id: str) -> tuple[FitVerdict, ...]:
        return ()

    def active_override(self, line_id: str) -> Override | None:
        return None

    def overrides(self, line_id: str) -> tuple[Override, ...]:
        return ()
