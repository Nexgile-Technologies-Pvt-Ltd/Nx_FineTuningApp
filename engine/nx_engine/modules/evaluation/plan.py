"""Who answers in a run: the subject, and the references it is compared with.

A plan is made once, when the run starts. A run that continues after a pause keeps it, so
that a new live version or another frontier model does not mix two comparisons.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum

from pydantic import TypeAdapter

from nx_engine.contracts.catalogue import Catalogue, ModelEntry, ModelKind, UnknownModelError
from nx_engine.contracts.evaluation import (
    AnswerSettings,
    ReferenceKind,
    Subject,
    SubjectKind,
    SubjectNotUsableError,
    TestSetKind,
)
from nx_engine.contracts.registry import Health, Registry, Version, VersionNotFoundError

ASKING = "1"
"""Raise this when the way a question is put to a model changes: old answers then no longer fit."""


class SideName(StrEnum):
    SUBJECT = "subject"
    FRONTIER = "frontier"
    LIVE = "live"
    BASE = "base"


NO_LIVE_VERSION = "There is no live version yet."
ITSELF = {
    SideName.FRONTIER: "The tested model is the frontier reference itself.",
    SideName.LIVE: "The tested version is the live one.",
}
"""Why there is nothing to compare with, although nothing is missing."""

REFERENCES = {
    ReferenceKind.FRONTIER: SideName.FRONTIER,
    ReferenceKind.LIVE: SideName.LIVE,
    ReferenceKind.BASE: SideName.BASE,
}


@dataclass(frozen=True, slots=True, kw_only=True)
class Side:
    """One model that answers every case of a run."""

    name: SideName
    label: str
    model_id: str
    """The ID in the catalogue. For a registered version it is the version's ID."""
    built_on: str | None = None
    """Set for a registered version: its base model, whose licence decides about each call."""
    hosted: bool = False
    prompt: str | None = None
    passage_provider: str | None = None
    settings: AnswerSettings = field(default_factory=AnswerSettings)
    asked_key: str = ""
    """A digest of everything that shapes an answer. Equal keys can share stored answers."""
    ask_again: bool = False
    """Only answers that were made after the start of the run count."""

    @property
    def is_version(self) -> bool:
        return self.built_on is not None


@dataclass(frozen=True, slots=True, kw_only=True)
class Plan:
    project_id: str | None
    sides: tuple[Side, ...]
    missing: Mapping[SideName, str] = field(default_factory=dict)
    """The references that cannot take part, with the reason in words."""

    def asking_again(self) -> Plan:
        """The subject answers every case now. The references keep their stored answers."""
        return replace(
            self,
            sides=tuple(
                replace(side, ask_again=side.name is SideName.SUBJECT) for side in self.sides
            ),
        )

    def without(self, name: SideName, reason: str) -> Plan:
        return Plan(
            project_id=self.project_id,
            sides=tuple(side for side in self.sides if side.name is not name),
            missing={**self.missing, name: reason},
        )


PLAN: TypeAdapter[Plan] = TypeAdapter(Plan)


@dataclass(frozen=True, slots=True, kw_only=True)
class LineSettings:
    """What the user chose for a model line."""

    line_id: str
    frontier_model_id: str | None = None
    """The model that shows what the best hosted models reach on this test set (EVL-4)."""
    frontier_prompt: str | None = None
    """Its system prompt. Left out, it gets the one of the test set."""


class Planner:
    def __init__(self, registry: Registry, catalogue: Catalogue) -> None:
        self._registry = registry
        self._catalogue = catalogue

    def plan(
        self,
        *,
        run_id: str,
        line_id: str,
        project_id: str | None,
        subject: Subject,
        prompt: str | None,
        settings: LineSettings,
        providers: Collection[str],
        kind: TestSetKind = TestSetKind.QUALITY,
    ) -> tuple[Subject, Plan]:
        """`prompt` is the test set's own. Raises SubjectNotUsableError."""
        subject, tested = self._subject(run_id, line_id, subject, prompt, providers)
        if kind is not TestSetKind.QUALITY:
            # The question is what tuning did, so only the model before it counts.
            base = self._base(subject, tested)
            if isinstance(base, str):
                return subject, Plan(
                    project_id=project_id, sides=(tested,), missing={SideName.BASE: base}
                )
            return subject, Plan(project_id=project_id, sides=(tested, base))
        sides, missing = [tested], {}
        for name, found in (
            (SideName.FRONTIER, self._frontier(settings, prompt, subject.settings)),
            (SideName.LIVE, self._live(line_id, prompt, subject.settings)),
        ):
            if isinstance(found, str):
                missing[name] = found
            elif found.asked_key == tested.asked_key:
                missing[name] = ITSELF[name]
            else:
                sides.append(found)
        return subject, Plan(project_id=project_id, sides=tuple(sides), missing=missing)

    def _base(self, subject: Subject, tested: Side) -> Side | str:
        if subject.kind is not SubjectKind.VERSION:
            return "This is not a tuned model, so there is no model before tuning."
        base = self._registry.get(tested.model_id).base
        try:
            entry = self._catalogue.get_model(base.model_id)
        except UnknownModelError:
            return f"The base model “{base.name}” is not in the catalogue any more."
        return make_side(
            SideName.BASE,
            entry.name,
            entry.id,
            tested.settings,
            built_on=self._built_on(entry),
            hosted=entry.kind is ModelKind.HOSTED,
            prompt=tested.prompt,
        )

    def _subject(
        self,
        run_id: str,
        line_id: str,
        subject: Subject,
        prompt: str | None,
        providers: Collection[str],
    ) -> tuple[Subject, Side]:
        settings = subject.settings
        if settings.repeats < 1 or settings.max_output_tokens < 1 or settings.temperature < 0:
            raise SubjectNotUsableError(
                "The settings for the answers are not possible.",
                next_step="Use at least 1 repeat, at least 1 token and no negative temperature.",
            )
        if subject.kind is SubjectKind.VERSION:
            version = self._version(line_id, subject.version_id)
            if subject.label in ("", version.id):
                subject = _labelled(subject, version.name)
            return subject, make_side(
                SideName.SUBJECT,
                subject.label,
                version.id,
                settings,
                built_on=version.base.model_id,
                prompt=subject.prompt or prompt,
            )
        model_id = subject.model_id or ""
        try:
            entry = self._catalogue.get_model(model_id)
        except UnknownModelError as problem:
            raise SubjectNotUsableError(problem.detail, next_step=problem.next_step) from None
        if subject.kind is SubjectKind.RETRIEVAL and subject.passage_provider not in providers:
            raise SubjectNotUsableError(
                f"Nothing here finds passages under the name “{subject.passage_provider}”.",
                next_step="Choose a retrieval index that is ready, then start the run again.",
            )
        if subject.label == model_id:
            subject = _labelled(subject, entry.name)
        retrieval = subject.kind is SubjectKind.RETRIEVAL
        return subject, make_side(
            SideName.SUBJECT,
            subject.label,
            model_id,
            settings,
            built_on=self._built_on(entry),
            hosted=entry.kind is ModelKind.HOSTED,
            prompt=subject.prompt or prompt,
            passage_provider=subject.passage_provider if retrieval else None,
            # The documents behind a retrieval index change, so its answers are never used again.
            only_for=run_id if retrieval else None,
        )

    def _version(self, line_id: str, version_id: str | None) -> Version:
        try:
            version = self._registry.get(version_id or "")
        except VersionNotFoundError as problem:
            raise SubjectNotUsableError(problem.detail, next_step=problem.next_step) from None
        if version.line_id != line_id:
            raise SubjectNotUsableError(
                f"{version.name} belongs to another model line than this test set.",
                next_step="Choose a test set of the version's own model line.",
            )
        if version.health is not Health.OK:
            raise SubjectNotUsableError(
                f"{version.name} cannot be tested, because its files are damaged. "
                f"{version.health_reason or ''}".strip(),
                next_step="Restore its files from a backup, or train it again.",
            )
        return version

    def _frontier(
        self, settings: LineSettings, prompt: str | None, answers: AnswerSettings
    ) -> Side | str:
        if settings.frontier_model_id is None:
            return "No frontier reference is chosen for this model line."
        try:
            entry = self._catalogue.get_model(settings.frontier_model_id)
        except UnknownModelError:
            return f"The frontier model “{settings.frontier_model_id}” is not in the catalogue."
        return make_side(
            SideName.FRONTIER,
            entry.name,
            entry.id,
            answers,
            built_on=self._built_on(entry),
            hosted=entry.kind is ModelKind.HOSTED,
            prompt=settings.frontier_prompt or prompt,
        )

    def _built_on(self, entry: ModelEntry) -> str | None:
        """The catalogue names the version before as the parent. A call needs the base model."""
        if entry.kind is not ModelKind.TUNED:
            return None
        return self._registry.get(entry.id).base.model_id

    def _live(self, line_id: str, prompt: str | None, answers: AnswerSettings) -> Side | str:
        version = self._registry.live(line_id)
        if version is None:
            return NO_LIVE_VERSION
        if version.health is not Health.OK:
            return f"The files of the live version {version.name} are damaged."
        return make_side(
            SideName.LIVE,
            version.name,
            version.id,
            answers,
            built_on=version.base.model_id,
            prompt=prompt,
        )


def make_side(
    name: SideName,
    label: str,
    model_id: str,
    settings: AnswerSettings,
    *,
    built_on: str | None = None,
    hosted: bool = False,
    prompt: str | None = None,
    passage_provider: str | None = None,
    only_for: str | None = None,
) -> Side:
    shapes = {
        "asking": ASKING,
        "model": model_id,
        "prompt": prompt,
        "temperature": settings.temperature,
        "max_output_tokens": settings.max_output_tokens,
        "seed": settings.seed,
        "passages": passage_provider,
        "only_for": only_for,
    }
    text = json.dumps(shapes, sort_keys=True, ensure_ascii=False)
    return Side(
        name=name,
        label=label,
        model_id=model_id,
        built_on=built_on,
        hosted=hosted,
        prompt=prompt,
        passage_provider=passage_provider,
        settings=settings,
        asked_key=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )


def _labelled(subject: Subject, label: str) -> Subject:
    return Subject(
        kind=subject.kind,
        label=label,
        version_id=subject.version_id,
        model_id=subject.model_id,
        prompt=subject.prompt,
        passage_provider=subject.passage_provider,
        settings=subject.settings,
    )
