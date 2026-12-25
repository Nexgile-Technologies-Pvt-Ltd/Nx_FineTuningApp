"""One engine plays the desktop and the team server. The requests between them go through `Wire`, which can break."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.desktop import Desktop, TeamServer
from nx_engine.contracts.evaluation import Evaluation, EvaluationRun, Subject
from nx_engine.contracts.registry import (
    Export,
    Exports,
    ExportWanted,
    FileKind,
    Imported,
    ListedFile,
    ListedTests,
    NotInExport,
    ReceivedDataset,
    Registry,
    Version,
)
from nx_engine.core import host, registry
from nx_engine.core.settings import Settings
from nx_engine.fakes.desktop import CODE, SERVER
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.registry import (
    PASSED_VERSION_ID,
    FakeExports,
    FakeRegistry,
    sample_new_version,
)
from pydantic import TypeAdapter

PLAYED = frozenset({"catalogue", "desktop", "evaluation", "registry", "security"})


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """Projects are real, because the desktop makes a line on the server. All others are played by stand-ins."""
    return replace(
        settings,
        enable_modules=settings.enable_modules | {"projects"},
        disable_modules=(settings.disable_modules - {"projects"}) | PLAYED,
    )


class MadeUpExports(FakeExports):
    """The stand-in, with 20 MB of made-up weights and two test results."""

    def __init__(self, made: FakeRegistry, runs: tuple[EvaluationRun, ...]) -> None:
        super().__init__(made)
        self.runs = runs
        self.taken: list[tuple[str, str, int]] = []
        self.refuse: Exception | None = None
        self.weights = bytes(range(256)) * 80_000

    def prepare(self, version_id: str, wanted: ExportWanted) -> Export:
        made = super().prepare(version_id, wanted)
        content = made.content
        dataset = (
            content.datasets[0].model_copy(update={"folder": "datasets/made-up"})
            if wanted.datasets
            else None
        )
        test_set = ListedTests(
            test_set_id=self.runs[0].test_set_id,
            name="Made-up claims",
            version=1,
            path="tests/made-up.jsonl" if wanted.tests else None,
            open_cases=2,
            blind_cases=0,
            has_blind_cases=False,
        )
        listed = [("adapter/adapter_model.safetensors", FileKind.ADAPTER, len(self.weights))]
        listed += [(f"evaluations/{run.id}.json", FileKind.EVALUATION, 1) for run in self.runs]
        if dataset:
            listed += [("datasets/made-up/train.jsonl", FileKind.DATASET, 1_000)]
        if wanted.tests:
            listed += [("tests/made-up.jsonl", FileKind.TESTS, 100)]
        files = [
            ListedFile(path=path, sha256="0" * 64, size_bytes=size, kind=kind)
            for path, kind, size in listed
        ]
        left_out = [] if dataset else [NotInExport(what="The rows", reason="Not wanted.")]
        content = content.model_copy(
            update={
                "files": files,
                "datasets": [dataset] if dataset else [],
                "tests": [test_set],
                "left_out": left_out,
            }
        )
        size = sum(it.size_bytes for it in files)
        made = replace(made, content=content, size_bytes=size)
        self.exports[made.id] = made
        return made

    def stream(self, export_id: str) -> Iterator[bytes]:
        found = io.BytesIO()
        with zipfile.ZipFile(found, "w") as archive:
            archive.writestr("adapter/adapter_model.safetensors", self.weights)
            for run in self.runs:
                text = TypeAdapter(EvaluationRun).dump_json(run)
                archive.writestr(f"evaluations/{run.id}.json", text)
            archive.writestr("export.json", self.get(export_id).content.model_dump_json())
        content = found.getvalue()
        for start in range(0, len(content), 1_000_000):
            yield content[start : start + 1_000_000]

    def take_in(self, file: Path, *, line_id: str, note: str, **more: bool) -> Imported:
        if self.refuse:
            raise self.refuse
        self.taken.append((line_id, note, file.stat().st_size))
        done = super().take_in(file, line_id=line_id, note=note, **more)
        problem = ReceivedDataset(
            name="Made-up claims, version 1",
            version_id=None,
            has_same_digest=False,
            problem="A made-up problem.",
        )
        return replace(done, datasets=(problem,))


@dataclass
class Wire:
    """What goes from the desktop to the server."""

    client: TestClient
    requests: list[tuple[str, str]] = field(default_factory=list)
    sent_bytes: int = 0
    on_part: Callable[[int], httpx.Response | None] | None = None
    """Gets the number of the part. It can raise, or answer in place of the server."""
    parts: int = 0
    sizes: list[int] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode()
        self.requests.append((request.method, path.split("?")[0]))
        content = request.read()
        if request.method == "PUT":
            self.parts += 1
            self.sizes.append(len(content))
            if self.on_part and (answer := self.on_part(self.parts)) is not None:
                return answer
            self.sent_bytes += len(content)
        headers = {name: value for name, value in request.headers.items() if name == "content-type"}
        found = self.client.request(request.method, path, content=content, headers=headers)
        return httpx.Response(found.status_code, headers=dict(found.headers), content=found.content)


@dataclass
class Both:
    """The two sides, and what is on them."""

    client: TestClient
    wire: Wire
    exports: MadeUpExports
    server: TeamServer
    version: Version
    here: str
    """The project on the desktop."""
    there: str
    """The one on the server."""

    def plan(self, *, version_id: str = "", with_rows: bool = True) -> dict[str, Any]:
        wanted = {"version_id": version_id or self.version.id, "with_rows": with_rows}
        answer = self.client.post("/api/v1/publishing/plans", json=wanted)
        assert answer.status_code == 201, answer.text
        found: dict[str, Any] = answer.json()
        return found

    def body(self, **wanted: Any) -> dict[str, Any]:
        place = {"id": self.there, "name": "Claims", "business_unit": "Made-up unit"}
        export_id = self.plan(**wanted)["export_id"]
        return {"export_id": export_id, "server_id": self.server.id, "place": place}

    def get(self, path: str) -> Any:
        answer = self.client.get(f"/api/v1/{path}")
        assert answer.status_code == 200, answer.text
        return answer.json()

    def lines_there(self) -> list[Any]:
        found: list[Any] = self.get(f"projects/{self.there}/lines")["items"]
        return found


@pytest.fixture
def both(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Both:
    monkeypatch.setattr(host.Host, "is_server", property(lambda _: True))

    def make(path: str, **body: Any) -> str:
        answer = client.post(f"/api/v1/{path}", json=body)
        assert answer.status_code == 201, answer.text
        return str(answer.json()["id"])

    people = {"business_unit": "Made-up unit", "owner_name": "Ana"}
    here = make("projects", name="My computer", **people)
    there = make("projects", name="Claims", **people)
    line = make(
        f"projects/{here}/lines", name="Triage", task_description="Sorts.", owner_name="Ana"
    )
    model = Subject.version(PASSED_VERSION_ID)
    evaluation = registry.get(Evaluation)
    made: Any = registry.get(Registry)
    exports = MadeUpExports(
        made, tuple(evaluation.run(CLAIMS_TEST_SET_ID, model) for _ in range(2))
    )
    registry.current().provide(Exports, exports)
    servers: Any = registry.get(Desktop).servers
    wire = Wire(client)
    servers.respond = wire
    added = servers.add(SERVER, "Made-up server")
    servers.begin_sign_in(added.id, "sample", port=None)
    server = servers.finish_sign_in(added.id, CODE, None)
    catalogue: Any = registry.get(Catalogue)
    allowed = next(iter(catalogue.models))
    new = sample_new_version(line_id=line)
    version = registry.get(Registry).register(
        replace(new, base=replace(new.base, model_id=allowed), teachers=())
    )
    return Both(client, wire, exports, server, version, here, there)
