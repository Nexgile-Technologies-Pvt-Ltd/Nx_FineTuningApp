"""What `evaluation` does, put together."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextlib import suppress
from dataclasses import replace
from datetime import datetime
from types import EllipsisType
from typing import cast

from nx_engine.contracts.catalogue import Catalogue, ModelEntry, ModelKind, ModelUse, Purpose
from nx_engine.contracts.curation import ChunkNotFoundError, Curation
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.evaluation import (
    RUN_FINISHED_TOPIC,
    AnswerGrade,
    AnswerToGrade,
    Assessment,
    CaseResult,
    Evaluation,
    EvaluationError,
    EvaluationRun,
    GateNotPassedError,
    GateResult,
    LiveScore,
    LiveScorer,
    PassageProvider,
    RunComparison,
    SourcedCase,
    Subject,
    TestSet,
    TestSetKind,
)
from nx_engine.contracts.evaluation import CaseChange as SourcedChange
from nx_engine.contracts.llm import CallContext, CancelToken, Llm, Message
from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.registry import TOPIC_STATUS_CHANGED, Registry, RegistryError, Version
from nx_engine.contracts.security import Audit, Retention, Security
from nx_engine.contracts.serving import Serving
from nx_engine.contracts.traces import Traces
from nx_engine.core import db, events, registry
from nx_engine.core.types import PageRequest, utc_now
from nx_engine.modules.evaluation import exports, general, importing, results, safety, tasks
from nx_engine.modules.evaluation.answers import Answers
from nx_engine.modules.evaluation.cases import Case, GraderConfig, GraderRule, NewCase
from nx_engine.modules.evaluation.checks import Checks
from nx_engine.modules.evaluation.conversations import WHY, Conversations, UsedForTrainingError
from nx_engine.modules.evaluation.gates import Gates
from nx_engine.modules.evaluation.general import GeneralReport
from nx_engine.modules.evaluation.graders import (
    KINDS,
    CombinedGrade,
    GraderInput,
    GraderSettingsError,
    Tools,
    grade_all,
    make_grader,
)
from nx_engine.modules.evaluation.graders.base import GraderKind
from nx_engine.modules.evaluation.graders.package import PREFIX
from nx_engine.modules.evaluation.graders.sandbox import Sandbox
from nx_engine.modules.evaluation.judges import JudgeCheckWork, JudgeMistake, JudgeReport, Judges
from nx_engine.modules.evaluation.labels import (
    Labelling,
    LabelNotFoundError,
    LabelPage,
    Labels,
    LabelTask,
)
from nx_engine.modules.evaluation.leaks.service import LeakTests
from nx_engine.modules.evaluation.line import EvaluationOfALine
from nx_engine.modules.evaluation.live import LiveAnswers
from nx_engine.modules.evaluation.notes import CaseNote, NoteKind, Notes
from nx_engine.modules.evaluation.packages import GraderPackages
from nx_engine.modules.evaluation.plan import LineSettings, Planner
from nx_engine.modules.evaluation.policy import (
    Policies,
    PolicyNotValidError,
    ReleasePolicy,
    ReleasePolicyVersion,
)
from nx_engine.modules.evaluation.reports import (
    CaseOrder,
    CaseView,
    Reports,
    RunCaseDetail,
    RunCasePage,
    names_of,
)
from nx_engine.modules.evaluation.runner import WAIT_SECONDS, Runner
from nx_engine.modules.evaluation.runs import Publish, Runs
from nx_engine.modules.evaluation.safety import SafetyReport
from nx_engine.modules.evaluation.sealing import Sealer
from nx_engine.modules.evaluation.servers import Servers
from nx_engine.modules.evaluation.single import SingleAnswers
from nx_engine.modules.evaluation.sourced import SourcedCases
from nx_engine.modules.evaluation.testsets import (
    BLIND_RUN_LIMIT,
    DEFAULT_GRADERS,
    CaseChange,
    CaseFilter,
    CasePage,
    CasesNotValidError,
    SessionFactory,
    TestSets,
    need_reason,
    workspace_sealer,
)
from nx_engine.modules.evaluation.worker import Worker

type Listen = Callable[[Sequence[str], events.Listener], Callable[[], None]]


class GraderNotFoundError(EvaluationError):
    code = "evaluation.grader_not_found"
    status = 404
    next_step = "Load the test set again. Its graders may have changed."


class NothingToExportError(EvaluationError):
    code = "evaluation.nothing_to_export"
    status = 409
    next_step = "Read its report on the page of the run."


class EvaluationService:
    """The parts of this module, for its own routes and for the contract."""

    def __init__(
        self,
        *,
        session: SessionFactory,
        read: SessionFactory,
        sealer: Sealer,
        projects: Projects,
        curation: Curation,
        datasets: Datasets,
        audit: Audit,
        retention: Retention,
        llm: Llm,
        catalogue: Catalogue,
        serving: Serving,
        registry: Registry,
        traces: Callable[[], Traces],
        sandbox: Sandbox,
        publish: Publish = lambda _topic, _data: None,
        listen: Listen = lambda _topics, _listener: lambda: None,
        clock: Callable[[], datetime] = utc_now,
        wait_seconds: float = WAIT_SECONDS,
        with_jobs: bool = False,
    ) -> None:
        """`with_jobs`: each run is also a job of the app, see `tasks.py`. `traces` may raise
        `ModuleNotAvailableError`: evaluation works without that module."""
        self._with_jobs = with_jobs
        self._projects = projects
        self._registry = registry
        self._catalogue = catalogue
        self._curation = curation
        self._datasets = datasets
        self._audit = audit
        self._retention = retention
        self._clock = clock
        self._sandbox = sandbox
        self.packages = GraderPackages(
            session, audit, read=read, projects=projects, sandbox=sandbox, clock=clock
        )
        self._tools = Tools(sandbox=sandbox, llm=llm, find_package=self.packages.find)
        self._providers: dict[str, PassageProvider] = {}
        self.test_sets = TestSets(
            session, sealer, audit, read=read, projects=projects, datasets=datasets, clock=clock
        )
        self.conversations = Conversations(traces)
        self.sourced = SourcedCases(
            self.test_sets, self._test_set_changed, may_add=self._refuse_training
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
        self.policies = Policies(session, audit, read=read, projects=projects, clock=clock)
        servers = Servers(catalogue, serving, llm)
        self.worker = Worker("nx-evaluation", lambda run_id: self.runs.work(run_id))
        self.checker = Worker("nx-judges", self._check_judge)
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
                tools=self._tools,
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
            submit=self._hand_over,
            work_on=self.worker.submit,
            measure_leaks=lambda run_id: self.leaks.measure(run_id),
            publish=publish,
            clock=clock,
        )
        self.leaks = LeakTests(
            session=session,
            read=read,
            test_sets=self.test_sets,
            answers=self.answers,
            registry=registry,
            datasets=datasets,
            audit=audit,
            runs=self.runs,
            clock=clock,
        )
        self.live = LiveAnswers(
            test_sets=self.test_sets,
            policies=self.policies,
            judges=self.judges,
            line_settings=self.runs.line_settings,
            projects=projects,
            catalogue=catalogue,
            serving=serving,
            llm=llm,
        )

        self.single = SingleAnswers(
            test_sets=self.test_sets,
            judges=self.judges,
            servers=servers,
            tools=self._tools,
            llm=llm,
        )
        self.gatekeeper = Worker("nx-gates", lambda line_id: self.gates.refresh(line_id))
        self._listen = listen
        self._stop_listening: Callable[[], None] = lambda: None
        self.gates = Gates(
            session=session,
            read=read,
            policies=self.policies,
            test_sets=self.test_sets,
            runs=self.runs,
            answers=self.answers,
            judges=self.judges,
            registry=registry,
            audit=audit,
            publish=publish,
            clock=clock,
        )

        self.checks = Checks(
            runs=self.runs, gates=self.gates, policies=self.policies, registry=registry
        )
        self.line = EvaluationOfALine(
            session, read, registry=registry, datasets=datasets, gate=self.gate
        )

    def start(self) -> None:
        """Go on with the runs that the end of the app interrupted, and take new ones."""
        self._projects.register(self.line)
        self.gatekeeper.start()
        self._stop_listening = self._listen(
            [RUN_FINISHED_TOPIC, TOPIC_STATUS_CHANGED],
            lambda group: self.decide_again(*(event.data.get("line_id") for event in group)),
        )
        self.worker.start()
        for run_id in self.runs.unfinished():
            self._hand_over(run_id, go_on=False)
        self.checker.start(self.judges.unfinished())
        self.counter.start(self.runs.to_count_again())

    def _hand_over(self, run_id: str, *, go_on: bool = True) -> None:
        """A run waits. `go_on` is False for one that waited already when the app started: its
        job may be paused, and then it stays so."""
        if not self._with_jobs:
            self.runs.go_on(run_id)
            return
        row = self.runs.row(run_id)
        project_id = self._projects.get_line(row.line_id).project_id
        label = str(row.subject["label"])
        tasks.hand_over(run_id, project_id=project_id, label=label, go_on=go_on)

    def stop(self) -> None:
        self._stop_listening()
        self.runs.stop_all()
        self.judges.stop_all()
        for worker in (self.worker, self.checker, self.counter, self.gatekeeper):
            worker.stop()
        self._sandbox.close()

    def decide_again(self, *line_ids: object) -> None:
        """Something changed that a decision may rest on. `gate` would notice it anyway. This
        tells those who listen, without waiting until somebody asks."""
        for line_id in dict.fromkeys(line_ids):
            if isinstance(line_id, str):
                self.gatekeeper.submit(line_id)

    # --- The contract ---

    def run(
        self,
        test_set_id: str,
        subject: Subject,
        *,
        test_set_version: int | None = None,
        include_blind: bool = False,
        ask_again: bool = False,
        trigger: str = "",
        idempotency_key: str | None = None,
    ) -> EvaluationRun:
        return self.runs.start(
            test_set_id,
            subject,
            test_set_version=test_set_version,
            include_blind=include_blind,
            ask_again=ask_again,
            trigger=trigger,
            idempotency_key=idempotency_key,
        )

    def get_run(self, run_id: str) -> EvaluationRun:
        return self.runs.get(run_id)

    def list_runs(
        self, line_id: str, *, version_id: str | None = None, limit: int = 50
    ) -> Sequence[EvaluationRun]:
        return self.runs.list(line_id, version_id=version_id, limit=limit, with_leak_tests=False)

    def compare_runs(self, run_id: str, reference_run_id: str) -> RunComparison:
        return results.compare_runs(
            self.runs.get(run_id), self.runs.get(reference_run_id), self.runs.subject_cases
        )

    def case_results(self, run_id: str) -> Sequence[CaseResult]:
        return self.reports.case_results(run_id)

    def cancel_run(self, run_id: str) -> EvaluationRun:
        return self.runs.cancel(run_id)

    def gate(self, version_id: str) -> GateResult:
        return self.gates.gate(version_id)

    def require_passed(self, version_id: str) -> GateResult:
        result = self.gate(version_id)
        if not result.passed:
            raise GateNotPassedError(result)
        return result

    def assess(self, run_id: str) -> Assessment:
        return self.gates.assess(run_id)

    def get_test_set(self, test_set_id: str, *, version: int | None = None) -> TestSet:
        return self.test_sets.get(test_set_id, version)

    def list_test_sets(self, line_id: str) -> Sequence[TestSet]:
        return self.test_sets.for_line(line_id)

    def judge_models(self, test_set_id: str, *, version: int | None = None) -> Sequence[str]:
        return self.single.judge_models(test_set_id, version)

    def grade_answers(
        self,
        test_set_id: str,
        answers: Sequence[AnswerToGrade],
        *,
        version: int | None = None,
        purpose: Purpose = Purpose.JUDGE_REPORTING,
        context: CallContext | None = None,
        cancel: CancelToken | None = None,
    ) -> Sequence[AnswerGrade]:
        return self.single.grade(
            test_set_id,
            answers,
            version=version,
            purpose=purpose,
            context=context or CallContext(),
            cancel=cancel or CancelToken(),
        )

    def live_scorer(self, line_id: str) -> LiveScorer:
        return self.live.scorer(line_id)

    def score_live_answer(
        self,
        line_id: str,
        messages: Sequence[Message],
        answer: str,
        *,
        job_id: str,
        local_only: bool = False,
        cancel: CancelToken | None = None,
    ) -> LiveScore:
        [score] = self.score_live_answers(
            line_id, messages, [answer], job_id=job_id, local_only=local_only, cancel=cancel
        )
        return score

    def score_live_answers(
        self,
        line_id: str,
        messages: Sequence[Message],
        answers: Sequence[str],
        *,
        job_id: str,
        local_only: bool = False,
        cancel: CancelToken | None = None,
    ) -> tuple[LiveScore, ...]:
        return self.live.score(
            line_id, messages, answers, job_id=job_id, local_only=local_only, cancel=cancel
        )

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

    def version_name(self, version_id: str) -> str | None:
        """None when the registry does not know the version."""
        try:
            return self._registry.get(version_id).name
        except RegistryError:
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
        graders = self.usable_graders(line_id, DEFAULT_GRADERS if graders is None else graders)
        self._refuse_training(line_id, cases)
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

    def change_test_set(
        self,
        test_set_id: str,
        *,
        base_version: int,
        reason: str,
        add: Sequence[NewCase],
        update: Sequence[CaseChange],
        remove: Sequence[str],
        allow: Sequence[str],
        drop_blind: bool,
        graders: Sequence[GraderConfig] | None,
        grader_rule: GraderRule | None,
        system_prompt: str | EllipsisType | None,
        put_in_use: bool,
    ) -> TestSet:
        line_id = self.test_sets.get(test_set_id).line_id
        if graders is not None:
            graders = self.usable_graders(line_id, graders)
        self._refuse_training(
            line_id, [*add, *self.sourced.new_questions(test_set_id, base_version, update)]
        )
        made = self.test_sets.change(
            test_set_id,
            base_version=base_version,
            reason=reason,
            add=add,
            update=update,
            remove=remove,
            allow=allow,
            drop_blind=drop_blind,
            graders=graders,
            grader_rule=grader_rule,
            system_prompt=system_prompt,
            put_in_use=put_in_use,
        )
        self._test_set_changed(made)
        return made

    def _refuse_training(self, line_id: str, cases: Sequence[NewCase]) -> None:
        if cases:
            project_id = self._projects.get_line(line_id).project_id
            self.conversations.refuse_training(project_id, cases)

    def use_test_set(self, test_set_id: str, version: int) -> TestSet:
        used = self.test_sets.put_in_use(test_set_id, version)
        self.decide_again(used.line_id)
        return used

    def cases_from(
        self, line_id: str, document_ids: Collection[str], *, earlier: bool = False
    ) -> Sequence[SourcedCase]:
        return self.sourced.cases_from(line_id, document_ids, earlier=earlier)

    def cases_with(
        self, line_id: str, texts: Collection[str], *, reason: str
    ) -> Sequence[SourcedCase]:
        return self.sourced.cases_with(line_id, texts, reason=reason)

    def delete_cases(self, test_set_id: str, keys: Collection[str], *, reason: str) -> TestSet:
        """The database refuses to delete rows under a legal hold. These rows stay and only lose
        their text, so we have to ask."""
        project_id = self._projects.get_line(self.test_sets.get(test_set_id).line_id).project_id
        self._retention.refuse_held(project_id=project_id, object_id=test_set_id)
        documents = {
            passage.document_id
            for case in self.test_sets.cases_of_all_versions(test_set_id)
            if case.key in keys
            for passage in case.text.passages
            if passage.document_id
        }
        for document_id in sorted(documents):
            self._retention.refuse_held(object_id=document_id)
        in_use, made = self.test_sets.delete(test_set_id, keys, reason=reason)
        if made is not None:
            self._test_set_changed(made)
        return in_use

    def forget_leak_texts(self, version_ids: Collection[str], *, reason: str) -> int:
        for line_id in self.leaks.lines_of(version_ids):
            project_id = self._projects.get_line(line_id).project_id
            self._retention.refuse_held(project_id=project_id, object_id=line_id)
        return self.leaks.forget(version_ids, reason=reason)

    def change_cases(
        self, test_set_id: str, changes: Sequence[SourcedChange], *, reason: str
    ) -> TestSet:
        return self.sourced.change(test_set_id, changes, reason=reason)

    def blind_case(self, case_id: str, *, reason: str) -> SourcedCase:
        return self.sourced.blind_case(case_id, reason=reason)

    def _test_set_changed(self, made: TestSet) -> None:
        """A new version is in use, so its overlap and each gate are worked out again."""
        self.test_sets.check_overlap(made.id, made.version)
        self.decide_again(made.line_id)

    def open_blind(self, test_set_id: str, version: int, *, reason: str) -> TestSet:
        opened = self.test_sets.open_blind(test_set_id, version, reason=reason)
        self.decide_again(opened.line_id)
        return opened

    def change_policy(
        self, line_id: str, policy: ReleasePolicy, *, base_version: int, reason: str
    ) -> ReleasePolicyVersion:
        wanted = policy.test_set_id
        if wanted is not None and not any(
            one.id == wanted and one.kind is TestSetKind.QUALITY
            for one in self.test_sets.for_line(line_id)
        ):
            raise PolicyNotValidError(
                "This test set cannot decide about a release of this model line.",
                next_step="Choose a test set of this line that is about right answers, and not "
                "about safety or general skills.",
            )
        made = self.policies.change(line_id, policy, base_version=base_version, reason=reason)
        self.decide_again(line_id)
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

    def add_general_set(self, line_id: str) -> TestSet:
        """The public tests of general skills for a model line. A second call returns the set
        that the line has."""
        for test_set in self.test_sets.for_line(line_id):
            if test_set.kind is TestSetKind.GENERAL:
                return test_set
        suite = general.suite()
        made = self.test_sets.create(
            line_id=line_id,
            name=general.SET_NAME,
            cases=suite.cases,
            graders=general.GENERAL_GRADERS,
            reason=f"Public tests of general skills, version {suite.version}",
            kind=TestSetKind.GENERAL,
        )
        self.test_sets.check_overlap(made.id, made.version)
        self.decide_again(line_id)
        return made

    def safety_report(self, run: EvaluationRun) -> SafetyReport | None:
        """With the floors that the rules of the line set now."""
        floors = self.policies.current(run.line_id).policy.safety_floors
        return self.runs.safety(run.id, floors)

    def general_report(self, run: EvaluationRun) -> GeneralReport | None:
        """With the limit that the rules of the line set now."""
        policy = self.policies.current(run.line_id)
        return self.runs.general(
            run.id,
            limit=policy.policy.general_limit,
            decides=self.gates.deciding(run.line_id, policy).quality,
        )

    def read_file(self, name: str, content: bytes, line_id: str | None) -> importing.Imported:
        """With a model line, a case that its model may have learned is a problem of its line."""
        found = importing.read_file(name, content)
        if line_id is None:
            return found
        return self._without_training(self._projects.get_line(line_id).project_id, found)

    def _without_training(self, project_id: str, found: importing.Imported) -> importing.Imported:
        taken = self.conversations.for_training(project_id, found.cases)
        return found.leave_out(taken, f"it asks {WHY}") if taken else found

    def read_dataset(self, version_id: str) -> importing.Imported:
        project_id = self._datasets.get_version(version_id).project_id
        texts: dict[str, str] = {}
        for chunk_id in importing.cited_chunks(self._datasets, version_id):
            try:
                chunk = self._curation.get_chunk(chunk_id)
            except ChunkNotFoundError:
                continue  # Rows that came from a file can name chunks that this app never had.
            if chunk.project_id == project_id:
                texts[chunk_id] = chunk.text
        found = importing.from_dataset(self._datasets, version_id, texts=texts)
        return self._without_training(project_id, found)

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

    def export_test_set(self, test_set_id: str, version: int | None = None) -> Iterator[str]:
        """JSON lines: a head with the version, then every case that may be shown."""
        info = self.test_sets.info(test_set_id, version)
        self._read(
            "test_set", test_set_id, info.test_set.open_cases, action="evaluation.test_set_exported"
        )
        return self.test_sets.export(
            test_set_id, info.test_set.version, packages=self.packages.files_of(info.graders)
        )

    def import_test_set(self, line_id: str, lines: Iterable[str], *, note: str) -> TestSet:
        head, found = importing.read_export(lines)
        if head is None:
            raise CasesNotValidError(
                "This is not an export of a test set.",
                ["The first line does not say what the test set is."],
            )
        if found.problems or not found.cases:
            raise CasesNotValidError(
                "The test set cannot be read completely, so nothing was brought in.",
                found.problems or ["There is no case in it."],
            )
        found = self._without_training(self._projects.get_line(line_id).project_id, found)
        if not found.cases:
            raise UsedForTrainingError("There is no case left.", found.problems)
        graders = self.usable_graders(line_id, self._brought_along(line_id, head))
        left_out = " and ".join(
            f"{count} {kind}{'case' if count == 1 else 'cases'}{which}"
            for count, kind, which in (
                (head.blind_cases_left_out, "blind ", ""),
                (len(found.problems), "", " that this project uses for training"),
            )
            if count
        )
        made = self.test_sets.create(
            line_id=line_id,
            name=head.name,
            cases=found.cases,
            graders=graders,
            grader_rule=head.grader_rule,
            system_prompt=head.system_prompt,
            blind_run_limit=head.blind_run_limit or BLIND_RUN_LIMIT,
            reason=need_reason(note, "Bringing in a test set")
            + (f" (without {left_out})" if left_out else ""),
            kind=head.kind,
        )
        self.test_sets.check_overlap(made.id, made.version)
        return made

    def _brought_along(self, line_id: str, head: importing.ExportHead) -> Sequence[GraderConfig]:
        """The graders of an export. Its packages are added to this project, like any other
        package, and have another ID here."""
        if not head.own_graders:
            return head.graders
        project_id = self._projects.get_line(line_id).project_id
        here = {
            kind: f"{PREFIX}{self.packages.add(project_id, content).id}"
            for kind, content in head.own_graders.items()
        }
        return [replace(one, kind=here.get(one.kind, one.kind)) for one in head.graders]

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

    def export_run(self, run_id: str) -> bytes:
        """A ZIP file with the cases, scores and reasons, and only totals of the blind cases."""
        run = self.runs.get(run_id)
        test_set = self.test_sets.info(run.test_set_id, run.test_set_version)
        kind = test_set.test_set.kind
        if kind is TestSetKind.LEAKS:
            raise NothingToExportError(
                "A leak test has no scores. Its questions are texts from the training data."
            )
        version = None
        if run.subject.version_id is not None:
            with suppress(RegistryError):
                version = self._registry.get(run.subject.version_id)
        made = exports.make(
            exports.ExportedRun(
                run=run,
                test_set=test_set,
                version=version,
                rules=self.assess(run_id) if kind is TestSetKind.QUALITY else None,
                line_name=self.line_name(run.line_id),
                exported_at=self._clock(),
            ),
            self.reports.every_case(run_id),
        )
        shown = test_set.test_set.open_cases
        self._read("evaluation_run", run_id, shown, action="evaluation.run_exported")
        return made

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
        chosen = self.runs.set_line_settings(settings)
        self.decide_again(settings.line_id)
        return chosen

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
        self.decide_again(self.test_sets.get(change.test_set_id).line_id)
        return change.task

    def _check_judge(self, check_id: str) -> None:
        self.judges.work(check_id)
        self.decide_again(self.judges.line_of(check_id))

    # --- Graders ---

    def usable_graders(
        self, line_id: str, graders: Sequence[GraderConfig]
    ) -> Sequence[GraderConfig]:
        """The graders as a test set of this line keeps them."""
        project_id = self._projects.get_line(line_id).project_id
        named = self.packages.named(graders, project_id)
        self.check_graders(named)
        return named

    def grader_kinds(self, line_id: str | None) -> list[GraderKind]:
        """The kinds of this app and, for a line, the own graders of its project."""
        if line_id is None:
            return list(KINDS.values())
        project_id = self._projects.get_line(line_id).project_id
        return [*KINDS.values(), *self.packages.kinds(project_id)]

    def check_graders(self, graders: Sequence[GraderConfig]) -> None:
        """Raises GraderSettingsError for the first grader that cannot work."""
        if len({g.id for g in graders}) != len(graders):
            raise GraderSettingsError("Two graders of this test set have the same ID.")
        for grader in graders:
            make_grader(grader, self._tools)

    def try_graders(
        self,
        configs: Sequence[GraderConfig],
        rule: GraderRule,
        answers: Sequence[GraderInput],
        *,
        line_id: str | None = None,
    ) -> list[CombinedGrade]:
        """An own grader needs the line, because it belongs to one project."""
        if line_id is not None:
            configs = self.usable_graders(line_id, configs)
        else:
            self.check_graders(self.packages.named(configs, ""))
        graders = [(config, make_grader(config, self._tools)) for config in configs]
        return [grade_all(graders, answer, rule) for answer in answers]


def create() -> EvaluationService:
    return EvaluationService(
        session=db.session,
        read=db.read_session,
        sealer=workspace_sealer(db.session),
        projects=registry.get(Projects),
        curation=registry.get(Curation),
        datasets=registry.get(Datasets),
        audit=registry.get(Audit),
        retention=registry.get(Security).retention,
        llm=registry.get(Llm),
        catalogue=registry.get(Catalogue),
        serving=registry.get(Serving),
        registry=registry.get(Registry),
        traces=lambda: registry.get(Traces),
        sandbox=Sandbox(),
        publish=events.publish,
        listen=events.subscribe,
        with_jobs=True,
    )


def _service() -> EvaluationService:
    return cast(EvaluationService, registry.get(Evaluation))


def start() -> None:
    """The engine calls this when the workspace is open."""
    _service().start()


def stop() -> None:
    _service().stop()
