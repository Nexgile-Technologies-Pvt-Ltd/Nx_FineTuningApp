from __future__ import annotations

import pytest

from nx_engine.contracts.router import Rollout, Router, TargetInUseError
from nx_engine.fakes import projects
from nx_engine.fakes import router as sample

from .contract_suite import RouterContractSuite


class TestFakeRouter(RouterContractSuite):
    @pytest.fixture
    def router(self) -> Router:
        return sample.FakeRouter()


def test_the_sample_data_is_labelled_as_made_up() -> None:
    fake = sample.FakeRouter()
    names = [a.name for a in fake.agents.values()]
    names += [t.name for t in fake.targets.values()]
    assert sample.FakeRouter.is_fake
    assert all(name.startswith("Sample: ") for name in names)


def test_the_sample_data_is_the_same_each_time() -> None:
    assert sample.FakeRouter().entries == sample.FakeRouter().entries


def test_the_sample_ids_match_the_other_fakes() -> None:
    assert sample.CLAIMS_PROJECT_ID == projects.CLAIMS_PROJECT_ID
    assert sample.SERVICE_PROJECT_ID == projects.SERVICE_PROJECT_ID
    assert sample.CLAIMS_LINE_ID == projects.CLAIMS_LINE_ID


def test_an_open_request_keeps_a_model_from_being_removed() -> None:
    fake = sample.FakeRouter()
    fake.open_requests[sample.OPEN_TARGET_ID] = 1
    assert fake.target_use(sample.OPEN_TARGET_ID).in_flight == 1
    with pytest.raises(TargetInUseError):
        fake.remove_target(sample.OPEN_TARGET_ID)


def test_a_rollout_is_plain_data() -> None:
    assert Rollout.__dataclass_params__.frozen  # type: ignore[attr-defined]
