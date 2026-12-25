"""A stand-in for the ``fit`` module, with made-up verdicts.

    from nx_engine.fakes.fit import BLOCKED_LINE_ID, FakeFit

    fit = FakeFit()

Every line may start a run, except two: ``BLOCKED_LINE_ID`` has a "no", and
``OVERRULED_LINE_ID`` has a "no" that somebody has overruled. ``NEW_LINE_ID`` has no verdict yet, and
no baseline.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from nx_engine.contracts.fit import (
    CostBaseline,
    FitVerdict,
    NextStep,
    Outcome,
    Override,
    OverrideReason,
    RuleFinding,
    RunKind,
    StartDecision,
    Verdict,
)
from nx_engine.contracts.pricing import Money

IS_FAKE = True

BLOCKED_LINE_ID = "01900000-0000-7000-8000-000000000012"  # "Fraud" in the projects stand-in
OVERRULED_LINE_ID = "01900000-0000-7000-8000-000000000021"
NEW_LINE_ID = "01900000-0000-7000-8000-000000000099"

_DAY = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)

_YES = RuleFinding(
    rule="tuning_pays",
    title="No cheaper option passes, and the saving is positive",
    outcome=Outcome.PASSED,
    detail="Sample: the best cheaper option scores 71%, and the limit is 90%.",
    value="71%",
    limit="90%",
)
_NO = RuleFinding(
    rule="smaller_model_fails",
    title="No smaller stock model passes the test",
    outcome=Outcome.FAILED,
    detail="Sample: the small stock model scores 94%, and the limit is 90%.",
    value="94%",
    limit="90%",
    points_to=Verdict.USE_SMALLER_MODEL,
)


class FakeFit:
    is_sample_data = True

    def __init__(self) -> None:
        self.checked_again: list[tuple[str, str]] = []
        """The model lines of `check_again`, each with its reason. For your tests."""
        self.new_answer: FitVerdict | None = None
        """What `check_again` finds. None, as when no new answer could be worked out."""

    def may_start(self, line_id: str, kind: RunKind) -> StartDecision:
        verdict = self.latest_verdict(line_id)
        if verdict is None:
            return StartDecision(
                allowed=False,
                code="no_verdict",
                reason="Nobody has checked yet whether tuning is worth it for this task.",
                next_step="Run the fit check first.",
            )
        override = self.active_override(line_id)
        if override is not None:
            return StartDecision(
                allowed=True,
                code="overruled",
                reason=f"{override.approver} has overruled the “no” until {override.ends_on}.",
                verdict_id=verdict.id,
                override_id=override.id,
            )
        if verdict.is_no:
            return StartDecision(
                allowed=False,
                code="verdict_is_no",
                reason=f"{verdict.headline} {verdict.decided_by.detail}",
                next_step=verdict.next_step.text,
                verdict_id=verdict.id,
            )
        return StartDecision(
            allowed=True, code="fits", reason=verdict.headline, verdict_id=verdict.id
        )

    def latest_verdict(self, line_id: str) -> FitVerdict | None:
        if line_id == NEW_LINE_ID:
            return None
        no = line_id in (BLOCKED_LINE_ID, OVERRULED_LINE_ID)
        return FitVerdict(
            id=f"sample-verdict-{line_id}",
            line_id=line_id,
            verdict=Verdict.USE_SMALLER_MODEL if no else Verdict.FINE_TUNE,
            decided_at=_DAY,
            rules_version="sample",
            headline=(
                "Sample: do not fine-tune, because a smaller stock model already passes."
                if no
                else "Sample: fine-tune this task."
            ),
            decided_by=_NO if no else _YES,
            findings=(_NO if no else _YES,),
            next_step=(
                NextStep(text="Send this task to the small stock model.", action="open_router")
                if no
                else NextStep(text="Start a training run.", action="open_training")
            ),
        )

    def check_again(self, line_id: str, *, because: str) -> FitVerdict | None:
        self.checked_again.append((line_id, because))
        return self.new_answer

    def verdicts(self, line_id: str) -> tuple[FitVerdict, ...]:
        latest = self.latest_verdict(line_id)
        return (latest,) if latest else ()

    def active_override(self, line_id: str) -> Override | None:
        if line_id != OVERRULED_LINE_ID:
            return None
        return Override(
            id="sample-override",
            line_id=line_id,
            overrules=Verdict.USE_SMALLER_MODEL,
            verdict_id=f"sample-verdict-{line_id}",
            approver="Sample Approver",
            kind=OverrideReason.PRIVACY,
            reason="Sample: this text must not leave the company.",
            created_at=_DAY,
            ends_on=date(2099, 12, 31),
        )

    def overrides(self, line_id: str) -> tuple[Override, ...]:
        active = self.active_override(line_id)
        return (active,) if active else ()

    def baseline(self, line_id: str) -> CostBaseline | None:
        return next(iter(self.baselines(line_id)), None)

    def baselines(self, line_id: str) -> tuple[CostBaseline, ...]:
        """A made-up model at 1 USD for input and 4 USD for output, with 1 billion tokens a month."""
        if line_id == NEW_LINE_ID:
            return ()
        return (
            CostBaseline(
                id=f"sample-baseline-{line_id}",
                line_id=line_id,
                number=1,
                frozen_at=_DAY,
                frozen_by="Sample User",
                reason="",
                model="sample-model",
                path="direct:sample",
                currency="USD",
                input_micros=1_000_000,
                cached_input_micros=100_000,
                output_micros=4_000_000,
                price_id="sample-price",
                source_url=None,
                read_on=date(2026, 12, 19),
                tokens_per_month=1_000_000_000,
                input_share=Decimal("0.8"),
                cached_share_of_input=Decimal(0),
                volume_note="Sample",
                cost_per_month=Money(1_600_000_000, "USD"),
            ),
        )
