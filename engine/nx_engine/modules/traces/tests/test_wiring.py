"""Only the real clean-up of `curation` may see what people wrote to an agent (TRC-3)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from nx_engine.contracts.curation import Curation
from nx_engine.core import registry
from nx_engine.fakes.curation import FakeCuration
from nx_engine.modules.traces.wiring import NO_CLEAN_UP, CurationCleaner


@pytest.fixture(autouse=True)
def registry_of_the_test() -> Iterator[None]:
    before = registry.current()
    yield
    registry.use(before)


@pytest.mark.parametrize("allow_fakes", [True, False])
def test_without_curation_nothing_is_cleaned(allow_fakes: bool) -> None:
    """The stand-in knows e-mail addresses only."""
    registry.use(registry.Registry({"traces"}, allow_fakes=allow_fakes))
    assert CurationCleaner().problem() == NO_CLEAN_UP
    with pytest.raises(RuntimeError):
        CurationCleaner().clean("project-1", ["SAMPLE"])


def test_curation_cleans_by_its_rules() -> None:
    registry.use(registry.Registry({"traces", "curation"}, allow_fakes=False))
    registry.current().provide(Curation, FakeCuration())
    assert CurationCleaner().problem() is None
    cleaned = CurationCleaner().clean("project-1", ["Write to zebra@example.invalid.", "Hello"])
    assert cleaned.texts == ("Write to [EMAIL].", "Hello")
    assert (cleaned.redactions, cleaned.redaction_version) == ({"email": 1}, "sample-rules")
