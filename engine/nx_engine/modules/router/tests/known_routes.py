"""Made-up test cases whose best model is known (RTR-15). No customer, contract or claim here
is real.

Each question is one of three kinds of work. The small model does the simple ones, the
calculating model does those with sums, and only the large model does all of them. So anybody
can say which model a question should get, and a test can count how often a router model finds it.
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

SIMPLE, SUMS, LEGAL = "simple", "sums", "legal"

_START = {
    SIMPLE: (
        "Where can I find the form for my",
        "What is the state of the claim about my",
        "Please send me a copy of the letter about my",
        "Until when can I report the damage to my",
        "Which documents do you need for my",
    ),
    SUMS: (
        "Calculate the refund after the deductible for my",
        "How much is left of the yearly limit after the damage to my",
        "Add up the three invoices and take off the discount for my",
        "What percentage of the repair costs do you pay for my",
        "Work out the new monthly premium when I insure my",
    ),
    LEGAL: (
        "Compare both contracts and explain which clause covers my",
        "Explain why the exclusion of gross negligence applies to my",
        "Is the refusal of the claim lawful after the deadline for my",
        "Summarise the legal position when two insurers are liable for my",
        "Which court ruling decides about the shared liability for my",
    ),
}
_THINGS = [
    "car",
    "house",
    "boat",
    "bicycle",
    "roof",
    "cellar",
    "garden",
    "window",
    "dog",
    "phone",
    "piano",
    "caravan",
    "shed",
]
_EVENTS = ["storm", "flood", "theft", "fire", "hail", "accident", "burglary"]

#: How likely a good answer is, for each kind.
SMALL = {SIMPLE: 0.96, SUMS: 0.30, LEGAL: 0.25}
CALCULATING = {SIMPLE: 0.93, SUMS: 0.95, LEGAL: 0.30}
LARGE = {SIMPLE: 0.97, SUMS: 0.96, LEGAL: 0.94}

#: The best route is the cheapest model that does this kind well.
BEST = {SIMPLE: "small", SUMS: "calculating", LEGAL: "large"}
MODELS: Mapping[str, Mapping[str, float]] = {
    "small": SMALL,
    "calculating": CALCULATING,
    "large": LARGE,
}


@dataclass(frozen=True, slots=True)
class KnownCase:
    kind: str
    question: str
    passed: Mapping[str, bool]


def known_cases(
    count: int,
    seed: int = 1,
    *,
    models: Mapping[str, Mapping[str, float]] = MODELS,
    kinds: Sequence[str] = (SIMPLE, SUMS, LEGAL),
    text_says_it: bool = True,
) -> list[KnownCase]:
    """With ``text_says_it=False``, the results have nothing to do with the question. Then a
    router model has nothing to learn, whatever it believes."""
    chance = random.Random(seed)
    cases = []
    for _ in range(count):
        kind = chance.choice(kinds)
        question = (
            f"{chance.choice(_START[kind])} {chance.choice(_THINGS)} after the "
            f"{chance.choice(_EVENTS)}, contract {chance.randrange(10_000)}?"
        )
        real = kind if text_says_it else chance.choice(kinds)
        passed = {name: chance.random() < says[real] for name, says in models.items()}
        cases.append(KnownCase(kind, question, passed))
    return cases
