"""The tool that opens each source link again. The last test really opens them."""

from __future__ import annotations

import os
import time
from typing import Any

import httpx
import pytest

from nx_engine.modules.catalogue import check_sources
from nx_engine.modules.catalogue.check_sources import LinkError, Outcome, check

LINK = "https://huggingface.co/sample/model/blob/0/"


def sample(**model: Any) -> dict[str, Any]:
    fact = {"value": "Sample", "source_url": "https://example.com/about"}
    return {
        "terms": {},
        "publishers": {"sample": {"name": fact, "country": fact}},
        "models": [{"id": "sample-model", **model}],
    }


def outcomes(data: dict[str, Any], pages: dict[str, str]) -> dict[str, tuple[Outcome, str]]:
    def fetch(url: str) -> str:
        if url not in pages:
            raise LinkError("HTTP 404")
        return pages[url]

    return {item.where: (item.outcome, item.detail) for item in check(data, fetch)}


def test_a_changed_licence_is_reported() -> None:
    data = sample(weights_licence={"name": "Apache-2.0", "url": f"{LINK}README.md"})
    page = "https://huggingface.co/sample/model/resolve/0/README.md"
    assert outcomes(data, {page: "license: apache-2.0"})["sample-model, licence"][0] is Outcome.SAME
    assert outcomes(data, {page: "license: other"})["sample-model, licence"][0] is Outcome.DIFFERS


def test_a_link_that_does_not_open_is_reported_on_its_own() -> None:
    found = outcomes(sample(), {})
    assert found["publisher sample, name"] == (Outcome.NOT_OPENED, "HTTP 404")


def test_sizes_are_compared() -> None:
    api = "https://huggingface.co/api/models/sample/model/revision/0?blobs=true"
    config = f"{LINK}config.json"
    data = sample(
        parameters={"value": 10, "source_url": api},
        download_bytes={"value": 30, "source_url": api},
        context_length={"value": 4096, "source_url": config},
    )
    pages = {
        api: '{"safetensors": {"total": 11}, "siblings": ['
        '{"rfilename": "model-1.safetensors", "size": 10},'
        '{"rfilename": "model-2.safetensors", "size": 20},'
        '{"rfilename": "other.safetensors", "size": 99}]}',
        config.replace("/blob/", "/resolve/"): '{"text_config": {"max_position_embeddings": 4096}}',
    }
    found = outcomes(data, pages)
    assert found["sample-model, parameters"] == (
        Outcome.DIFFERS,
        "says 11, the catalogue says 10",
    )
    assert found["sample-model, download_bytes"][0] is Outcome.SAME
    assert found["sample-model, context_length"][0] is Outcome.SAME


def test_a_busy_site_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "sleep", lambda _: None)
    answers = iter([429, 503, 200])
    transport = httpx.MockTransport(lambda _: httpx.Response(next(answers), text="Sample"))
    with httpx.Client(transport=transport) as client:
        assert check_sources.fetch_with(client)("https://example.com") == "Sample"


@pytest.mark.skipif(os.environ.get("NX_CHECK_LINKS") != "1", reason="set NX_CHECK_LINKS=1")
def test_every_link_still_says_what_the_catalogue_says() -> None:
    with httpx.Client(follow_redirects=True, timeout=30) as client:
        findings = check(check_sources.raw_catalogue(), check_sources.fetch_with(client))
    assert [item for item in findings if item.outcome is Outcome.DIFFERS] == []
