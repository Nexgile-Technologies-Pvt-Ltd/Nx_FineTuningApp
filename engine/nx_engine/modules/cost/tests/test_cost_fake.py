from __future__ import annotations

import pytest

from nx_engine.contracts.cost import Cost, GroupBy
from nx_engine.fakes.cost import FakeCost
from nx_engine.modules.cost.tests.contract_suite import SERVING, CostContractSuite, usd


class TestFakeCost(CostContractSuite):
    @pytest.fixture
    def ledger(self) -> Cost:
        return FakeCost()


def test_the_samples_show_every_kind_of_entry() -> None:
    cost = FakeCost(with_samples=True)
    total = cost.totals(GroupBy.NOTHING).total
    assert cost.is_sample_data
    assert total.entries == 6
    assert total.open_entries == 1
    assert all("Made-up" in entry.entry.note for entry in cost.entries().items)


def test_paid_work_is_refused_when_the_ledger_cannot_be_read() -> None:
    cost = FakeCost()
    cost.readable = False
    assert cost.check_budget(SERVING, usd("1")).code == "ledger_unreadable"
    assert not cost.reserve(SERVING, usd("1"), key="r1").decision.allowed
    assert cost.check_budget(SERVING, usd("0")).allowed
