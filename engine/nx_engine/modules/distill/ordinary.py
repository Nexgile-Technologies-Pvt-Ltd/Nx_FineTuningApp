"""The ordinary fine-tune that the distilled student is compared with (DST-7).

It is the same model with the same settings, trained by the normal trainer on answers that people
wrote. So the comparison shows what the teacher was worth, and not what other settings were worth.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import batched
from threading import Lock

from nx_engine.contracts.datasets import (
    DatasetRow,
    Datasets,
    DatasetsError,
    DatasetVersion,
    ReviewState,
    RowKind,
    RowOrigin,
    Split,
    VersionState,
)
from nx_engine.contracts.distill import DistillError, OrdinaryRun
from nx_engine.contracts.evaluation import TestSet
from nx_engine.core import registry

from .experts import answer_of, as_new_row
from .prompts import PromptSource, tokens_of
from .sets import PromptSet

FEWEST = 20
"""The app does not suggest an ordinary fine-tune on fewer answers (proposed). Somebody can still
choose such a dataset."""

NONE_NAMED = "Neither the prompts nor the expert rows come from a dataset with answers."


class OrdinaryError(DistillError):
    code = "distill.ordinary_not_usable"
    next_step = "Choose another dataset for the ordinary fine-tune, or do without it."


@dataclass(frozen=True, slots=True, kw_only=True)
class Labelled:
    """A dataset version, and what it has for an ordinary fine-tune."""

    version_id: str
    digest: str
    name: str
    rows: int
    """The training rows with an answer that a person wrote or approved."""
    by_a_model: int
    """Training rows that a model wrote and nobody approved."""
    in_test_data: int
    """Training rows that ask the same as a test case of this model line."""
    tokens: int
    """Of questions and answers, a guess."""
    longest_tokens: int

    @property
    def problem(self) -> str | None:
        """Why it cannot show what is possible without a teacher."""
        if self.by_a_model:
            return (
                f"In “{self.name}”, a model wrote {_rows(self.by_a_model)} that nobody approved. A "
                "fine-tune on it would be a distillation too."
            )
        if self.in_test_data:
            return (
                f"In “{self.name}”, {_rows(self.in_test_data)} "
                f"{'asks' if self.in_test_data == 1 else 'ask'} the same as the test set. A "
                "fine-tune on it would look better than it is."
            )
        if self.rows == 0:
            return f"“{self.name}” has no training row with an answer."
        return None


def _rows(count: int) -> str:
    return "1 row" if count == 1 else f"{count:,} rows"


@dataclass(frozen=True, slots=True, kw_only=True)
class Suggestion:
    found: Labelled | None
    why_not: str = ""


class LabelledData:
    """Reads a version once. A frozen version never changes, and the plan asks for it often."""

    _KEEP = 8

    def __init__(self) -> None:
        self._known: dict[tuple[str, str, str | None, int | None], Labelled] = {}
        self._lock = Lock()

    def of(self, version: DatasetVersion, line_id: str, test_set: TestSet | None) -> Labelled:
        """Another version of the test set can have other cases, so it is read again then."""
        key = (
            version.id,
            line_id,
            test_set.id if test_set else None,
            test_set.version if test_set else None,
        )
        with self._lock:
            found = self._known.get(key)
            if found is None:
                found = _read(version, line_id)
                while len(self._known) >= self._KEEP:
                    del self._known[next(iter(self._known))]
                self._known[key] = found
        return found

    def chosen(
        self, choice: OrdinaryRun, project_id: str, line_id: str, test_set: TestSet | None
    ) -> Labelled:
        """Raises `DatasetsError` when the version is gone, and `OrdinaryError` when it cannot be
        used for this comparison."""
        version = registry.get(Datasets).get_version(choice.version_id)
        name = _name(version)
        if version.project_id != project_id:
            raise OrdinaryError(
                "The dataset for the ordinary fine-tune belongs to another project.",
                code="distill.dataset_of_another_project",
            )
        if version.state is not VersionState.FROZEN or version.digest is None:
            raise OrdinaryError(
                f"“{name}” is still a draft, so its rows can change.",
                code="distill.dataset_not_frozen",
                next_step="Freeze the dataset version, then choose it here.",
            )
        if version.digest.removeprefix("sha256:") != choice.digest.removeprefix("sha256:"):
            raise OrdinaryError(
                f"“{name}” does not have the content that this run file names. The digests differ.",
                code="distill.ordinary_changed",
            )
        found = self.of(version, line_id, test_set)
        if found.problem is not None:
            raise OrdinaryError(found.problem)
        return found

    def suggest(
        self,
        prompts: PromptSet,
        expert_version_id: str | None,
        line_id: str,
        test_set: TestSet | None,
    ) -> Suggestion:
        """The dataset that the prompts come from, or the one with the expert rows."""
        of_the_prompts = (
            str(prompts.details["version_id"]) if prompts.source is PromptSource.DATASET else None
        )
        why_not = NONE_NAMED
        for version_id in (of_the_prompts, expert_version_id):
            if version_id is None:
                continue
            try:
                version = registry.get(Datasets).get_version(version_id)
            except DatasetsError:  # Somebody deleted it.
                continue
            if version.state is not VersionState.FROZEN:
                continue
            found = self.of(version, line_id, test_set)
            if found.problem is None and found.rows >= FEWEST:
                return Suggestion(found=found)
            if why_not is NONE_NAMED:
                why_not = found.problem or (
                    f"“{found.name}” has only {found.rows:,} answers that people wrote."
                )
        return Suggestion(found=None, why_not=why_not)


def _name(version: DatasetVersion) -> str:
    return f"{version.dataset_name}, version {version.number}"


def _by_a_model(row: DatasetRow) -> bool:
    return (
        row.origin is RowOrigin.TEACHER
        and row.written_by is None
        and row.review not in (ReviewState.ACCEPTED, ReviewState.EDITED)
    )


def _read(version: DatasetVersion, line_id: str) -> Labelled:
    datasets = registry.get(Datasets)
    count = by_a_model = in_test_data = tokens = longest = 0
    rows = (
        row
        for row in datasets.iter_rows(version.id)
        if row.kind is RowKind.CHAT
        and row.split is Split.TRAIN
        and row.review is not ReviewState.REJECTED
        and answer_of(row)
    )
    for part in batched(rows, 1000):
        in_test_data += len(datasets.find_test_overlaps(line_id, [as_new_row(row) for row in part]))
        for row in part:
            if _by_a_model(row):
                by_a_model += 1
                continue
            count += 1
            whole = tokens_of(message.content or "" for message in row.messages)
            tokens += whole
            longest = max(longest, whole)
    assert version.digest is not None
    return Labelled(
        version_id=version.id,
        digest=version.digest,
        name=_name(version),
        rows=count,
        by_a_model=by_a_model,
        in_test_data=in_test_data,
        tokens=tokens,
        longest_tokens=longest,
    )
