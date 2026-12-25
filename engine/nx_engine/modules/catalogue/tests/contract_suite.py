"""One set of checks that the fake and the real catalogue both have to pass.

Subclass `CatalogueContractSuite` and provide the fixtures `catalogue`, `open_id` (allowed for
every purpose) and `locked_id` (a hosted model that needs an approval as teacher).
"""

from __future__ import annotations

import pytest

from nx_engine.contracts.catalogue import (
    NOT_LEGAL_ADVICE,
    Catalogue,
    CatalogueError,
    DecisionCode,
    ModelNotOnThisComputerError,
    Purpose,
    RunsHere,
    UnknownModelError,
)

SHAPING = (Purpose.TEACHER, Purpose.JUDGE_SHAPING)


class CatalogueContractSuite:
    def test_offers_every_call(self, catalogue: Catalogue) -> None:
        assert isinstance(catalogue, Catalogue)

    def test_get_returns_what_list_returned(self, catalogue: Catalogue) -> None:
        models = catalogue.list_models()
        assert [model.id for model in models] == sorted(model.id for model in models)
        for model in models:
            assert catalogue.get_model(model.id) == model

    def test_unknown_model_is_an_error_that_says_what_to_do(self, catalogue: Catalogue) -> None:
        with pytest.raises(UnknownModelError) as error:
            catalogue.get_model("no-such-model")
        assert error.value.code == "catalogue.unknown_model"
        assert "no-such-model" in error.value.detail
        assert error.value.next_step

    def test_says_whether_a_model_runs_here(
        self, catalogue: Catalogue, open_id: str, locked_id: str
    ) -> None:
        assert catalogue.runs_here(open_id).reason
        hosted = catalogue.runs_here(locked_id)
        assert hosted.result is RunsHere.NO
        assert hosted.reason

    @pytest.mark.parametrize("purpose", Purpose)
    def test_unknown_model_means_no(self, catalogue: Catalogue, purpose: Purpose) -> None:
        decision = catalogue.licence_check("no-such-model", purpose)
        assert not decision.allowed
        assert decision.code is DecisionCode.UNKNOWN_MODEL
        assert decision.reason
        assert decision.next_step

    @pytest.mark.parametrize("purpose", Purpose)
    def test_open_model_is_allowed(
        self, catalogue: Catalogue, open_id: str, purpose: Purpose
    ) -> None:
        decision = catalogue.licence_check(open_id, purpose)
        assert decision.allowed, decision.reason
        assert decision.purpose is purpose
        assert decision.terms_name
        assert decision.terms_version
        assert decision.terms_url
        assert decision.terms_read_on
        assert decision.note == NOT_LEGAL_ADVICE

    @pytest.mark.parametrize("purpose", SHAPING)
    def test_locked_model_needs_an_approval_to_shape_data(
        self, catalogue: Catalogue, locked_id: str, purpose: Purpose
    ) -> None:
        decision = catalogue.licence_check(locked_id, purpose)
        assert not decision.allowed
        assert decision.code is DecisionCode.APPROVAL_NEEDED
        assert decision.terms_url
        assert "approval" in decision.next_step

    def test_locked_model_may_report_scores(self, catalogue: Catalogue, locked_id: str) -> None:
        assert catalogue.licence_check(locked_id, Purpose.JUDGE_REPORTING).allowed

    def test_hosted_model_is_no_base(self, catalogue: Catalogue, locked_id: str) -> None:
        decision = catalogue.licence_check(locked_id, Purpose.BASE)
        assert decision.code is DecisionCode.NO_WEIGHTS

    def test_chain_starts_with_the_model_itself(self, catalogue: Catalogue, open_id: str) -> None:
        chain = catalogue.licence_chain(open_id)
        assert chain[0].model_id == open_id
        assert chain[0].weights_licence == catalogue.get_model(open_id).weights_licence

    def test_a_model_that_was_not_loaded_is_not_here(
        self, catalogue: Catalogue, open_id: str
    ) -> None:
        for ask in (catalogue.local_files, catalogue.check_files):
            with pytest.raises(ModelNotOnThisComputerError) as error:
                ask(open_id)
            assert error.value.next_step
        missing = catalogue.fetch_estimate(open_id).missing_bytes
        assert missing is None or missing > 0

    def test_a_hosted_model_cannot_be_fetched(self, catalogue: Catalogue, locked_id: str) -> None:
        with pytest.raises(CatalogueError) as error:
            catalogue.fetch(locked_id)
        assert error.value.next_step
