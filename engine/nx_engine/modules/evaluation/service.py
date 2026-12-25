"""What `evaluation` does, put together."""

from __future__ import annotations

from collections.abc import Iterator, Sequence

from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.evaluation import TestSet
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.security import Audit
from nx_engine.core import db, registry
from nx_engine.modules.evaluation import importing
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
from nx_engine.modules.evaluation.testsets import (
    DEFAULT_GRADERS,
    CaseFilter,
    CasePage,
    TestSets,
    workspace_sealer,
)


class EvaluationService:
    """The parts of this module, for its own routes and for the contract."""

    def __init__(
        self,
        *,
        test_sets: TestSets,
        tools: Tools,
        projects: Projects,
        datasets: Datasets,
        audit: Audit,
    ) -> None:
        self.test_sets = test_sets
        self._tools = tools
        self._projects = projects
        self._datasets = datasets
        self._audit = audit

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
    datasets, audit = registry.get(Datasets), registry.get(Audit)
    projects = registry.get(Projects)
    return EvaluationService(
        test_sets=TestSets(
            db.session,
            workspace_sealer(db.session),
            audit,
            read=db.read_session,
            projects=projects,
            datasets=datasets,
        ),
        tools=Tools(sandbox=Sandbox(), llm=registry.get(Llm)),
        projects=projects,
        datasets=datasets,
        audit=audit,
    )
