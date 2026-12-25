"""The licence gate with the real catalogue (CAT-4, CAT-5, DST-3)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nx_engine.contracts.catalogue import (
    Catalogue,
    DecisionCode,
    Fact,
    Licence,
    LicenceClass,
    LicenceCondition,
    ModelEntry,
    Purpose,
)
from nx_engine.contracts.registry import TeacherRef
from nx_engine.fakes.catalogue import make_licence, make_model
from nx_engine.fakes.registry import sample_new_version
from nx_engine.modules.catalogue.gate import Situation, decide, terms_of

from .contract_suite import CatalogueContractSuite
from .support import CLAUDE, MISTRAL_MEDIUM, OPEN, SMALL, World

HOSTED = {
    "Claude": "claude-fable-5-2",
    "GPT": "gpt-6.2-sol",
    "Gemini": "gemini-4-neon",
    "Grok": "grok-4.6",
}


class TestRealCatalogue(CatalogueContractSuite):
    @pytest.fixture
    def catalogue(self, world: World) -> Catalogue:
        return world.catalogue

    @pytest.fixture
    def open_id(self) -> str:
        return OPEN

    @pytest.fixture
    def locked_id(self) -> str:
        return CLAUDE


@pytest.mark.parametrize("model_id", HOSTED.values(), ids=HOSTED)
@pytest.mark.parametrize(
    ("purpose", "code"),
    [
        (Purpose.BASE, DecisionCode.NO_WEIGHTS),
        (Purpose.TEACHER, DecisionCode.APPROVAL_NEEDED),
        (Purpose.JUDGE_SHAPING, DecisionCode.APPROVAL_NEEDED),
        (Purpose.JUDGE_REPORTING, DecisionCode.ALLOWED),
    ],
)
def test_each_provider_and_purpose(
    world: World, model_id: str, purpose: Purpose, code: DecisionCode
) -> None:
    decision = world.catalogue.licence_check(model_id, purpose)
    assert decision.code is code
    assert decision.allowed is (code is DecisionCode.ALLOWED)
    assert decision.terms_name
    assert decision.terms_version
    assert (decision.terms_url or "").startswith("https://")
    if not decision.allowed:
        assert decision.next_step


@pytest.mark.parametrize("model_id", HOSTED.values(), ids=HOSTED)
@pytest.mark.parametrize("purpose", [Purpose.TEACHER, Purpose.JUDGE_SHAPING])
def test_an_approval_unlocks_each_provider(world: World, model_id: str, purpose: Purpose) -> None:
    approval = world.approve(model_id)
    decision = world.catalogue.licence_check(model_id, purpose)
    assert decision.allowed
    assert decision.approval_id == approval.id
    assert decision.approved_by == "Sample Counsel"
    assert decision.approval_ends_on == approval.ends_on


def test_every_hosted_model_is_locked_as_teacher(world: World) -> None:
    hosted = [m for m in world.catalogue.list_models() if m.provider is not None]
    assert {m.provider for m in hosted} == {"anthropic", "openai", "google", "xai"}
    for model in hosted:
        assert not world.catalogue.licence_check(model.id, Purpose.TEACHER).allowed, model.id


@pytest.mark.parametrize(
    ("name", "family"),
    [
        ("my-proxy/claude-latest", "Claude"),
        ("bedrock:us.anthropic.claude-opus-9-v1", "Claude"),
        ("azure/our-gpt-deployment", "GPT"),
        ("publishers/google/models/gemini-9-pro", "Gemini"),
        ("xai.grok-99", "Grok"),
    ],
)
def test_a_restricted_model_under_another_name_is_refused(
    world: World, name: str, family: str
) -> None:
    for purpose in Purpose:
        decision = world.catalogue.licence_check(name, purpose)
        assert decision.code is DecisionCode.UNKNOWN_MODEL
        assert f"looks like a {family} model" in decision.reason
        assert "State the real model" in decision.next_step
        assert decision.terms_url


def test_the_marketplace_name_of_a_known_model_is_that_model(world: World) -> None:
    decision = world.catalogue.licence_check("global.anthropic.claude-opus-5-6", Purpose.TEACHER)
    assert decision.model_id == CLAUDE
    assert decision.code is DecisionCode.APPROVAL_NEEDED
    assert world.catalogue.get_model("IBM-Granite/granite-4.2-30b").id == OPEN


def test_an_unknown_name_without_a_family_is_refused_too(world: World) -> None:
    decision = world.catalogue.licence_check("team-server/model-7", Purpose.JUDGE_REPORTING)
    assert decision.code is DecisionCode.UNKNOWN_MODEL
    assert "looks like" not in decision.reason


def test_the_default_teacher_is_open(world: World) -> None:
    teacher = world.catalogue.default_teacher()
    assert teacher is not None
    assert teacher.id == OPEN
    assert world.catalogue.licence_check(teacher.id, Purpose.TEACHER).allowed


def test_a_teacher_that_learned_from_a_restricted_model_says_so(world: World) -> None:
    decision = world.catalogue.licence_check("phi-4", Purpose.TEACHER)
    assert decision.allowed
    assert any("learned from the output of a restricted model" in w for w in decision.warnings)
    assert not world.catalogue.licence_check("phi-4", Purpose.JUDGE_REPORTING).warnings


# --- terms -----------------------------------------------------------------


def _decide(world: World, entry: ModelEntry, purpose: Purpose = Purpose.BASE) -> DecisionCode:
    return decide([entry], purpose, Situation(now=world.now)).code


@pytest.mark.parametrize("purpose", Purpose)
def test_unknown_terms_mean_no(world: World, purpose: Purpose) -> None:
    assert _decide(world, make_model("m", known_terms=False), purpose) is DecisionCode.UNKNOWN_TERMS
    unknown = make_model("m", licence=make_licence("Sample?", LicenceClass.UNKNOWN))
    assert _decide(world, unknown, purpose) is DecisionCode.UNKNOWN_TERMS


def test_the_stricter_of_two_licences_counts(world: World) -> None:
    permissive = make_licence("Sample-Weights-1.0")
    strict = make_licence("Sample-Code-1.0", LicenceClass.UNKNOWN)
    for entry in (
        replace(make_model("m", licence=permissive), code_licence=strict),
        replace(make_model("m", licence=strict), code_licence=permissive),
    ):
        assert terms_of(entry)[0] == strict
        decision = decide([entry], Purpose.BASE, Situation(now=world.now))
        assert decision.code is DecisionCode.UNKNOWN_TERMS
        assert decision.terms_name == "Sample-Code-1.0"


def test_a_condition_without_words_cannot_be_confirmed(world: World) -> None:
    entry = make_model("m", licence=make_licence("Sample-Odd", LicenceClass.CONDITIONAL))
    assert _decide(world, entry) is DecisionCode.UNKNOWN_TERMS


def test_a_revenue_limit_has_to_be_confirmed(world: World) -> None:
    catalogue = world.catalogue
    catalogue.remove_rule("default-mistral-medium-3.5")
    decision = catalogue.licence_check(MISTRAL_MEDIUM, Purpose.BASE)
    assert decision.code is DecisionCode.CONDITION_NOT_CONFIRMED
    (condition,) = decision.unconfirmed_conditions
    assert "20 million" in condition.text
    catalogue.confirm_condition(MISTRAL_MEDIUM, condition.id)
    assert catalogue.licence_check(MISTRAL_MEDIUM, Purpose.BASE).allowed
    assert world.open().licence_check(MISTRAL_MEDIUM, Purpose.BASE).allowed
    assert "catalogue.condition_confirmed" in world.security.audit.actions()


def test_a_new_version_of_the_licence_asks_again(world: World) -> None:
    condition = LicenceCondition(id="limit", text="A sample limit.", source_url="https://x.test")
    first = make_licence("Sample", LicenceClass.CONDITIONAL, (condition,))
    second: Licence = replace(first, version="sample-2")
    entry = make_model(MISTRAL_MEDIUM, licence=first)
    world.catalogue.installed.entries[MISTRAL_MEDIUM] = entry  # type: ignore[index]
    confirmation = world.catalogue.confirm_condition(MISTRAL_MEDIUM, "limit")
    situation = Situation(now=world.now, confirmations=[confirmation])
    assert decide([entry], Purpose.BASE, situation).allowed
    changed = replace(entry, weights_licence=second)
    assert not decide([changed], Purpose.BASE, situation).allowed


# --- tuned models ----------------------------------------------------------


def _tune(
    world: World, run: str, base: str, *, parent: str | None = None, **changes: object
) -> str:
    new = sample_new_version(run, world.line_ids[0])
    new = replace(new, base=replace(new.base, model_id=base), parent_version_id=parent, **changes)  # type: ignore[arg-type]
    return world.registry.register(new).id


def test_a_condition_is_confirmed_once_for_all_versions_of_a_model(world: World) -> None:
    catalogue = world.catalogue
    catalogue.remove_rule("default-mistral-medium-3.5")
    first = _tune(world, "run-1", MISTRAL_MEDIUM)
    second = _tune(world, "run-2", MISTRAL_MEDIUM, parent=first)
    decision = catalogue.licence_check(second, Purpose.BASE)
    assert decision.code is DecisionCode.CONDITION_NOT_CONFIRMED
    (condition,) = decision.unconfirmed_conditions
    catalogue.confirm_condition(MISTRAL_MEDIUM, condition.id)
    assert catalogue.licence_check(first, Purpose.BASE).allowed
    assert catalogue.licence_check(second, Purpose.BASE).allowed


def test_a_confirmed_base_does_not_answer_for_another_model_in_the_chain(world: World) -> None:
    """A student of our own teacher version has another base, and each has its own terms."""
    catalogue = world.catalogue
    catalogue.remove_rule("default-mistral-medium-3.5")
    teacher = _tune(world, "run-1", MISTRAL_MEDIUM)
    student = _tune(world, "run-2", SMALL, parent=teacher)
    decision = catalogue.licence_check(student, Purpose.BASE)
    assert decision.code is DecisionCode.CONDITION_NOT_CONFIRMED
    catalogue.confirm_condition(MISTRAL_MEDIUM, decision.unconfirmed_conditions[0].id)
    assert catalogue.licence_check(student, Purpose.BASE).allowed


def test_a_tuned_model_shows_the_licence_of_each_step(world: World) -> None:
    first = _tune(world, "run-1", SMALL)
    second = _tune(world, "run-2", SMALL, parent=first)
    chain = world.catalogue.licence_chain(second)
    assert [step.model_id for step in chain] == [second, first, SMALL]
    assert all(step.weights_licence and step.weights_licence.name for step in chain)
    assert world.catalogue.licence_check(second, Purpose.BASE).allowed


def test_a_tuned_model_on_an_unknown_base_is_refused(world: World) -> None:
    version = _tune(world, "run-1", "some-model-nobody-knows")
    decision = world.catalogue.licence_check(version, Purpose.BASE)
    assert decision.code is DecisionCode.UNKNOWN_MODEL


def test_a_block_on_the_base_also_blocks_what_was_built_on_it(world: World) -> None:
    from nx_engine.modules.catalogue.records import RuleEffect, RuleField, Scope

    version = _tune(world, "run-1", SMALL)
    world.catalogue.add_rule(
        world.catalogue.draft_rule(
            RuleEffect.BLOCK, RuleField.MODEL, SMALL, "A sample reason.", Scope.workspace()
        )
    )
    decision = world.catalogue.licence_check(version, Purpose.BASE)
    assert decision.code is DecisionCode.BLOCKED_BY_RULE
    assert "is built on Granite 4.2 3B" in decision.reason


def test_a_student_of_a_restricted_teacher_says_so(world: World) -> None:
    version = _tune(
        world, "run-1", SMALL, teachers=(TeacherRef(model_id=CLAUDE, name="Claude Opus 5.6"),)
    )
    entry = world.catalogue.get_model(version)
    assert entry.trained_on_restricted_output.value is True
    decision = world.catalogue.licence_check(version, Purpose.TEACHER)
    assert decision.code is DecisionCode.APPROVAL_NEEDED
    assert "learned from Claude Opus 5.6" in decision.reason
    assert world.catalogue.licence_check(version, Purpose.BASE).allowed, (
        "it may be served and tuned"
    )

    approval = world.approve(CLAUDE)
    decision = world.catalogue.licence_check(version, Purpose.TEACHER)
    assert decision.allowed
    assert (decision.model_id, decision.approval_id) == (version, approval.id)
    assert "Claude Opus 5.6" in decision.warnings[0]


def test_what_a_teacher_learned_counts_over_several_versions(world: World) -> None:
    taught = _tune(
        world, "run-1", SMALL, teachers=(TeacherRef(model_id=CLAUDE, name="Claude Opus 5.6"),)
    )
    student = _tune(world, "run-2", SMALL, teachers=(TeacherRef(model_id=taught, name="Ours v1"),))
    for purpose in (Purpose.TEACHER, Purpose.JUDGE_SHAPING):
        decision = world.catalogue.licence_check(student, purpose)
        assert not decision.allowed
        assert "learned from Claude Opus 5.6" in decision.reason
    gone = (TeacherRef(model_id="somebody-took-it-away", name="Another"),)
    decision = world.catalogue.licence_check(
        _tune(world, "run-3", SMALL, teachers=gone), Purpose.TEACHER
    )
    assert decision.code is DecisionCode.UNKNOWN_MODEL


def test_unknown_facts_stay_unknown() -> None:
    fact: Fact[int] = Fact()
    assert str(fact) == "unknown"
