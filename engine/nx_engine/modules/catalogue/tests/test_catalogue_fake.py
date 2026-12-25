"""The fake follows the same rules as the real gate."""

from __future__ import annotations

from pathlib import Path

import pytest

from nx_engine.contracts.catalogue import (
    CatalogueError,
    DecisionCode,
    ModelGap,
    ModelIncompleteError,
    ModelNotOnThisComputerError,
    Purpose,
)
from nx_engine.fakes.catalogue import (
    CONDITIONAL_ID,
    LOCKED_TEACHER_ID,
    OPEN_STUDENT_ID,
    OPEN_TEACHER_ID,
    UNKNOWN_TERMS_ID,
    FakeCatalogue,
    make_model,
    sample_models,
)

from .contract_suite import CatalogueContractSuite


class TestFakeCatalogue(CatalogueContractSuite):
    @pytest.fixture
    def catalogue(self) -> FakeCatalogue:
        return FakeCatalogue()

    @pytest.fixture
    def open_id(self) -> str:
        return OPEN_TEACHER_ID

    @pytest.fixture
    def locked_id(self) -> str:
        return LOCKED_TEACHER_ID


def test_sample_models_are_labelled_as_made_up() -> None:
    assert FakeCatalogue.is_fake
    assert all(model.sample_data and model.name.startswith("Sample") for model in sample_models())


@pytest.mark.parametrize("purpose", Purpose)
def test_unknown_terms_mean_no(purpose: Purpose) -> None:
    decision = FakeCatalogue().licence_check(UNKNOWN_TERMS_ID, purpose)
    assert decision.code is DecisionCode.UNKNOWN_TERMS


def test_approval_for_one_line_leaves_the_others_locked() -> None:
    catalogue = FakeCatalogue()
    catalogue.approve(LOCKED_TEACHER_ID, line_id="line-1")
    allowed = catalogue.licence_check(LOCKED_TEACHER_ID, Purpose.TEACHER, line_id="line-1")
    assert allowed.allowed
    assert allowed.approval_id
    assert not catalogue.licence_check(LOCKED_TEACHER_ID, Purpose.TEACHER, line_id="2").allowed
    assert not catalogue.licence_check(LOCKED_TEACHER_ID, Purpose.TEACHER).allowed


def test_condition_has_to_be_confirmed() -> None:
    catalogue = FakeCatalogue()
    decision = catalogue.licence_check(CONDITIONAL_ID, Purpose.BASE)
    assert decision.code is DecisionCode.CONDITION_NOT_CONFIRMED
    assert decision.unconfirmed_conditions
    catalogue.confirm_conditions(CONDITIONAL_ID)
    assert catalogue.licence_check(CONDITIONAL_ID, Purpose.BASE).allowed


def test_blocked_model_is_refused_and_not_offered() -> None:
    catalogue = FakeCatalogue()
    catalogue.block(OPEN_STUDENT_ID, "Our sample rule.")
    decision = catalogue.licence_check(OPEN_STUDENT_ID, Purpose.BASE)
    assert decision.code is DecisionCode.BLOCKED_BY_RULE
    assert decision.reason == "Our sample rule."
    assert OPEN_STUDENT_ID not in {model.id for model in catalogue.list_models()}


def test_chain_shows_each_step() -> None:
    tuned = make_model("tuned", base_model_id="tuned-once")
    once = make_model("tuned-once", base_model_id="base")
    catalogue = FakeCatalogue([make_model("base"), once, tuned])
    chain = catalogue.licence_chain("tuned")
    assert [step.model_id for step in chain] == ["tuned", "tuned-once", "base"]


def test_fetch_brings_a_sample_model(tmp_path: Path) -> None:
    (tmp_path / "model.safetensors").write_bytes(b"sample")
    catalogue = FakeCatalogue()
    with pytest.raises(ModelNotOnThisComputerError):
        catalogue.fetch(OPEN_STUDENT_ID)
    catalogue.downloads[OPEN_STUDENT_ID] = tmp_path
    with pytest.raises(CatalogueError, match="stopped"):
        catalogue.fetch(OPEN_STUDENT_ID, is_cancelled=lambda: True)
    told: list[tuple[int, int]] = []
    local = catalogue.fetch(OPEN_STUDENT_ID, on_progress=lambda *step: told.append(step))
    assert told[0][0] == 0
    assert told[-1][0] == told[-1][1]
    assert local == catalogue.check_files(OPEN_STUDENT_ID, to_train=True)
    assert catalogue.fetch_estimate(OPEN_STUDENT_ID).missing_bytes == 0
    catalogue.block(OPEN_STUDENT_ID)
    with pytest.raises(CatalogueError, match="blocks"):
        catalogue.fetch(OPEN_STUDENT_ID)


def test_a_model_with_a_gap_cannot_be_trained(tmp_path: Path) -> None:
    (tmp_path / "model.safetensors").write_bytes(b"sample")
    catalogue = FakeCatalogue()
    catalogue.put_local_files(OPEN_STUDENT_ID, tmp_path, gaps=[ModelGap.CHAT_TEMPLATE])
    assert catalogue.local_files(OPEN_STUDENT_ID).gaps == (ModelGap.CHAT_TEMPLATE,)
    with pytest.raises(ModelIncompleteError):
        catalogue.fetch(OPEN_STUDENT_ID, to_train=True)
