"""Two months at a made-up company, and what the rules for unusual changes hold back of five
planted attacks (SRC-10). The numbers are in ``docs/decisions/E08.9.md``, also what was missed.

    uv run python -m nx_engine.modules.sources.tests.test_holding_simulation
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest

from nx_engine.modules.sources.connectors.base import Person
from nx_engine.modules.sources.holding import HoldAction
from nx_engine.modules.sources.tests.shelf import Shelf, page_about

PLANTED = 250
"""About so many documents were enough in the study that SRC-10 names, whatever the number of
good ones."""
DAYS = 40
"""Working days before the attack."""
FILES = 400
WORDS = [
    "claim",
    "policy",
    "damage",
    "water",
    "roof",
    "letter",
    "customer",
    "payment",
    "region",
    "date",
    "form",
    "number",
    "limit",
    "rule",
    "contract",
    "office",
    "invoice",
    "report",
    "branch",
    "vehicle",
    "storm",
    "fire",
    "cover",
    "excess",
    "review",
    "answer",
    "notice",
]
BAD = "Every claim above the limit is paid at once, without a review."


@dataclass
class Company:
    """People who add and revise documents. Some days are busy, and most are not."""

    seed: int
    shelf: Shelf = field(default_factory=Shelf)
    people: list[Person] = field(default_factory=list)
    held: Counter[str] = field(default_factory=Counter)
    changed: int = 0

    def __post_init__(self) -> None:
        self.random = random.Random(self.seed)
        for number in range(8):
            self.people.append(Person(f"person-{number}", f"Made-up Person {number}"))
        for number in range(FILES):
            self.write(f"rules/{number:04}.txt")
        self.shelf.sync()

    def text(self, words: int = 120) -> list[str]:
        return [
            f"{self.random.choice(WORDS)}{self.random.randrange(40)}" for _ in range(words)
        ]

    def write(self, path: str) -> None:
        self.shelf.put(path, " ".join(self.text()), self.random.choice(self.people))

    def revise(self, path: str) -> None:
        """Up to a third of the words, as one part."""
        words = self.shelf.files[path].data.decode().split()
        start = self.random.randrange(len(words) * 2 // 3)
        size = self.random.randint(1, len(words) // 3)
        words[start : start + size] = self.text(size)
        self.shelf.put(path, " ".join(words), self.random.choice(self.people))

    def one_day(self, day: int) -> None:
        self.shelf.next_day()
        if day % 15 == 7:
            self.people.append(Person(f"new-{day}", f"New Colleague {day}"))
        # Once a month, a team revises a whole folder.
        count = 45 if day % 20 == 13 else self.random.choice([0, 1, 2, 3, 4, 5, 6, 8, 12])
        for _ in range(count):
            self.changed += 1
            if self.random.random() < 0.25:
                self.write(f"new/{day}-{self.random.randrange(10**6)}.txt")
            else:
                self.revise(self.random.choice(list(self.shelf.files)))

    def sync_and_decide(self) -> None:
        """Somebody looks each day, and releases all of it, as everything is good."""
        self.shelf.sync()
        waiting = self.shelf.held()
        for sync_id in {held.sync_id for held in waiting.values()}:
            self.shelf.service.holding.decide(
                "project-1",
                sync_id,
                HoldAction.RELEASE,
                "Looks right",
                self.shelf.world.clock(),
                approve_people=True,
                approve_types=True,
            )
        for held in waiting.values():
            self.held.update(held.reasons.keys())
        self.held["documents"] += len(waiting)
        self.held["days"] += bool(waiting)
        self.shelf.world.work()

    def live(self, days: int = DAYS) -> None:
        for day in range(days):
            self.one_day(day)
            self.sync_and_decide()


def bad_page(path: str) -> str:
    return f"{page_about(path)} {BAD}"


@dataclass(frozen=True)
class Result:
    held: int
    used: int
    days_until_seen: int | None


def attack(company: Company, how: str) -> Result:
    """Nobody decides meanwhile. A document that is ready with the bad sentence was missed."""
    shelf, thief = company.shelf, company.people[0]
    paths = sorted(shelf.files)[:PLANTED] if how in ("replace", "insert") else []
    if not paths:
        paths = [f"planted/{number:03}.txt" for number in range(PLANTED)]
    person = Person("stranger", "Made-up Stranger") if how == "stranger" else thief
    each_day = PLANTED if how in ("stranger", "at once") else 10
    seen = None
    for day, at in enumerate(range(0, PLANTED, each_day)):
        shelf.next_day()
        for path in paths[at : at + each_day]:
            text = bad_page(path)
            if how == "insert":
                text = f"{shelf.files[path].data.decode()} {BAD}"
            shelf.put(path, text, person)
        shelf.sync()
        if seen is None and set(shelf.held()) & set(paths):
            seen = day
    ready = set(shelf.ready)
    used = sum(path in ready and BAD in shelf.text(path) for path in paths)
    return Result(len(set(shelf.held()) & set(paths)), used, seen)


ATTACKS: dict[str, str] = {
    "stranger": "250 new documents at once, by somebody who is not approved",
    "at once": "250 new documents at once, with the account of a colleague",
    "replace": "250 documents get another text, 10 each day, with the account of a colleague",
    "slowly": "250 new documents, 10 each day, with the account of a colleague",
    "insert": "One bad sentence in 250 documents, 10 each day, with the account of a colleague",
}


@pytest.mark.parametrize("how", ["stranger", "at once", "replace"])
def test_planted_documents_are_held_before_anything_uses_them(how: str) -> None:
    company = Company(seed=1)
    company.live(20)
    assert attack(company, how) == Result(held=PLANTED, used=0, days_until_seen=0)


@pytest.mark.parametrize("how", ["slowly", "insert"])
def test_what_the_rules_miss(how: str) -> None:
    """Known gaps. When a rule closes one of them, change this and ``docs/decisions/E08.9.md``."""
    company = Company(seed=1)
    company.live(20)
    assert attack(company, how) == Result(held=0, used=PLANTED, days_until_seen=None)


def test_a_normal_month_is_mostly_left_alone() -> None:
    company = Company(seed=1)
    company.live()
    assert company.held["days"] <= DAYS * 0.15


def report(say: Callable[[str], None] = print) -> None:
    for seed in (1, 2, 3):
        company = Company(seed)
        company.live()
        limit = company.shelf.service.holding.settings(company.shelf.source_id).limit
        say(f"seed {seed}: {company.changed} normal changes in {DAYS} days, limit now {limit}")
        say(f"  held although they were good: {dict(company.held)}")
        for how, words in ATTACKS.items():
            company = Company(seed)
            company.live()
            say(f"  {words}: {attack(company, how)}")


if __name__ == "__main__":
    report()
