"""Scores answers that real users already got (MON-3, asked for by `monitoring`).

The reference of the model line answers the same question. Then a judge says whether the live
answer is as good. Only a judge that passed its check against people may do that (EVL-5).

Nothing of this is stored here, and nothing is written to a log: the texts belong to `traces`,
with its consent and its time limit.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from nx_engine.contracts.catalogue import Catalogue, CatalogueError, Purpose
from nx_engine.contracts.evaluation import EvaluationError, LiveScore, LiveScorer
from nx_engine.contracts.llm import (
    CallContext,
    CancelToken,
    GenerateRequest,
    GenerateResult,
    Llm,
    LocalOnlyError,
    Message,
    Place,
    ResultStatus,
    TextTooLongError,
)
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.serving import EndpointState, ModelRef, Serving
from nx_engine.modules.evaluation.cases import GraderConfig, Turn
from nx_engine.modules.evaluation.graders import GraderInput, GradeStatus
from nx_engine.modules.evaluation.graders.judge import JudgeGrader
from nx_engine.modules.evaluation.judges import JudgeReport, Judges, JudgeStatus
from nx_engine.modules.evaluation.plan import LineSettings
from nx_engine.modules.evaluation.policy import Policies
from nx_engine.modules.evaluation.testsets import TestSets, VersionInfo

LONGEST_REFERENCE = 4096
"""Tokens of the reference's answer (proposed). A cut one cannot be compared with."""


class LiveNotScoredError(EvaluationError):
    """No live answer of this line can be scored now. Another answer would not help."""

    code = "evaluation.live_answer_not_scored"
    status = 409


@dataclass(frozen=True, slots=True, kw_only=True)
class _Seat:
    """A model that is ready to be asked."""

    model_id: str
    name: str
    endpoint_id: str | None
    stays_here: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class _Scorers:
    reference: _Seat
    prompt: str | None
    """Takes the place of the system message of the request."""
    prompt_if_none: str | None
    """For a request without a system message."""
    judge: _Seat
    grader: GraderConfig
    test_set_id: str
    judge_version: str | None


class LiveAnswers:
    def __init__(
        self,
        *,
        test_sets: TestSets,
        policies: Policies,
        judges: Judges,
        line_settings: Callable[[str], LineSettings],
        projects: Projects,
        catalogue: Catalogue,
        serving: Serving,
        llm: Llm,
    ) -> None:
        self._test_sets = test_sets
        self._policies = policies
        self._judges = judges
        self._line_settings = line_settings
        self._projects = projects
        self._catalogue = catalogue
        self._serving = serving
        self._llm = llm
        self._judge_seen: dict[str, str] = {}
        """By judge: the version that answered here last. No table has it, because nothing of a
        live answer is stored."""

    def scorer(self, line_id: str) -> LiveScorer:
        try:
            self._choose(line_id)
        except LiveNotScoredError as problem:
            return LiveScorer(problem=problem.detail, next_step=problem.next_step)
        return LiveScorer()

    def score(
        self,
        line_id: str,
        messages: Sequence[Message],
        answers: Sequence[str],
        *,
        job_id: str,
        local_only: bool,
        cancel: CancelToken | None,
    ) -> tuple[LiveScore, ...]:
        """One score for each answer to the same question. The reference is asked once."""
        chosen = self._choose(line_id)
        if not answers:
            return ()
        reference = chosen.reference

        def none_of_them(reason: str) -> tuple[LiveScore, ...]:
            return (LiveScore(is_good=None, reason=reason),) * len(answers)

        if local_only and not (reference.stays_here and chosen.judge.stays_here):
            return none_of_them(
                "These texts have to stay on this computer, and the reference or the judge runs "
                "somewhere else."
            )
        line = self._projects.get_line(line_id)
        context = CallContext(project_id=line.project_id, line_id=line_id, job_id=job_id)
        request = GenerateRequest(
            model_id=reference.model_id,
            endpoint_id=reference.endpoint_id,
            messages=_with_prompt(messages, chosen),
            context=context,
            max_output_tokens=LONGEST_REFERENCE,
            seed=0,
            use_cache=False,
            local_only=local_only,
        )
        try:
            answered = self._ask(request, "reference", cancel)
        except (TextTooLongError, LocalOnlyError) as refused:  # Only this one text is the reason.
            return none_of_them(refused.detail)
        if answered.status is not ResultStatus.COMPLETE:
            return none_of_them(f"The reference gave no full answer ({answered.status.value}).")
        grader = JudgeGrader(
            chosen.grader.settings,
            self._llm,
            context=context,
            use_cache=False,
            local_only=local_only,
        )
        scores = {
            answer: self._judge(chosen, grader, messages, answer, answered, cancel)
            for answer in dict.fromkeys(answers)
        }
        return tuple(scores[answer] for answer in answers)

    def _judge(
        self,
        chosen: _Scorers,
        grader: JudgeGrader,
        messages: Sequence[Message],
        answer: str,
        answered: GenerateResult,
        cancel: CancelToken | None,
    ) -> LiveScore:
        *before, question = messages
        item = GraderInput(
            question=question.content,
            answer=answer,
            reference=answered.text,
            history=tuple(Turn(role=it.role, content=it.content) for it in before),
        )
        try:
            request = replace(grader.request(item), endpoint_id=chosen.judge.endpoint_id)
            judged = self._ask(request, "judge", cancel)
        except (TextTooLongError, LocalOnlyError) as refused:  # Only this one text is the reason.
            return LiveScore(is_good=None, reason=refused.detail)
        version = judged.provenance.model_version
        self._check_version(chosen, grader.identity.key, version)
        grade = grader.read(judged)
        reference, answered_by = chosen.reference, answered.provenance.model_version
        asked_as = [chosen.prompt, chosen.prompt_if_none]
        return LiveScore(
            is_good={GradeStatus.PASSED: True, GradeStatus.FAILED: False}.get(grade.status),
            reason=grade.reason,
            reference_key=_digest(reference.model_id, answered_by, *asked_as),
            reference_name=_named(reference, answered_by),
            judge_key=_digest(grader.identity.key, version),
            judge_name=_named(chosen.judge, version),
        )

    # --- Who scores ---

    def _choose(self, line_id: str) -> _Scorers:
        settings = self._line_settings(line_id)
        if settings.frontier_model_id is None:
            raise LiveNotScoredError(
                "No frontier model is chosen for this model line, so there is nothing to compare "
                "a live answer with.",
                next_step="Choose one on the page with the test runs of this line.",
            )
        info, report, grader = self._checked_judge(line_id)
        return _Scorers(
            reference=self._seat(settings.frontier_model_id, "reference"),
            prompt=settings.frontier_prompt,
            prompt_if_none=info.system_prompt,
            judge=self._seat(report.model_id, "judge"),
            grader=grader,
            test_set_id=info.test_set.id,
            judge_version=report.model_version,
        )

    def _checked_judge(self, line_id: str) -> tuple[VersionInfo, JudgeReport, GraderConfig]:
        """The first judge that passed its check. The test set that decides about releases
        comes first, because its rule says best what this line needs."""
        decides = self._policies.current(line_id).policy.test_set_id
        test_sets = sorted(self._test_sets.for_line(line_id), key=lambda it: it.id != decides)
        refused: JudgeReport | None = None
        for test_set in test_sets:
            info = self._test_sets.info(test_set.id)
            for grader in info.graders:
                if grader.kind != "judge":
                    continue
                seen = self._judge_seen.get(self._judges.key(grader))
                report = self._judges.report(test_set.id, grader, version=seen)
                if report.status is JudgeStatus.VALID:
                    return info, report, grader
                refused = refused or report
        if refused is None:
            raise LiveNotScoredError(
                "No test set of this model line has an AI judge.",
                next_step="Add the grader “AI judge” to a test set, then compare it with people.",
            )
        raise LiveNotScoredError(
            f"The judge “{refused.grader_name}” cannot score live answers. {refused.summary}",
            next_step=refused.next_step,
        )

    def _seat(self, model_id: str, what: str) -> _Seat:
        try:
            name = self._catalogue.get_model(model_id).name
        except CatalogueError as problem:
            raise LiveNotScoredError(
                f"The {what} cannot be asked. {problem.detail}", next_step=problem.next_step
            ) from None
        route = self._llm.find_route(model_id)
        if route.place is Place.NOWHERE:
            raise LiveNotScoredError(
                f"The {what} {name} cannot be asked. {route.detail}", next_step=route.next_step
            )
        endpoint_id = None
        if route.place is Place.THIS_COMPUTER:
            endpoint_id = self._running(model_id)
            if endpoint_id is None:
                raise LiveNotScoredError(
                    f"The {what} {name} does not run on this computer now. The app does not start "
                    "it for this, because the live model may need the memory.",
                    next_step="Start it, or choose a model that a connection offers.",
                )
        return _Seat(
            model_id=model_id, name=name, endpoint_id=endpoint_id, stays_here=route.stays_here
        )

    def _running(self, model_id: str) -> str | None:
        ref = ModelRef.base(model_id)
        return next(
            (
                it.id
                for it in self._serving.endpoints()
                if it.model == ref and it.state is EndpointState.READY
            ),
            None,
        )

    def _check_version(self, chosen: _Scorers, key: str, version: str) -> None:
        """A hosted judge can change from one answer to the next. Its check does not count for
        the new version."""
        self._judge_seen[key] = version
        if version == chosen.judge_version:
            return
        report = self._judges.report(chosen.test_set_id, chosen.grader, version=version)
        if report.status is not JudgeStatus.VALID:
            raise LiveNotScoredError(
                f"The judge {chosen.judge.name} has another version now ({version}), and nobody "
                "has compared that one with people.",
                next_step="Compare the judge again. The labels stay.",
            )

    # --- Asking ---

    def _ask(
        self, request: GenerateRequest, what: str, cancel: CancelToken | None
    ) -> GenerateResult:
        """A refusal of `llm` goes through as it is, with its words and its next step."""
        result = self._llm.generate(request, Purpose.JUDGE_REPORTING, cancel=cancel)
        if result.status in (ResultStatus.ERROR, ResultStatus.CANCELLED):
            why = result.error
            raise LiveNotScoredError(
                f"The {what} gave no answer. {why.detail if why else ''}".strip(),
                next_step=why.next_step if why else None,
            )
        return result


def _with_prompt(messages: Sequence[Message], chosen: _Scorers) -> tuple[Message, ...]:
    has_own = any(it.role == "system" for it in messages)
    prompt = chosen.prompt or (None if has_own else chosen.prompt_if_none)
    if prompt is None:
        return tuple(messages)
    return (
        Message(role="system", content=prompt),
        *(it for it in messages if it.role != "system"),
    )


def _named(seat: _Seat, version: str) -> str:
    """With the version, so that two starts of a comparison can be told apart."""
    return seat.name if version in ("", seat.name, seat.model_id) else f"{seat.name} ({version})"


def _digest(*parts: str | None) -> str:
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()
