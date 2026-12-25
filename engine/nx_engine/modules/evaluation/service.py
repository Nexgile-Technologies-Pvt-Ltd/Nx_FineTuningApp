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
    EvaluationError,
    EvaluationRun,
    GateNotPassedError,
    GateResult,
    GateStatus,
    PassageProvider,
    Subject,
    TestSet,
    TestSetKind,
)
from nx_engine.contracts.llm import CallContext, Llm
from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.registry import Registry, Version
from nx_engine.contracts.security import Audit
from nx_engine.contracts.serving import Serving
from nx_engine.core import db, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import PageRequest, utc_now
from nx_engine.modules.evaluation import importing, safety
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
from nx_engine.modules.evaluation.judges import JudgeCheckWork, JudgeMistake, JudgeReport, Judges
from nx_engine.modules.evaluation.labels import (
    Labelling,
    LabelNotFoundError,
    LabelPage,
    Labels,
    LabelTask,
)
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
from nx_engine.modules.evaluation.servers import Servers
from nx_engine.modules.evaluation.testsets import (
    DEFAULT_GRADERS,
    CaseFilter,
    CasePage,
    SessionFactory,
    TestSets,
    workspace_sealer,
)
from nx_engine.modules.evaluation.worker import Worker


class GraderNotFoundError(EvaluationError):
    code = "evaluation.grader_not_found"
    status = 404
    next_step = "Load the test set again. Its graders may have changed."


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
        self.labels = Labels(
            session,
            audit,
            read=read,
            test_sets=self.test_sets,
            answers=self.answers,
            clock=clock,
        )
        servers = Servers(catalogue, serving)
        self.worker = Worker("nx-evaluation", lambda run_id: self.runs.work(run_id))
        self.checker = Worker("nx-judges", lambda check_id: self.judges.work(check_id))
        self.counter = Worker("nx-labels", lambda run_id: self.runs.count_again(run_id))
        self.judges = Judges(
            session=session,
            read=read,
            labels=self.labels,
            servers=servers,
            llm=llm,
            audit=audit,
            submit=self.checker.submit,
            clock=clock,
            wait_seconds=wait_seconds,
        )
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
                servers=servers,
                sandbox=sandbox,
                providers=self._providers,
                find_label=self.labels.find,
                clock=clock,
                wait_seconds=wait_seconds,
            ),
            registry=registry,
            projects=projects,
            labels=self.labels,
            audit=audit,
            providers=self._providers,
            submit=self.worker.submit,
            clock=clock,
        )

    def start(self) -> None:
        """Go on with the runs that the end of the app interrupted, and take new ones."""
        self.worker.start(self.runs.unfinished())
        self.checker.start(self.judges.unfinished())
        self.counter.start(self.runs.to_count_again())

    def stop(self) -> None:
        self.runs.stop_all()
        self.judges.stop_all()
        for worker in (self.worker, self.checker, self.counter):
            worker.stop()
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

    def add_safety_set(self, line_id: str) -> TestSet:
        """The public safety cases for a model line. A line has one such set, so a second
        call returns the first one."""
        for test_set in self.test_sets.for_line(line_id):
            if test_set.kind is TestSetKind.SAFETY:
                return test_set
        made = self.test_sets.create(
            line_id=line_id,
            name=safety.SET_NAME,
            cases=safety.suite().cases,
            graders=safety.SAFETY_GRADERS,
            reason=f"Public safety cases, version {safety.suite().version}",
            kind=TestSetKind.SAFETY,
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

    # --- People and judges ---

    def grader(self, test_set_id: str, grader_id: str, version: int | None = None) -> GraderConfig:
        """Left out, `version` is the one in use."""
        for grader in self.test_sets.info(test_set_id, version).graders:
            if grader.id == grader_id:
                return grader
        raise GraderNotFoundError(f"This test set has no grader with the ID {grader_id}.")

    def judge_reports(self, test_set_id: str) -> Sequence[JudgeReport]:
        info = self.test_sets.info(test_set_id)
        return [
            self.judges.report(test_set_id, grader)
            for grader in info.graders
            if grader.kind == "judge"
        ]

    def judge_mistakes(self, test_set_id: str, grader_id: str) -> Sequence[JudgeMistake]:
        found = self.judges.mistakes(test_set_id, self.grader(test_set_id, grader_id))
        self._read("test_set", test_set_id, len(found))
        return found

    def compare_judge(self, test_set_id: str, grader_id: str) -> JudgeCheckWork:
        grader = self.grader(test_set_id, grader_id)
        line = self._projects.require_writable(self.test_sets.get(test_set_id).line_id)
        return self.judges.start(
            test_set_id, grader, CallContext(project_id=line.project_id, line_id=line.id)
        )

    def draw_answers(
        self, test_set_id: str, grader_id: str, *, count: int, run_id: str | None
    ) -> Labelling:
        grader = self.grader(test_set_id, grader_id)
        self._projects.require_writable(self.test_sets.get(test_set_id).line_id)
        self.labels.draw(test_set_id, grader, count=count, run_id=run_id)
        return self.next_answer(test_set_id, grader_id, after=None)

    def next_answer(self, test_set_id: str, grader_id: str, *, after: int | None) -> Labelling:
        found = self.labels.progress(test_set_id, self.grader(test_set_id, grader_id), after=after)
        if found.next is not None:
            self._read("test_case", found.next.case_id, 1)
        return found

    def labelled_answers(
        self, test_set_id: str, grader_id: str, *, cursor: str | None, limit: int
    ) -> LabelPage:
        grader = self.grader(test_set_id, grader_id)
        found = self.labels.done(test_set_id, grader, cursor=cursor, limit=limit)
        self._read("test_set", test_set_id, len(found.items))
        return found

    def show_label(self, label_id: str) -> LabelTask:
        found = self.labels.get([label_id]).get(label_id)
        if found is None:
            raise LabelNotFoundError(f"There is no answer to label with the ID {label_id}.")
        self._read("test_case", found.case_id, 1)
        return found

    def label(self, label_id: str, passed: bool, reason: str) -> LabelTask:
        """Label an answer or correct its label, and bring finished runs up to date."""
        change = self.labels.set(label_id, passed, reason)
        for run_id in self.runs.label_changed(
            change.test_set_id, change.task.case_id, change.answer_id
        ):
            self.counter.submit(run_id)
        return change.task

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
