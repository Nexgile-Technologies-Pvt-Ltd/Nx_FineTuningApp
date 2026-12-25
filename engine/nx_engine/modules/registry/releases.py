"""The release of a version: the one decision that lets it answer real users (EVL-8, REG-4)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import Datasets, DatasetsError
from nx_engine.contracts.evaluation import Evaluation, EvaluationError, GateResult, GateStatus
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import (
    Gate,
    GateChange,
    GateDecision,
    GateEvidence,
    GateKind,
    GateMaker,
    GateProblem,
    GateRefusedError,
    GateRequest,
    GateSubject,
    Health,
    VersionNotFoundError,
    VersionOrigin,
    VersionStatus,
)
from nx_engine.contracts.security import Actor
from nx_engine.core.errors import NotAvailableError
from nx_engine.modules.registry.audience import Audience
from nx_engine.modules.registry.gates import (
    GateService,
    decision_of,
    decisions_about,
    newest_row,
    subject_key,
)
from nx_engine.modules.registry.makers import Look, Makers, brought_in, built, tests, trained
from nx_engine.modules.registry.models import VersionRow
from nx_engine.modules.registry.ports import Clock, OpenSession, line_names

#: These versions were released and have served. A test that fails later gives an alert
#: (#165), and a person or the automatic step back (#168) decides what happens then.
_HAS_SERVED = frozenset({VersionStatus.LIVE, VersionStatus.ROLLBACK_TARGET})


class Releases:
    """Owns the promotion gate."""

    def __init__(
        self,
        *,
        read_session: OpenSession,
        gates: GateService,
        evaluation: Evaluation,
        projects: Projects,
        datasets: Datasets,
        audience: Audience,
        makers: Makers,
        clock: Clock,
    ) -> None:
        self._read = read_session
        self._gates = gates
        self._evaluation = evaluation
        self._projects = projects
        self._datasets = datasets
        self._audience = audience
        self._makers = makers
        self._clock = clock

    # May this version serve?

    def problems(self, version_id: str) -> tuple[GateProblem, ...]:
        """Why the tests do not allow a release. It asks another module, so do not call it
        inside a session that writes."""
        return _problems(self._tested(version_id))

    def reasons(
        self, session: Session, row: VersionRow, problems: Sequence[GateProblem]
    ) -> tuple[str, ...]:
        """Why the version may not answer real users now. Empty when it may."""
        if VersionStatus(row.status) in _HAS_SERVED:
            problems = ()
        asked = _question(row, f"v{row.number}", problems=tuple(problems))
        check = self._gates.check_in(session, asked)
        if check.is_allowed:
            return ()
        reasons = [f"v{row.number} is not released. {check.reason}"]
        # What stands in the way of a new decision, unless the reason says it already.
        reasons += [one.reason for one in problems if one.reason not in check.reason]
        return tuple(reasons)

    def note_when_off(self, version_id: str) -> None:
        """When the promotion gate is off, a version that passed its tests goes into service
        without a question. That is written down before it happens."""
        request = self._request(version_id)
        if request is None:
            return
        check = self._gates.check_gate(request)
        if check.is_allowed and check.decision is None:
            self._gates.require(request)

    def end(self, session: Session, row: VersionRow, reason: str, actor: Actor) -> None:
        """A version that leaves service needs a new decision before it can come back."""
        decision = newest_row(session, subject_key(_question(row, "")))
        if decision is not None and decision_of(decision).is_valid(self._clock()):
            self._gates.end_in(session, decision, reason, actor)

    # Ask for the decision

    def ask(self, version_id: str) -> Gate:
        request = self._request(version_id)
        if request is None:
            raise GateRefusedError(
                "A retired version cannot be released.",
                next_step="Make it a candidate again, and test it.",
            )
        check = self._gates.check_gate(request)
        if not check.is_allowed:
            return self._gates.open_gate(request)
        if check.decision is None:
            return self._gates.get_gate(self._gates.require(request).gate_id)
        raise GateRefusedError(
            f"{request.subjects[0].name} is released already.",
            next_step="Put it into service, or end its release first.",
        )

    def by_rule(self, version_id: str, allowed_by: Actor, reason: str) -> GateDecision:
        """Somebody has allowed this before the version was there."""
        request = self._request(version_id)
        if request is None or request.problems:
            why = [it.reason for it in request.problems] if request else ["It is retired."]
            raise GateRefusedError(
                f"No rule can release this version. {' '.join(why)}",
                next_step="Open the version, look at its tests, and ask for its release there.",
            )
        check = self._gates.check_gate(request)
        if check.is_allowed and check.decision is not None:
            return check.decision
        return self._gates.decide_by_rule(request, allowed_by=allowed_by, reason=reason)

    def refresh(self, request: GateRequest) -> GateRequest | None:
        try:
            return self._request(request.subjects[0].id)
        except VersionNotFoundError:
            return None

    def made_by(self, request: GateRequest) -> tuple[GateMaker, ...]:
        return self.who_made(request.subjects[0].id)

    def who_made(self, version_id: str) -> tuple[GateMaker, ...]:
        """Who trained the version, and who changed its datasets or the tests that it passed."""
        with self._read() as session:
            row = session.get(VersionRow, version_id)
            if row is None:
                raise VersionNotFoundError(f"There is no version with the ID {version_id}.")
            looks: list[Look] = []
            made = row
            while made.origin == VersionOrigin.BUILD and made.parent_version_id is not None:
                looks.append(built(made.id))
                made = session.get_one(VersionRow, made.parent_version_id)
            looks.append(trained(made.run_id))
            if made.origin == VersionOrigin.IMPORT:
                looks.append(brought_in(made.id))
            data = [link.dataset_version_id for link in row.datasets]
        for id in data:
            looks += self._makers.dataset(id, "changed its dataset")
        result = self._tested(version_id)
        if isinstance(result, GateResult) and result.test_set_id is not None:
            looks.append(tests(result.test_set_id))
        return self._makers.find(looks)

    def decided(self, decision: GateDecision) -> None:
        """Nothing starts by itself. Serving and the router move the traffic."""

    def _request(self, version_id: str) -> GateRequest | None:
        result = self._tested(version_id)
        with self._read() as session:
            row = session.get(VersionRow, version_id)
            if row is None:
                raise VersionNotFoundError(f"There is no version with the ID {version_id}.")
            if row.status == VersionStatus.RETIRED:
                return None
            live = session.scalar(
                select(VersionRow.number).where(
                    VersionRow.line_id == row.line_id, VersionRow.status == VersionStatus.LIVE
                )
            )
            data = [(link.dataset_version_id, link.digest) for link in row.datasets]
            teachers = [(str(one["model_id"]), str(one["name"])) for one in row.teachers]
            decided = {
                id: _decided(session, id, kind)
                for kind, ids in (
                    (GateKind.DATASET, [id for id, _ in data]),
                    (GateKind.TEACHER, [id for id, _ in teachers]),
                )
                for id in ids
            }
            name = f"{line_names(self._projects)(row.line_id)}, v{row.number}"
            made_from = [
                GateEvidence(label="Made by", value=row.owner_name),
                GateEvidence(
                    label="Base model",
                    value=f"{row.base_name}, licence {row.base_licence}",
                    ref=row.base_digest,
                ),
            ]
            earlier = _earlier(session, row.id)
            damage = row.health_reason if row.health != Health.OK else None
        for id, digest in data:
            value = f"{self._dataset_name(id)}. {decided[id]}"
            path = f"/datasets/versions/{id}"
            made_from.append(
                GateEvidence(label="Trained on", value=value, ref=digest, screen_path=path)
            )
        made_from += self._audience.evidence(version_id)
        for id, teacher in teachers:
            value = f"{teacher}. {decided[id]}"
            made_from.append(GateEvidence(label="Teacher", value=value, ref=id))
        if not data:
            made_from.append(
                GateEvidence(
                    label="Trained on", value="Nobody said what it was trained on.", is_ok=False
                )
            )
        problems = _problems(result)
        if damage is not None:
            made_from.append(GateEvidence(label="Files", value=damage, is_ok=False))
            problems = (*problems, GateProblem(id="registry.damaged", reason=damage))
        return _question(
            row,
            name,
            title=f"Release {name}",
            changes=(
                GateChange(what="May answer real users", before="No", after="Yes"),
                GateChange(
                    what="Live version now",
                    before="None" if live is None else f"v{live}",
                    after="Stays the same until you move the traffic",
                ),
            ),
            evidence=(*_evidence(result), *made_from, *earlier),
            problems=problems,
        )

    def _tested(self, version_id: str) -> GateResult | str:
        """The result of the tests, or why there is none."""
        try:
            return self._evaluation.gate(version_id)
        except (EvaluationError, NotAvailableError) as error:
            return str(error)

    def _dataset_name(self, id: str) -> str:
        try:
            found = self._datasets.get_version(id)
        except (DatasetsError, NotAvailableError):
            return f"{id} (not found any more)"
        return f"{found.dataset_name}, version {found.number}"


def _question(
    row: VersionRow,
    name: str,
    *,
    title: str = "Release",
    changes: tuple[GateChange, ...] = (),
    evidence: tuple[GateEvidence, ...] = (),
    problems: tuple[GateProblem, ...] = (),
) -> GateRequest:
    return GateRequest(
        kind=GateKind.PROMOTION,
        project_id=row.project_id,
        line_id=row.line_id,
        title=title,
        subjects=(GateSubject(type="version", id=row.id, name=name, version=row.content_digest),),
        changes=changes,
        evidence=evidence,
        problems=problems,
        screen_path=f"/registry/versions/{row.id}",
    )


def _problems(result: GateResult | str) -> tuple[GateProblem, ...]:
    if isinstance(result, str):
        return (GateProblem(id="evaluation.not_available", reason=result),)
    if result.passed:
        return ()
    failed = tuple(
        GateProblem(
            id=f"evaluation.{rule.rule.value}" + (f":{rule.slice}" if rule.slice else ""),
            reason=f"{rule.title}: {rule.detail}",
        )
        for rule in result.rules
        if not rule.is_ok
    )
    if result.status is GateStatus.NOT_PASSED and failed:
        return failed
    # Never tested, or tested with a test set or rules that are not the ones in use.
    return (GateProblem(id=f"evaluation.{result.status.value}", reason=result.summary), *failed)


def _evidence(result: GateResult | str) -> list[GateEvidence]:
    if isinstance(result, str):
        return [GateEvidence(label="Tests", value=result, is_ok=False)]
    lines = [
        GateEvidence(
            label="Tests",
            value=result.summary,
            is_ok=result.passed,
            ref=result.run_id,
            screen_path=f"/evaluation/versions/{result.version_id}",
        )
    ]
    lines += [
        GateEvidence(label=rule.title, value=rule.detail, is_ok=rule.is_ok) for rule in result.rules
    ]
    if result.test_set_version is not None:
        lines.append(
            GateEvidence(
                label="Test set",
                value=f"Version {result.test_set_version}, with version "
                f"{result.policy_version} of the rules",
                ref=result.test_set_id,
            )
        )
    return lines


def _decided(session: Session, subject_id: str, kind: GateKind) -> str:
    """Whether a person decided about something that went into the version."""
    newest = next((d for d in decisions_about(session, subject_id) if d.request.kind is kind), None)
    if newest is None:
        return "No decision about it is stored."
    if newest.is_automatic:
        why = (
            f"{newest.decided_by.name} had allowed it by a rule"
            if newest.by_rule
            else ("The gate was off")
        )
        return f"{why}, so nobody decided about it."
    done = "Approved" if newest.is_approved else "Refused"
    return f"{done} by {newest.decided_by.name} on {newest.decided_at:%Y-%m-%d}."


def _earlier(session: Session, version_id: str) -> list[GateEvidence]:
    return [
        GateEvidence(
            label="Earlier decision",
            value=("Approved" if one.is_approved else "Refused")
            + f" by {one.decided_by.name} on {one.decided_at:%Y-%m-%d}: {one.reason}",
            ref=one.id,
            screen_path=f"/registry/gates/{one.gate_id}",
        )
        for one in decisions_about(session, version_id)
        if one.request.kind is GateKind.PROMOTION
    ]
