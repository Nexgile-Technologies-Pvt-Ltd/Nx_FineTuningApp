"""What a person sees before a model scores the answers of another one in its training (REG-4).

`distill` asks the same question before its own runs (`may_teach` in its flow): the same kind, the
same model line, and the same teachers in the same versions. So one yes counts in both places, and
nobody is asked twice.
"""

from __future__ import annotations

from nx_engine.contracts.catalogue import Catalogue, LicenceDecision, Purpose
from nx_engine.contracts.registry import (
    GateEvidence,
    GateKind,
    GateRequest,
    GateSubject,
    Registry,
)
from nx_engine.contracts.training import RunSpec, Teacher


def may_score(
    spec: RunSpec,
    *,
    project_id: str,
    line_id: str,
    catalogue: Catalogue,
    versions: Registry,
) -> GateRequest | None:
    """None for a run without a teacher."""
    subjects: dict[str, GateSubject] = {}
    evidence: dict[str, GateEvidence] = {}
    for stage in spec.stages:
        if stage.teacher is None:
            continue
        subject, terms = _about(stage.teacher, project_id, line_id, catalogue, versions)
        subjects[subject.id] = subject
        evidence[subject.id] = GateEvidence(
            label=f"Licence of {subject.name}",
            value=terms.reason,
            is_ok=terms.allowed,
            screen_path=f"/catalogue/models/{terms.model_id}",
        )
    if not subjects:
        return None
    student = catalogue.get_model(spec.base_model.id).name
    teachers = " and ".join(one.name for one in subjects.values())
    return GateRequest(
        kind=GateKind.TEACHER,
        project_id=project_id,
        line_id=line_id,
        title=f"Let {teachers} score the answers of {student} in its training",
        subjects=tuple(subjects.values()),
        evidence=(*evidence.values(), GateEvidence(label="First run", value=spec.name)),
        screen_path=f"/training?line={line_id}",
    )


def _about(
    teacher: Teacher, project_id: str, line_id: str, catalogue: Catalogue, versions: Registry
) -> tuple[GateSubject, LicenceDecision]:
    def terms_of(model_id: str) -> LicenceDecision:
        return catalogue.licence_check(
            model_id, Purpose.TEACHER, project_id=project_id, line_id=line_id, only_look=True
        )

    model, adapter = teacher.model, teacher.adapter
    if adapter is None:
        name = catalogue.get_model(model.id).name
        return GateSubject(type="model", id=model.id, name=name, version=model.commit), terms_of(
            model.id
        )
    own = versions.find_by_run(adapter.run_id)
    if own is None:
        # A run that nobody has registered yet. Its adapter is what teaches.
        name = f"the adapter of run {adapter.run_id}"
        subject = GateSubject(
            type="run", id=adapter.run_id, name=name, version=adapter.adapter_digest
        )
        return subject, terms_of(model.id)
    terms = terms_of(own.id)
    version = terms.terms_version or "unknown"
    name = catalogue.get_model(own.id).name
    return GateSubject(type="model", id=own.id, name=name, version=version), terms
