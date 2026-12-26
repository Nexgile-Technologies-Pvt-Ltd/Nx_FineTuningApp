"""Turns a finished training run into a candidate."""

from __future__ import annotations

import logging
from collections.abc import Mapping

from nx_engine.contracts import training as tr
from nx_engine.contracts.catalogue import Catalogue, Purpose, UnknownModelError
from nx_engine.contracts.datasets import Datasets, DatasetsError
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import (
    BaseModel,
    DatasetRef,
    DatasetRole,
    FileRole,
    InvalidVersionError,
    Method,
    NewVersion,
    Registry,
    RegistryError,
    TeacherRef,
    Version,
    VersionFile,
    VersionOrigin,
)
from nx_engine.modules.registry.ports import FileStore

_log = logging.getLogger(__name__)

_ROLES = {
    "adapter_model.safetensors": FileRole.ADAPTER,
    "adapters.safetensors": FileRole.ADAPTER,  # The name that MLX-LM uses.
    "adapter_config.json": FileRole.ADAPTER_CONFIG,
    "config.json": FileRole.CONFIG,
    "generation_config.json": FileRole.CONFIG,
    "run.yaml": FileRole.RUN_FILE,
}
_ENDED = frozenset({tr.RunState.SUCCEEDED, tr.RunState.FAILED, tr.RunState.CANCELLED})


class RunRegistrar:
    def __init__(
        self,
        *,
        registry: Registry,
        runs: tr.Training,
        projects: Projects,
        catalogue: Catalogue,
        datasets: Datasets,
        files: FileStore,
    ) -> None:
        self._registry = registry
        self._runs = runs
        self._projects = projects
        self._catalogue = catalogue
        self._datasets = datasets
        self._files = files

    def on_run_finished(self, data: Mapping[str, object]) -> Version | None:
        """Handles ``training.RUN_FINISHED``. Only a run that succeeded registers itself. The
        same event may arrive any number of times."""
        run = self._runs.get_run(str(data["run_id"]))
        if run.state is not tr.RunState.SUCCEEDED:
            return None
        return self._register(run, VersionOrigin.RUN, None)

    def catch_up(self, line_id: str) -> list[Version]:
        """Registers the runs that ended while nobody listened, for example because the app
        stopped between the end of a run and its registration."""
        done = []
        for run in reversed(self._runs.list_runs(line_id)):
            if run.state is tr.RunState.SUCCEEDED and self._registry.find_by_run(run.id) is None:
                try:
                    done.append(self._register(run, VersionOrigin.RUN, None))
                except RegistryError as error:
                    _log.warning("The run %s got no version: %s", run.id, error.detail)
        return done

    def catch_up_everywhere(self) -> None:
        for project in self._projects.list_projects():
            for line in self._projects.list_lines(project.id):
                self.catch_up(line.id)

    def register_by_hand(self, run_id: str, note: str) -> Version:
        """For a run that failed or was cancelled, and left a checkpoint."""
        run = self._runs.get_run(run_id)
        if run.state not in _ENDED:
            raise InvalidVersionError(
                "This run has not ended yet.", next_step="Wait for its end, or cancel it first."
            )
        failed = run.state is not tr.RunState.SUCCEEDED
        return self._register(run, VersionOrigin.FAILED_RUN if failed else VersionOrigin.RUN, note)

    def _register(self, run: tr.Run, origin: VersionOrigin, note: str | None) -> Version:
        files = self._runs.result_files(run.id)
        if not files:
            raise InvalidVersionError(
                "This run left no checkpoint that can be used.",
                next_step="Start the run again, or continue it from an earlier checkpoint.",
            )
        # A version is made once for each run, so it must not be made from files that are not there.
        project_id = self._projects.get_line(run.line_id).project_id
        if lost := [
            f.name
            for f in files
            if not self._files.exists(plain_digest(f.digest), project_id=project_id)
        ]:
            raise InvalidVersionError(
                f"The files of this run are not in the workspace: {', '.join(lost)}.",
                next_step="Restore the workspace from a backup, or start the run again.",
            )
        record = self._runs.record(run.id)
        spec = run.spec
        return self._registry.register(
            NewVersion(
                line_id=run.line_id,
                run_id=run.id,
                base=self._base(run),
                method=_method(spec),
                datasets=[
                    DatasetRef(
                        dataset_version_id=stage.dataset.version_id,
                        digest=plain_digest(stage.dataset.digest),
                        role=(
                            DatasetRole.PREFERENCE
                            if stage.method.compares
                            else DatasetRole.TRAINING
                        ),
                    )
                    for stage in spec.stages
                ],
                files=[
                    VersionFile(
                        name=file.name,
                        digest=plain_digest(file.digest),
                        size_bytes=file.size_bytes,
                        role=file_role(file.name),
                    )
                    for file in files
                ],
                owner_name=self._projects.get_line(run.line_id).owner_name,
                origin=origin,
                teachers=self._teachers(run),
                parent_version_id=self._parent(run),
                settings=_settings(run, record),
                precision=f"{spec.precision.weights_bits}bit",
                trained_at=record.ended_at if record is not None else run.ended_at,
                note=note,
            )
        )

    def _base(self, run: tr.Run) -> BaseModel:
        model = run.spec.base_model
        digest = self._runs.base_weights_digest(run.id)
        if digest is None:
            raise InvalidVersionError(
                f"The run does not say which weights of “{model.id}” it used, so the version "
                "could not be checked later.",
                next_step="Download the base model again, then repeat the run.",
            )
        name, licence = model.id, "unknown"
        try:
            entry = self._catalogue.get_model(model.id)
            name = entry.name
            if entry.weights_licence is not None:
                licence = entry.weights_licence.name
        except UnknownModelError:
            pass  # The run used it, so it is named by its ID, and its licence is "unknown".
        return BaseModel(
            model_id=model.id,
            name=name,
            revision=model.commit,
            digest=plain_digest(digest),
            licence=licence,
        )

    def _teachers(self, run: tr.Run) -> list[TeacherRef]:
        spec = run.spec
        found: dict[tuple[str, str | None], TeacherRef] = {}
        for model in spec.teachers:  # They scored the answers that this model wrote.
            terms = self._catalogue.licence_check(
                model.id,
                Purpose.TEACHER,
                project_id=run.project_id,
                line_id=run.line_id,
                job_id=run.id,
                only_look=True,
            ).terms_version
            found[model.id, terms] = TeacherRef(
                model_id=model.id, name=model.id, terms_version=terms
            )
        for stage in spec.stages:
            try:
                version = self._datasets.get_version(stage.dataset.version_id)
            except DatasetsError:
                continue  # The trace reports a dataset that is gone.
            for teacher in version.teachers:
                found.setdefault(
                    (teacher.model_id, teacher.terms_version),
                    TeacherRef(
                        model_id=teacher.model_id,
                        name=f"{teacher.model_id} ({teacher.provider})",
                        terms_version=teacher.terms_version,
                    ),
                )
        return list(found.values())

    def _parent(self, run: tr.Run) -> str | None:
        """The version this run went on from: a fork, or another run's adapter."""
        for run_id in (
            run.spec.start_from.run_id if run.spec.start_from is not None else None,
            run.parent_run_id,
        ):
            parent = self._registry.find_by_run(run_id) if run_id is not None else None
            if parent is not None:
                return parent.id
        return None


def plain_digest(digest: str) -> str:
    """``training`` writes ``sha256:<hex>``. The registry keeps the hexadecimal part."""
    return digest.removeprefix("sha256:")


def file_role(name: str) -> FileRole:
    if name in _ROLES:
        return _ROLES[name]
    if name.endswith(".safetensors"):
        return FileRole.WEIGHTS
    return FileRole.TOKENIZER if "token" in name else FileRole.OTHER


def _method(spec: tr.RunSpec) -> Method:
    """The last stage gives the name. ``_settings`` has the method of each stage."""
    last = spec.stages[-1].method
    if last is not tr.Method.SFT:
        try:
            return Method(last.value)
        except ValueError:  # newer than this list, and ``_settings`` says which one it was
            return Method.OTHER
    match spec.adapter.type:
        case tr.AdapterType.NONE:
            return Method.SFT_FULL
        case tr.AdapterType.DORA:
            return Method.SFT_DORA
        case tr.AdapterType.LORA:
            whole = spec.precision.weights_bits == 16
            return Method.SFT_LORA if whole else Method.SFT_QLORA


def _settings(
    run: tr.Run, record: tr.RunRecord | None
) -> dict[str, str | int | float | bool | None]:
    """What a person compares between versions. The run file holds every setting."""
    spec = run.spec
    settings: dict[str, str | int | float | bool | None] = {
        "seed": spec.seed,
        "tuning": spec.tuning_name,
        "run_file_digest": plain_digest(spec.digest),
    }
    if spec.adapter.type is not tr.AdapterType.NONE:  # Otherwise these have no meaning.
        settings["rank"] = spec.adapter.rank
        settings["alpha"] = spec.adapter.alpha
        settings["dropout"] = spec.adapter.dropout
    for number, stage in enumerate(spec.stages, start=1):
        for name, value in (
            ("method", stage.method.value),
            ("epochs", stage.settings.epochs),
            ("learning_rate", stage.settings.learning_rate),
            ("batch_size", stage.settings.batch_size),
            ("max_length", stage.settings.max_length),
            ("beta", stage.settings.beta),
        ):
            if value is not None:
                settings[f"stage_{number}_{name}"] = value
    if record is not None:
        settings["steps"] = record.steps
        settings["best_step"] = record.best_step
        settings["code_version"] = record.environment.code_version
        if record.adapter is not None:
            settings["adapter_format"] = record.adapter.format.value
    if run.sample or (record is not None and record.sample):
        settings["sample"] = True
    return settings
