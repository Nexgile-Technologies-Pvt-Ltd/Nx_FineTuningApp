"""From the inputs of a user to an estimate in plain words."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from fractions import Fraction

from nx_engine.contracts.catalogue import Catalogue, CatalogueError, ModelEntry
from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    Compute,
    ComputeError,
    ModelShape,
    Workload,
)
from nx_engine.contracts.datasets import Datasets, DatasetVersion
from nx_engine.contracts.fit import FitError
from nx_engine.contracts.pricing import (
    GpuPrice,
    PriceAnswer,
    PriceStatus,
    Pricing,
    TokenMix,
    TokenPrice,
    blend,
    percent,
    round_half_even,
)
from nx_engine.core.types import Money

from . import words
from .inputs import FitEstimateInputs, FitTrainingInput
from .payback import (
    BreakEven,
    Case,
    CaseInput,
    FitCaseName,
    FitMissing,
    FitOutcome,
    Serving,
    break_even,
    judge,
    work_out,
)
from .result import (
    FitBreakEven,
    FitCase,
    FitEstimateResult,
    FitPrice,
    FitQuestion,
    FitTrainingCost,
)

DEFAULT_CURRENCY = "USD"


@dataclass(slots=True)
class _Found:
    """What was looked up, and what is missing."""

    currency: str
    questions: list[FitQuestion] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)

    def ask(self, about: FitMissing, text: str, next_step: str) -> None:
        self.questions.append(FitQuestion(about=about, text=text, next_step=next_step))

    @property
    def missing(self) -> set[FitMissing]:
        return {question.about for question in self.questions}

    def micros(self, amount: Money | None, what: str) -> Fraction:
        """An amount that the user typed. Nothing is ever converted."""
        if amount is None:
            return Fraction(0)
        if amount.amount_micros < 0:
            raise FitError("amount_negative", f"{what} is below zero.", "Enter 0 or more.")
        if amount.currency != self.currency:
            raise FitError(
                "other_currency",
                f"{what} is in {amount.currency}, and the replaced model is priced in "
                f"{self.currency}. The app does not convert currencies.",
                f"Enter it in {self.currency}.",
            )
        return Fraction(amount.amount_micros)


@dataclass(frozen=True, slots=True, kw_only=True)
class ServingFound:
    """The GPUs of an estimate with their price, and the question when it is not known."""

    currency: str
    serving: Serving
    price: FitPrice | None
    question: FitQuestion | None


class Calculator:
    def __init__(
        self, pricing: Pricing, compute: Compute, catalogue: Catalogue, datasets: Datasets
    ) -> None:
        self._pricing = pricing
        self._compute = compute
        self._catalogue = catalogue
        self._datasets = datasets

    def __call__(self, given: FitEstimateInputs, now: datetime) -> FitEstimateResult:
        answer = self._token_price(given, now)
        found = _Found(currency=answer.price.currency if answer.price else _typed(given))
        if given.volume is None:
            found.ask(
                FitMissing.VOLUME,
                "How many tokens does this task use in a month?",
                "Import the token use of this task, or enter your best number.",
            )
        per_million, replaced = self._replaced(given, answer, found)
        serving, gpu = self._serving(given, now, found)
        version = self._dataset(given)
        one_time = self._one_time(given, version, found)
        self._explain(given, found)

        cases: dict[FitCaseName, Case] = {}
        if given.volume is not None and per_million is not None and one_time is not None:
            low, high = given.volumes()
            for name, volume, cost in (
                (FitCaseName.LOW, low, one_time[1]),
                (FitCaseName.EXPECTED, given.volume, (one_time[0] + one_time[1]) / 2),
                (FitCaseName.HIGH, high, one_time[0]),
            ):
                case = work_out(
                    CaseInput(name=name, volume=volume, one_time=cost),
                    per_million,
                    serving,
                    given.months,
                )
                if case is not None:
                    cases[name] = case
        running = with_training = None
        if per_million is not None:
            running = break_even(per_million, serving)
            if one_time is not None:
                spread = (one_time[0] + one_time[1]) / 2 / given.months
                with_training = break_even(per_million, serving, spread_per_month=spread)

        story = _Story(given, found, serving, cases, with_training or running)
        outcome = judge(cases, found.missing)
        headline, detail, next_step = story.tell(outcome)
        currency = found.currency
        return FitEstimateResult(
            outcome=outcome,
            currency=currency,
            headline=headline,
            detail=detail,
            next_step=next_step,
            questions=found.questions,
            cases=[_case(case, currency) for case in cases.values()],
            replaced_price=replaced,
            gpu_price=gpu,
            training=None
            if one_time is None
            else FitTrainingCost(
                low=_money(one_time[0], currency),
                high=_money(one_time[1], currency),
                basis=one_time[2],
            ),
            break_even=break_even_words(running) if running else None,
            break_even_with_training=break_even_words(with_training) if with_training else None,
            gpu_note=story.gpus(),
            peak_tokens_per_second=None
            if given.volume is None
            else round_half_even(serving.peak_speed(given.volume)),
            assumptions=found.assumptions,
            left_out=found.left_out,
            dataset_rows=version.row_count if version else None,
        )

    # prices

    def serving(self, given: FitEstimateInputs, now: datetime) -> ServingFound:
        """Only the GPUs, in the currency of the estimate."""
        answer = self._token_price(given, now)
        found = _Found(currency=answer.price.currency if answer.price else _typed(given))
        serving, price = self._serving(given, now, found)
        asked = (one for one in found.questions if one.about is FitMissing.GPU_PRICE)
        return ServingFound(
            currency=found.currency, serving=serving, price=price, question=next(asked, None)
        )

    def replaced(self, given: FitEstimateInputs, now: datetime) -> FitPrice | None:
        """What 1M tokens of the replaced model cost at that time, or None when nobody knows."""
        answer = self._token_price(given, now)
        found = _Found(currency=answer.price.currency if answer.price else _typed(given))
        return self._replaced(given, answer, found)[1]

    def _token_price(self, given: FitEstimateInputs, now: datetime) -> PriceAnswer[TokenPrice]:
        if given.replaces is None:
            return PriceAnswer(
                status=PriceStatus.UNKNOWN,
                reason="Which model does this work today?",
                next_step="Choose it from the price book. The tuned model would replace it.",
            )
        return self._pricing.price(given.replaces.model, given.replaces.path, now)

    @staticmethod
    def _replaced(
        given: FitEstimateInputs, answer: PriceAnswer[TokenPrice], found: _Found
    ) -> tuple[Fraction | None, FitPrice | None]:
        price = answer.price
        if price is None:
            found.ask(FitMissing.REPLACED_PRICE, answer.reason, answer.next_step)
            return None, None
        shares = given.input_share, 1 - given.input_share
        mix = TokenMix(*shares, given.cached_share_of_input, given.typical_input_tokens)
        blended = blend(price, mix)
        return blended.exact_micros, FitPrice(
            price_id=price.id,
            text=f"{price.model}, {percent(shares[0])} input and {percent(shares[1])} output",
            amount=_money(blended.exact_micros, price.currency),
            per="1M tokens",
            source_url=price.source_url,
            read_on=price.read_on,
            notes=list(blended.used),
        )

    def _serving(
        self, given: FitEstimateInputs, now: datetime, found: _Found
    ) -> tuple[Serving, FitPrice | None]:
        chosen = given.serving
        hourly: Fraction | None = None
        shown: FitPrice | None = None
        if chosen.own_hourly is not None:
            hourly = found.micros(chosen.own_hourly, "The rate for your own GPU")
            shown = FitPrice(
                price_id=None, text="Your own GPUs", amount=chosen.own_hourly, per="GPU hour"
            )
            found.assumptions.append(
                "Your own GPUs count as free, because their rate is 0. Work that they cannot do "
                "meanwhile is left out."
                if hourly == 0
                else "Your own GPUs count at the internal rate that you entered."
            )
        elif chosen.gpu is not None and chosen.path is not None:
            answer = self._pricing.gpu_price(chosen.gpu, chosen.path, now, found.currency)
            price: GpuPrice | None = answer.price
            if price is None:
                found.ask(FitMissing.GPU_PRICE, answer.reason, answer.next_step)
            else:
                hourly = Fraction(price.hourly_micros)
                shown = FitPrice(
                    price_id=price.id,
                    text=price.gpu,
                    amount=_money(price.hourly_micros, price.currency),
                    per="GPU hour",
                    source_url=price.source_url,
                    read_on=price.read_on,
                )
        else:
            found.ask(
                FitMissing.GPU_PRICE,
                "What does one GPU cost in an hour?",
                "Choose a GPU from the price book, or enter the internal rate of your own GPU. "
                "Zero is allowed.",
            )
        serving = Serving(
            gpu_hour=hourly,
            at_least=chosen.at_least,
            hours_per_month=Fraction(chosen.hours_per_month),
            other_per_month=found.micros(chosen.other_per_month, "The other monthly cost"),
            tokens_per_second=None
            if chosen.tokens_per_second is None
            else Fraction(chosen.tokens_per_second),
            peak_factor=Fraction(chosen.peak_factor),
        )
        if serving.tokens_per_second is None:
            found.ask(
                FitMissing.SPEED,
                "How many tokens a second does one GPU process with this model?",
                "Measure it with a model of the same size, and enter the number.",
            )
        return serving, shown

    # one-time cost

    def _dataset(self, given: FitEstimateInputs) -> DatasetVersion | None:
        if given.dataset_version_id is None:
            return None
        return self._datasets.get_version(given.dataset_version_id)

    def _one_time(
        self, given: FitEstimateInputs, version: DatasetVersion | None, found: _Found
    ) -> tuple[Fraction, Fraction, str] | None:
        """The lowest and the highest one-time cost, and what they rest on."""
        training = given.training
        other = found.micros(given.other_one_time, "The other one-time cost")
        one_run = self._one_run(training, version, found)
        if one_run is None:
            return None
        low, high, basis = one_run
        runs = "1 run" if training.runs == 1 else f"{training.runs:,} runs"
        found.assumptions.append(
            f"It takes {runs} until a model is good enough. {basis}"
            if training.runs
            else "No training run is counted."
        )
        return low * training.runs + other, high * training.runs + other, basis

    def _one_run(
        self, training: FitTrainingInput, version: DatasetVersion | None, found: _Found
    ) -> tuple[Fraction, Fraction, str] | None:
        if training.runs == 0:
            return Fraction(0), Fraction(0), ""
        if training.low is not None:
            low = found.micros(training.low, "The cost of a run")
            high = low
            if training.high is not None:
                high = found.micros(training.high, "The high cost of a run")
            source = training.note or "Its source was not written down."
            return low, high, f"The cost of one run was entered by hand. {source}"
        ask = "Choose a base model and a dataset, or enter the cost of one run. Zero is allowed."
        if training.model_id is None or version is None or training.average_tokens is None:
            found.ask(FitMissing.TRAINING_COST, "What does one training run cost?", ask)
            return None
        try:
            estimate = self._compute.estimate(
                Workload(
                    model=_shape(self._catalogue.get_model(training.model_id)),
                    weight_bits=training.weight_bits,
                    rows=version.row_count,
                    epochs=float(training.epochs),
                    average_tokens=training.average_tokens,
                ),
                training.target_id,
            )
        except (ComputeError, CatalogueError, FitError) as error:
            found.ask(FitMissing.TRAINING_COST, error.detail, ask)
            return None
        cost = estimate.cost
        if cost.low_micros is None or cost.high_micros is None or cost.currency is None:
            if training.target_id == LOCAL_TARGET_ID:
                return (
                    Fraction(0),
                    Fraction(0),
                    "Training on this computer counts as free, because no price was entered.",
                )
            found.ask(
                FitMissing.TRAINING_COST, "The cost of a run on this server is not known.", ask
            )
            return None
        low = found.micros(Money(amount_micros=cost.low_micros, currency=cost.currency), "A run")
        high = found.micros(Money(amount_micros=cost.high_micros, currency=cost.currency), "A run")
        return low, high, f"Estimate for one run: {cost.basis}"

    # words

    @staticmethod
    def _explain(given: FitEstimateInputs, found: _Found) -> None:
        hours = words.plain(given.serving.hours_per_month)
        found.assumptions.insert(
            0,
            f"All {hours} hours a month are paid, also those in which the GPUs are idle.",
        )
        found.assumptions.append("The tuned model uses as many tokens as the model it replaces.")
        if given.volume is not None and None in (given.volume_low, given.volume_high):
            found.assumptions.append(
                "The low and the high volume are 25% below and above the expected one."
            )
        if given.serving.tokens_per_second is not None:
            peak = words.plain(given.serving.peak_factor)
            found.assumptions.append(f"The busiest time has {peak} times the average load.")
        found.left_out.append("The time of your staff.")
        if given.other_one_time is None:
            found.left_out.append("Preparing data, labelling and test cases.")
        if given.serving.other_per_month is None:
            found.left_out.append("Storage, network and support.")
        if given.cached_share_of_input == 0:
            found.left_out.append("Prompt caching, which makes the replaced model cheaper.")


@dataclass(frozen=True, slots=True)
class _Story:
    given: FitEstimateInputs
    found: _Found
    serving: Serving
    cases: dict[FitCaseName, Case]
    needed: BreakEven | None

    def tell(self, outcome: FitOutcome) -> tuple[str, str, str]:
        """The headline, the numbers behind it, and the next step."""
        if outcome is FitOutcome.UNKNOWN:
            question = next(q for q in self.found.questions if q.about is not FitMissing.SPEED)
            return question.text, self._needs(), question.next_step
        expected, high = self.cases[FitCaseName.EXPECTED], self.cases[FitCaseName.HIGH]
        if outcome is FitOutcome.PAYS:
            detail = self._saves(expected)
            if self.cases[FitCaseName.LOW].net <= 0:
                low = words.tokens(self.cases[FitCaseName.LOW].volume)
                detail += f" In the low case, with {low} tokens a month, it does not pay back."
            return self._pays_back(expected), detail, "Go on with the fit check."
        if outcome is FitOutcome.UNCERTAIN and expected.net > 0:
            peak = words.tokens(round_half_even(self.serving.peak_speed(expected.volume)))
            together = "it has" if expected.gpus == 1 else "together they have"
            return (
                f"It is not known whether {words.gpus(expected.gpus)} can carry the load.",
                f"At the busiest time {together} to process {peak} tokens a second. "
                f"If that works: {self._pays_back(expected)}",
                "Measure how many tokens a second one GPU processes with a model of this size, "
                "and enter the number.",
            )
        if outcome is FitOutcome.UNCERTAIN:
            return (
                "It is uncertain whether tuning pays back.",
                f"It pays back only in the high case, with {words.tokens(high.volume)} tokens a "
                f"month. {self._falls_short(expected)}",
                "Find out how many tokens this task really uses, or let a named person overrule "
                "this with a reason.",
            )
        return (
            "Tuning would not pay back.",
            self._falls_short(expected),
            "Go on with a model that you can buy. Check again when the volume or a price changes.",
        )

    def _pays_back(self, case: Case) -> str:
        if case.one_time == 0:
            return "Tuning pays from the first month."
        time = words.months(case.payback_months or Fraction(0))
        return f"Tuning pays back in {time}."

    def _saves(self, case: Case) -> str:
        money = self._money
        return (
            f"It would save {money(case.saving_per_month)} a month: today these tokens cost "
            f"{money(case.replaced_per_month)}, and {words.gpus(case.gpus)} would cost "
            f"{money(case.serving_per_month)}."
        )

    def _falls_short(self, case: Case) -> str:
        money = self._money
        if case.saving_per_month > 0:
            return (
                f"It would save {money(case.saving_per_month)} a month. That does not bring back "
                f"{money(case.one_time)} in {self.given.months} months."
            )
        text = (
            f"{words.gpus(case.gpus)} would cost {money(case.serving_per_month)} a month, and "
            f"today these tokens cost {money(case.replaced_per_month)}."
        )
        needed = self.needed
        if needed is not None and needed.volume is not None and case.volume >= needed.volume:
            return f"{text} This volume needs one GPU more than it can pay for."
        if needed is None or needed.volume is None:
            return f"{text} {self._needs()}".strip()
        return f"{text} {self._needs()} This task has {words.tokens(case.volume)}."

    def _needs(self) -> str:
        if self.needed is None:
            return ""
        if self.needed.volume is None:
            return "More tokens do not help, because each GPU costs more than it can save."
        if self.needed.volume == 0:
            return "It pays from the first token, because the GPUs cost nothing."
        return f"It pays back from {words.tokens(self.needed.volume)} tokens a month."

    def gpus(self) -> str:
        """Why it needs this number of GPUs."""
        least = self.serving.at_least
        carries = self.serving.tokens_per_gpu
        if carries is None:
            return f"Nobody has measured yet whether {words.gpus(least)} can carry the load."
        one = (
            f"One GPU carries {words.tokens(carries)} tokens a month, with room for a busiest time "
            f"of {words.plain(self.serving.peak_factor)} times the average."
        )
        if self.given.volume is None:
            return one
        volume = words.tokens(self.given.volume)
        count = self.serving.gpus_for(self.given.volume)
        if count > least:
            return f"{one} So {volume} tokens need {words.gpus(count)}, and not {least}."
        return f"{one} So {words.gpus(count)} can carry {volume} tokens."

    def _money(self, micros: Fraction) -> str:
        return words.money(micros, self.found.currency)


def _typed(given: FitEstimateInputs) -> str:
    """The currency to go on with when the price of the replaced model is not known."""
    amounts: Iterable[Money | None] = (
        given.serving.own_hourly,
        given.training.low,
        given.serving.other_per_month,
        given.other_one_time,
    )
    return next((amount.currency for amount in amounts if amount), DEFAULT_CURRENCY)


def _shape(model: ModelEntry) -> ModelShape:
    if model.parameters.value is None:
        raise FitError(
            "size_unknown",
            f"The size of {model.name} is not known, so a run cannot be estimated.",
            "Enter the cost of one run.",
        )
    numbers = model.architecture
    if numbers is None:
        return ModelShape(parameters=model.parameters.value)
    return ModelShape(
        parameters=model.parameters.value,
        layers=numbers.layers,
        hidden_size=numbers.hidden_size,
        attention_heads=numbers.attention_heads,
        key_value_heads=numbers.key_value_heads,
        intermediate_size=numbers.intermediate_size,
        vocabulary_size=numbers.vocabulary_size,
        architecture=numbers.name,
    )


def _money(micros: Fraction | int, currency: str) -> Money:
    return Money(amount_micros=round_half_even(Fraction(micros)), currency=currency)


def _case(case: Case, currency: str) -> FitCase:
    return FitCase(
        name=case.name,
        volume=case.volume,
        gpus=case.gpus,
        busy_percent=None if case.busy_share is None else round(float(case.busy_share * 100), 1),
        replaced_per_month=_money(case.replaced_per_month, currency),
        serving_per_month=_money(case.serving_per_month, currency),
        saving_per_month=_money(case.saving_per_month, currency),
        one_time=_money(case.one_time, currency),
        net=_money(case.net, currency),
        payback_months=None
        if case.payback_months is None
        else round(float(case.payback_months), 2),
    )


def break_even_words(found: BreakEven) -> FitBreakEven:
    if found.tokens is None:
        return FitBreakEven(
            tokens=None, gpus=None, text="Never. Each GPU costs more than it can save."
        )
    text = f"{words.tokens(found.tokens)} tokens a month"
    if found.gpus is not None and found.tokens:
        text += f", with {words.gpus(found.gpus)}"
    return FitBreakEven(tokens=found.tokens, gpus=found.gpus, text=text)
