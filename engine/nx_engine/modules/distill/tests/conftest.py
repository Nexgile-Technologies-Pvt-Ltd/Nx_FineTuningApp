"""A workspace in which every other module is a stand-in, with one hosted teacher that has a
made-up price. ALL MODELS, PRICES AND DOCUMENTS HERE ARE MADE UP."""

from __future__ import annotations

import base64
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute
from nx_engine.contracts.cost import Cost
from nx_engine.contracts.curation import Chunk, Curation
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.fit import Fit
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.pricing import Pricing, PurchasePath, TokenPrice, TokenRates
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Security
from nx_engine.contracts.sources import Sources
from nx_engine.core import registry
from nx_engine.fakes.catalogue import (
    LOCKED_TEACHER_ID,
    OPEN_STUDENT_ID,
    OPEN_TEACHER_ID,
    FakeCatalogue,
)
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.cost import FakeCost
from nx_engine.fakes.curation import FakeCuration, make_chunk
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.evaluation import FakeEvaluation
from nx_engine.fakes.fit import FakeFit
from nx_engine.fakes.llm import FakeLlm
from nx_engine.fakes.pricing import FakePricing
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID, FakeProjects
from nx_engine.fakes.security import FakeSecurity
from nx_engine.fakes.sources import FakeSources

#: A hosted teacher. In these tests it has a made-up approval and a made-up price.
HOSTED_ID = LOCKED_TEACHER_ID
_READ_ON = date(2026, 12, 1)


def made_up_price(
    model_id: str = HOSTED_ID, *, path: str = "direct:sample-provider", currency: str = "USD"
) -> TokenPrice:
    """1.00 for a million tokens in, 10.00 for a million tokens out."""
    return TokenPrice(
        id="01900000-0000-7000-8000-0000000006d1",
        path=PurchasePath.parse(path),
        currency=currency,
        starts_on=_READ_ON,
        read_on=_READ_ON,
        source_url="https://example.com/made-up-prices",
        source_note="Made-up sample price",
        model=model_id,
        rates=(TokenRates(1_000_000, 10_000_000),),
    )


def sample_passages(count: int = 6) -> list[Chunk]:
    return [
        make_chunk(
            f"Sample passage {number}: a claim of kind {number} is checked in {number + 2} days.",
            project_id=CLAIMS_PROJECT_ID,
            document_id=f"sample-document-{number % 2}",
            document_name=f"Sample guide {number % 2}.pdf",
            ordinal=number,
            category_id="sample-motor" if number % 2 else None,
            category_name="Sample: Motor" if number % 2 else None,
            heading_path=("Sample rules", f"Kind {number}"),
        )
        for number in range(count)
    ]


@dataclass
class Bench:
    """Everything a test needs to plan a distillation, and to change what is around it."""

    client: TestClient
    catalogue: FakeCatalogue
    compute: FakeCompute
    cost: FakeCost
    curation: FakeCuration
    datasets: FakeDatasets
    evaluation: FakeEvaluation
    llm: FakeLlm
    projects: FakeProjects
    security: FakeSecurity
    api: str = "/api/v1/distill"

    def get(self, path: str, *, status: int = 200, **query: str | int) -> Any:
        answer = self.client.get(self.api + path, params=query)
        assert answer.status_code == status, answer.text
        return answer.json()

    def post(self, path: str, body: object = None, *, status: int = 200) -> Any:
        answer = self.client.post(self.api + path, json=body)
        assert answer.status_code == status, answer.text
        return answer.json()

    def add_file(
        self, content: str | bytes, file_name: str = "prompts.txt", *, status: int = 201
    ) -> Any:
        raw = content.encode() if isinstance(content, str) else content
        return self.post(
            "/prompt-sets/from-file",
            {
                "line_id": CLAIMS_LINE_ID,
                "name": "Sample questions",
                "file_name": file_name,
                "content_base64": base64.b64encode(raw).decode(),
            },
            status=status,
        )

    def questions(self, count: int = 200) -> str:
        """Add so many made-up questions and return the ID of the set."""
        lines = (f"Sample question {number:05d} about a claim?" for number in range(count))
        return str(self.add_file("\n".join(lines))["id"])

    def plan(self, choices: dict[str, Any]) -> dict[str, Any]:
        plan: dict[str, Any] = self.post("/plan", choices)
        return plan

    def start(self, choices: dict[str, Any]) -> dict[str, Any]:
        plan = self.plan(choices)
        assert plan["can_start"], plan["problems"]
        run: dict[str, Any] = self.post(
            "/runs", {"choices": choices, "confirmed": plan["digest"]}, status=201
        )
        return run


@pytest.fixture
def bench(client: TestClient, tmp_path: Path) -> Bench:
    catalogue = FakeCatalogue()
    for model in catalogue.models.values():
        folder = tmp_path / "models" / model.id
        folder.mkdir(parents=True)
        (folder / "model.safetensors").write_bytes(b"sample")
        catalogue.put_local_files(model.id, folder)
    pricing = FakePricing(token_prices=[made_up_price()])
    made = Bench(
        client=client,
        catalogue=catalogue,
        compute=FakeCompute(),
        cost=FakeCost(pricing),
        curation=FakeCuration(sample_passages()),
        datasets=FakeDatasets(),
        evaluation=FakeEvaluation(),
        llm=FakeLlm(catalogue),
        projects=FakeProjects(),
        security=FakeSecurity(),
    )
    provided: list[tuple[type[Any], Any]] = [
        (Catalogue, catalogue),
        (Compute, made.compute),
        (Cost, made.cost),
        (Curation, made.curation),
        (Datasets, made.datasets),
        (Evaluation, made.evaluation),
        (Fit, FakeFit()),
        (Llm, made.llm),
        (Pricing, pricing),
        (Projects, made.projects),
        (Security, made.security),
        (Sources, FakeSources()),
    ]
    for contract, stand_in in provided:
        registry.current().provide(contract, stand_in)
    return made


Make = Callable[..., dict[str, Any]]


@pytest.fixture
def choices(bench: Bench) -> Make:
    """What the screen sends: a teacher, a student, prompts and a budget. Nothing else."""

    def make(prompts: int | str = 200, **changes: Any) -> dict[str, Any]:
        return {
            "project_id": CLAIMS_PROJECT_ID,
            "line_id": CLAIMS_LINE_ID,
            "teacher_id": OPEN_TEACHER_ID,
            "student_id": OPEN_STUDENT_ID,
            "prompt_set_id": bench.questions(prompts) if isinstance(prompts, int) else prompts,
            "budget": {"amount": "25.00", "currency": "USD"},
        } | changes

    return make


def codes(plan: dict[str, Any]) -> Sequence[str]:
    return [problem["code"] for problem in plan["problems"]]
