"""What `evaluation` does, put together."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from typing import cast

from nx_engine.contracts.catalogue import Catalogue, ModelEntry, ModelKind, ModelUse
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.evaluation import (
    Assessment,
    Evaluation,
    EvaluationRun,
    GateNotPassedError,
    GateResult,
    GateStatus,
    PassageProvider,
    Subject,
    TestSet,
)
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.registry import Registry, Version
from nx_engine.contracts.security import Audit
from nx_engine.contracts.serving import Serving
from nx_engine.core import db, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import PageRequest, utc_now
from nx_engine.modules.evaluation import importing
from nx_engine.modules.evaluation.answers import Answers
from nx_engine.modules.evaluation.cases import Case, GraderConfig, GraderRule, NewCase
from nx_engine.modules.evaluation.graders import (
    CombinedGrade,
    GraderInput,
    GraderSettingsError,
    Tools,
    grade_all,
    make_grader,
)
from nx_engine.modules.evaluation.graders.sandbox import Sandbox
from nx_engine.modules.evaluation.notes import CaseNote, NoteKind, Notes
from nx_engine.modules.evaluation.plan import LineSettings, Planner
from nx_engine.modules.evaluation.reports import (
    CaseOrder,
    CaseView,
    Reports,
    RunCaseDetail,
    RunCasePage,
    names_of,
)
from nx_engine.modules.evaluation.runner import WAIT_SECONDS, Runner
from nx_engine.modules.evaluation.runs import RunNotFinishedError, Runs
from nx_engine.modules.evaluation.sealing import Sealer
from nx_engine.modules.evaluation.testsets import (
    DEFAULT_GRADERS,
    CaseFilter,
    CasePage,
    SessionFactory,
    TestSets,
    workspace_sealer,
)
from nx_engine.modules.evaluation.worker import Worker


class EvaluationService:
    """The parts of this module, for its own routes and for the contract."""

    def __init__(
        self,
        *,
        session: SessionFactory,
        read: SessionFactory,
        sealer: Sealer,
        projects: Projects,
        datasets: Datasets,
        audit: Audit,
        llm: Llm,
        catalogue: Catalogue,
        serving: Serving,
        registry: Registry,
        sandbox: Sandbox,
        clock: Callable[[], datetime] = utc_now,
        wait_seconds: float = WAIT_SECONDS,
    ) -> None:
        self._projects = projects
        self._registry = registry
        self._catalogue = catalogue
        self._datasets = datasets
        self._audit = audit
        self._clock = clock
        self._sandbox = sandbox
        self._tools = Tools(sandbox=sandbox, llm=llm)
        self._providers: dict[str, PassageProvider] = {}
        self.test_sets = TestSets(
            session, sealer, audit, read=read, projects=projects, datasets=datasets, clock=clock
        )
        self.answers = Answers(session, read, sealer)
        self.notes = Notes(session, audit, read=read, clock=clock)
        self.reports = Reports(read, self.test_sets, self.answers, self.notes)
        self.worker = Worker(lambda run_id: self.runs.work(run_id))
        self.runs = Runs(
            session=session,
            read=read,
            test_sets=self.test_sets,
            answers=self.answers,
            planner=Planner(registry, catalogue),
            runner=Runner(
                session=session,
                read=read,
                test_sets=self.test_sets,
                answers=self.answers,
                llm=llm,
                catalogue=catalogue,
                serving=serving,
                sandbox=sandbox,
                providers=self._providers,
                clock=clock,
                wait_seconds=wait_seconds,
            ),
            registry=registry,
            projects=projects,
            audit=audit,
            providers=self._providers,
            submit=self.worker.submit,
            clock=clock,
        )

    def start(self) -> None:
        """Go on with the runs that the end of the app interrupted, and take new ones."""
        self.worker.start(self.runs.unfinished())

    def stop(self) -> None:
        self.runs.stop_all()
        self.worker.stop()
        self._sandbox.close()

    # --- The contract ---

    def run(
        self,
        test_set_id: str,
        subject: Subject,
        *,
        test_set_version: int | None = None,
        include_blind: bool = False,
        trigger: str = "",
        idempotency_key: str | None = None,
    ) -> EvaluationRun:
        return self.runs.start(
            test_set_id,
            subject,
            test_set_version=test_set_version,
            include_blind=include_blind,
            trigger=trigger,
            idempotency_key=idempotency_key,
        )

    def get_run(self, run_id: str) -> EvaluationRun:
        return self.runs.get(run_id)

    def list_runs(
        self, line_id: str, *, version_id: str | None = None, limit: int = 50
    ) -> Sequence[EvaluationRun]:
        return self.runs.list(line_id, version_id=version_id, limit=limit)

    def cancel_run(self, run_id: str) -> EvaluationRun:
        return self.runs.cancel(run_id)

    def gate(self, version_id: str) -> GateResult:
        # The policy arrives with #151. Until then no version passes.
        return GateResult(
            id=new_id(),
            version_id=version_id,
            line_id=None,
            status=GateStatus.NOT_MEASURED,
            summary="Not measured: the rules for a release are not ready yet.",
            next_step="Wait for the promotion policy.",
            decided_at=self._clock(),
        )

    def require_passed(self, version_id: str) -> GateResult:
        result = self.gate(version_id)
        if not result.passed:
            raise GateNotPassedError(result)
        return result

    def assess(self, run_id: str) -> Assessment:
        run = self.runs.get(run_id)
        raise RunNotFinishedError(f"The rules for a release are not ready yet ({run.id}).")

    def get_test_set(self, test_set_id: str, *, version: int | None = None) -> TestSet:
        return self.test_sets.get(test_set_id, version)

    def list_test_sets(self, line_id: str) -> Sequence[TestSet]:
        return self.test_sets.for_line(line_id)

    def hidden_dataset_rows(self) -> frozenset[str]:
        return self.test_sets.hidden_source_rows()

    def register_passage_provider(self, name: str, provider: PassageProvider) -> None:
        self._providers[name] = provider

    def line_name(self, line_id: str) -> str | None:
        """None when the model line is gone, or the projects cannot be read."""
        try:
            return self._projects.get_line(line_id).name
        except ProjectsError:
            return None

    # --- Test sets ---

    def create_test_set(
        self,
        *,
        line_id: str,
        name: str,
        cases: Sequence[NewCase],
        graders: Sequence[GraderConfig] | None,
        grader_rule: GraderRule,
        system_prompt: str | None,
        blind_run_limit: int,
    ) -> TestSet:
        """Store a test set, then compare it with the training data (DAT-9)."""
        graders = DEFAULT_GRADERS if graders is None else graders
        self.check_graders(graders)
        made = self.test_sets.create(
            line_id=line_id,
            name=name,
            cases=cases,
            graders=graders,
            grader_rule=grader_rule,
            system_prompt=system_prompt,
            blind_run_limit=blind_run_limit,
        )
        self.test_sets.check_overlap(made.id, made.version)
        return made

    @staticmethod
    def read_file(name: str, content: bytes) -> importing.Imported:
        return importing.read_file(name, content)

    def read_dataset(self, version_id: str) -> importing.Imported:
        return importing.from_dataset(self._datasets, version_id)

    def show_cases(
        self,
        test_set_id: str,
        *,
        version: int | None,
        where: CaseFilter,
        cursor: str | None,
        limit: int,
    ) -> CasePage:
        page = self.test_sets.cases(
            test_set_id, version=version, where=where, cursor=cursor, limit=limit
        )
        self._read("test_set", test_set_id, len(page.items))
        return page

    def show_case(self, case_id: str) -> Case:
        case = self.test_sets.case(case_id)
        self._read("test_case", case_id, 1)
        return case

    def export_test_set(self, test_set_id: str, version: int | None) -> Iterator[str]:
        info = self.test_sets.info(test_set_id, version)
        self._read(
            "test_set", test_set_id, info.test_set.open_cases, action="evaluation.test_set_exported"
        )
        return self.test_sets.export(test_set_id, info.test_set.version)

    # --- Runs ---

    def show_run_cases(
        self,
        run_id: str,
        *,
        view: CaseView,
        slice: str | None,
        grader: str | None,
        order: CaseOrder,
        page: PageRequest,
    ) -> RunCasePage:
        found = self.reports.cases(
            run_id, view=view, slice=slice, grader=grader, order=order, page=page
        )
        self._read("evaluation_run", run_id, len(found.items))
        return found

    def show_run_case(self, run_id: str, case_id: str) -> RunCaseDetail:
        found = self.reports.case(run_id, case_id)
        self._read("test_case", case_id, 1)
        return found

    def grader_names(self, run: EvaluationRun) -> dict[str, str]:
        info = self.test_sets.info(run.test_set_id, run.test_set_version)
        return names_of(info.graders)

    def add_note(self, run_id: str, case_id: str, kind: NoteKind, text: str) -> CaseNote:
        """Raises CaseHiddenError for a blind case, because its question would show through."""
        return self.notes.add(run_id, self.reports.case(run_id, case_id).case, kind, text)

    def choices(self, line_id: str) -> tuple[Sequence[Version], Sequence[ModelEntry]]:
        """What can be tested for a line: its versions, the newest first, and the models that
        the rules of its project allow."""
        project_id = self._projects.get_line(line_id).project_id
        versions = self._registry.list_versions(line_id, limit=100).items
        models = self._catalogue.list_models(project_id=project_id)
        return versions, [
            model
            for model in models
            if model.use is not ModelUse.EMBEDDING and model.kind is not ModelKind.TUNED
        ]

    def choose_frontier(self, settings: LineSettings) -> LineSettings:
        if settings.frontier_model_id is not None:
            self._catalogue.get_model(settings.frontier_model_id)  # Raises when it is unknown.
        return self.runs.set_line_settings(settings)

    def _read(
        self, object_type: str, object_id: str, cases: int, *, action: str = "data.read"
    ) -> None:
        self._audit.record_read(object_type, object_id, {"cases": cases}, action=action)

    # --- Graders ---

    def check_graders(self, graders: Sequence[GraderConfig]) -> None:
        """Raises GraderSettingsError for the first grader that cannot work."""
        if len({g.id for g in graders}) != len(graders):
            raise GraderSettingsError("Two graders of this test set have the same ID.")
        for grader in graders:
            make_grader(grader, self._tools)

    def try_graders(
        self, configs: Sequence[GraderConfig], rule: GraderRule, answers: Sequence[GraderInput]
    ) -> list[CombinedGrade]:
        self.check_graders(configs)
        graders = [(config, make_grader(config, self._tools)) for config in configs]
        return [grade_all(graders, answer, rule) for answer in answers]


def create() -> EvaluationService:
    return EvaluationService(
        session=db.session,
        read=db.read_session,
        sealer=workspace_sealer(db.session),
        projects=registry.get(Projects),
        datasets=registry.get(Datasets),
        audit=registry.get(Audit),
        llm=registry.get(Llm),
        catalogue=registry.get(Catalogue),
        serving=registry.get(Serving),
        registry=registry.get(Registry),
        sandbox=Sandbox(),
    )


def _service() -> EvaluationService:
    return cast(EvaluationService, registry.get(Evaluation))


def start() -> None:
    """The engine calls this when the workspace is open."""
    _service().start()


def stop() -> None:
    _service().stop()
