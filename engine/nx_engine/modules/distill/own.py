"""Models that the customer tuned: versions of the registry as teachers (DST-11).

The catalogue shows such a version as a model that is built on another one, and its licence gate
looks at the base model and at everything that the version learned from. Here is what only the
registry and the datasets know: whether its files are there, what it is made of, and who may see
the documents behind it.
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, replace

from nx_engine.contracts.catalogue import Catalogue, CatalogueError, ModelEntry, ModelKind
from nx_engine.contracts.datasets import Datasets, DatasetsError
from nx_engine.contracts.distill import OwnTeacher
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import (
    Health,
    Registry,
    RegistryError,
    Version,
    VersionStatus,
    trained_version,
)
from nx_engine.contracts.training import (
    AdapterType,
    BaseModelRef,
    StartFrom,
    Training,
    TrainingError,
)

from .money import DistilProblem

NEWEST_OF_A_LINE = 5
"""So many versions of each model line are offered, and the live one (proposed). A list with every
version of a year helps nobody."""

NAMED_DOCUMENTS = 3


@dataclass(frozen=True, slots=True, kw_only=True)
class OwnVersions:
    catalogue: Catalogue
    datasets: Datasets
    projects: Projects
    training: Training
    versions: Registry

    def offered(self, project_id: str) -> list[ModelEntry]:
        """The versions of this project that can answer. Those of other projects learned from
        documents that the people of this one may not see."""
        found: dict[str, Version] = {}
        for line in self.projects.list_lines(project_id):
            newest = self.versions.list_versions(line.id, limit=NEWEST_OF_A_LINE).items
            for version in (*newest, self.versions.live(line.id)):
                if version is None or out_of_use(version) is not None:
                    continue
                # A build with fewer bits knows nothing that its original does not know.
                original = trained_version(version, self.versions.get)
                if original is version or out_of_use(original) is None:
                    found.setdefault(original.id, original)
        entries = []
        for version_id in found:
            with suppress(CatalogueError):  # Its base model is not in the catalogue any more.
                entries.append(self.catalogue.get_model(version_id))
        return entries

    def made_of(self, model: ModelEntry) -> OwnTeacher | None:
        """For the run file. None for every other model."""
        version = self._version(model)
        if version is None:
            return None
        return OwnTeacher(
            name=model.name,
            base=BaseModelRef(id=version.base.model_id, commit=version.base.revision),
            adapter=self.adapter_of(version),
        )

    def base_of(self, model: ModelEntry) -> ModelEntry:
        """The model whose files have the words and most of the weights, under its own name."""
        version = self._version(model)
        if version is None:
            return model
        return replace(self.catalogue.get_model(version.base.model_id), name=model.name)

    def problem(self, model: ModelEntry, project_id: str) -> DistilProblem | None:
        """Why this version cannot teach, whatever its licence says."""
        version = self._version(model)
        if version is None:
            return None
        if version.project_id != project_id:
            return DistilProblem(
                code="distill.teacher_of_another_project",
                detail=f"{model.name} belongs to another project, and it learned from the "
                "documents of that project.",
                next_step="Choose a version of this project, or a model of the catalogue.",
            )
        why = out_of_use(version)
        if why is None:
            return None
        return DistilProblem(
            code="distill.teacher_out_of_use",
            detail=f"{model.name} {why}",
            next_step="Choose another version, or a model of the catalogue.",
        )

    def about_its_documents(self, model: ModelEntry) -> list[str]:
        """A student can say what its teacher learned, so the same people may use it."""
        version = self._version(model)
        if version is None:
            return []
        limited: dict[str, None] = {}
        everyone = True
        for dataset_id in self._datasets_behind(version):
            try:
                audience = self.datasets.audience(dataset_id)
            except DatasetsError:  # Deleted since, so nobody can say who may see it.
                everyone = False
                continue
            everyone = everyone and audience.known and audience.everyone
            limited |= dict.fromkeys(audience.limited_by)
        if everyone:
            return []
        named = [f"“{name}”" for name in list(limited)[:NAMED_DOCUMENTS]]
        such_as = f", such as {', '.join(named)}" if named else ""
        return [
            f"{model.name} learned from documents that not everybody may see{such_as}. The student "
            "can repeat what is in them, so only the people who may use the teacher may use the "
            "student."
        ]

    def _datasets_behind(self, version: Version) -> list[str]:
        """Also those of the version that it went on from, and of its own teachers."""
        found: dict[str, None] = {}
        waiting, seen = [version.id], set[str]()
        while waiting:
            version_id = waiting.pop()
            if version_id in seen:
                continue
            seen.add(version_id)
            try:
                one = self.versions.get(version_id)
            except RegistryError:  # Most teachers are models of the catalogue.
                continue
            found |= dict.fromkeys(it.dataset_version_id for it in one.datasets)
            waiting += [teacher.model_id for teacher in one.teachers]
            if one.parent_version_id is not None:
                waiting.append(one.parent_version_id)
        return list(found)

    def _version(self, model: ModelEntry) -> Version | None:
        if model.kind is not ModelKind.TUNED:
            return None
        try:
            return self.versions.get(model.id)
        except RegistryError:
            return None

    def adapter_of(self, version: Version) -> StartFrom | None:
        """None for a whole model, and when the training is not there any more."""
        if not version.is_adapter:
            return None
        version = trained_version(version, self.versions.get)
        try:
            run, record = (
                self.training.get_run(version.run_id),
                self.training.record(version.run_id),
            )
        except TrainingError:
            return None
        if run.spec.adapter.type is AdapterType.NONE or record is None or record.adapter is None:
            return None
        return StartFrom(run_id=version.run_id, adapter_digest=record.adapter.digest)


def out_of_use(version: Version) -> str | None:
    """The end of a sentence that begins with the name."""
    if version.health is Health.DELETED:
        return "has no files any more. Somebody deleted them, or a time limit did."
    if version.health is Health.DAMAGED:
        return f"is damaged. {version.health_reason or ''}".strip()
    if version.held is not None:
        return f"was taken out of service: {version.held.reason}"
    if version.status is VersionStatus.RETIRED:
        return "is out of use."
    return None
