"""Legal approvals that unlock a restricted teacher (CAT-4)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from nx_engine.contracts.catalogue import DecisionCode, Purpose
from nx_engine.contracts.projects import LineNotFoundError
from nx_engine.contracts.security import AuditCategory
from nx_engine.modules.catalogue.approvals import (
    ApprovalError,
    ApprovalNotFoundError,
    ConfirmationNeededError,
)
from nx_engine.modules.catalogue.records import Scope

from .support import CLAUDE, OPEN, SAMPLE_PROJECT_ID, World


def test_an_ended_approval_locks_the_model_again(world: World) -> None:
    world.approve(days=30)
    check = world.catalogue.licence_check
    world.now += timedelta(days=30)
    assert check(CLAUDE, Purpose.TEACHER, job_id="job-1").allowed, "the last day still counts"
    world.now += timedelta(days=1)
    decision = check(CLAUDE, Purpose.TEACHER)
    assert decision.code is DecisionCode.APPROVAL_ENDED
    assert "Sample Counsel" in decision.reason
    assert "ended on 2027-01-24" in decision.reason
    # It also stops a job that started in time.
    assert not check(CLAUDE, Purpose.TEACHER, job_id="job-1").allowed


def test_an_approval_that_has_not_started_does_not_count(world: World) -> None:
    world.approve(starts_on=world.now.date() + timedelta(days=5))
    decision = world.catalogue.licence_check(CLAUDE, Purpose.TEACHER)
    assert decision.code is DecisionCode.APPROVAL_NEEDED


def test_an_approval_for_one_line_leaves_the_others_locked(world: World) -> None:
    first, second = world.line_ids[:2]
    world.approve(scope=Scope.line(first))
    check = world.catalogue.licence_check
    assert check(CLAUDE, Purpose.TEACHER, line_id=first).allowed
    other = check(CLAUDE, Purpose.TEACHER, line_id=second)
    assert other.code is DecisionCode.APPROVAL_NEEDED
    assert "not for this model line" in other.reason
    assert not check(CLAUDE, Purpose.TEACHER).allowed
    assert not check(CLAUDE, Purpose.TEACHER, project_id=SAMPLE_PROJECT_ID).allowed


def test_an_approval_is_for_one_model(world: World) -> None:
    world.approve(CLAUDE)
    assert not world.catalogue.licence_check("claude-sonnet-5-6", Purpose.TEACHER).allowed


def test_a_revoked_approval_locks_at_once(world: World) -> None:
    approval = world.approve()
    world.catalogue.approvals.revoke(approval.id, "A sample reason.")
    decision = world.catalogue.licence_check(CLAUDE, Purpose.TEACHER)
    assert decision.code is DecisionCode.APPROVAL_ENDED
    assert "was taken back on 2026-12-25" in decision.reason
    assert world.security.audit.entries[-1].details["reason"] == "A sample reason."
    with pytest.raises(ApprovalNotFoundError):
        world.catalogue.approvals.revoke("no-such-approval", "A sample reason.")


def test_the_app_says_that_it_cannot_judge_the_document(world: World) -> None:
    with pytest.raises(ConfirmationNeededError) as error:
        world.catalogue.approvals.attach(world.new_approval())
    assert "cannot judge the document" in error.value.detail
    assert "sample-approval.pdf" in error.value.statement
    assert not world.catalogue.licence_check(CLAUDE, Purpose.TEACHER).allowed


def test_an_empty_file_is_named_and_the_log_says_who_confirmed_it(world: World) -> None:
    with pytest.raises(ConfirmationNeededError) as error:
        world.catalogue.approvals.attach(world.new_approval(document=b""))
    assert "is empty" in error.value.statement
    new = replace(world.new_approval(document=b""), confirmed_statement=error.value.statement)
    approval = world.catalogue.approvals.attach(new)
    entry = world.security.audit.entries[-1]
    assert entry.action == "catalogue.approval_attached"
    assert entry.category is AuditCategory.APPROVAL
    assert entry.object_id == approval.id
    assert entry.details["document_bytes"] == 0
    assert entry.details["confirmed_by"] == "Sample Admin"
    assert entry.details["content_judged_by_app"] is False


def test_the_document_and_its_digest_are_kept(world: World) -> None:
    approval = world.approve()
    assert world.documents.content[approval.document_digest].startswith(b"Sample approval")
    assert world.open().approvals.list(CLAUDE) == [approval]


def test_the_document_lies_with_the_project_that_it_is_for(world: World) -> None:
    """On a team server each project has a folder and a key of its own (NFR-4)."""
    line = world.projects.list_lines(SAMPLE_PROJECT_ID)[0].id
    scopes = (Scope.workspace(), Scope.project(SAMPLE_PROJECT_ID), Scope.line(line))
    places = [world.documents.places[world.approve(scope=scope).id] for scope in scopes]
    assert places == [None, SAMPLE_PROJECT_ID, SAMPLE_PROJECT_ID]


def test_changed_terms_show_the_date_of_the_approval(world: World) -> None:
    world.approve()
    catalogue = world.catalogue
    entry = catalogue.get_model(CLAUDE)
    assert entry.weights_licence
    catalogue.installed.entries[CLAUDE] = replace(  # type: ignore[index]
        entry, weights_licence=replace(entry.weights_licence, version="effective 2027-02-01")
    )
    decision = catalogue.licence_check(CLAUDE, Purpose.TEACHER)
    assert decision.allowed
    assert "given on 2026-12-25" in decision.warnings[0]
    assert "effective 2027-02-01" in decision.warnings[0]


def test_an_approval_has_to_make_sense(world: World) -> None:
    attach = world.catalogue.approvals.attach
    new = world.new_approval()
    for wrong in (
        replace(new, approved_by=" "),
        replace(new, confirmed_by=""),
        replace(new, ends_on=new.starts_on - timedelta(days=1)),
        replace(
            new,
            starts_on=new.starts_on - timedelta(days=9),
            ends_on=new.starts_on - timedelta(days=1),
        ),
        replace(new, model_id=OPEN),
    ):
        with pytest.raises(ApprovalError) as error:
            attach(wrong)
        assert not isinstance(error.value, ConfirmationNeededError)
    with pytest.raises(LineNotFoundError):
        attach(replace(new, scope=Scope.line("no-such-line")))
