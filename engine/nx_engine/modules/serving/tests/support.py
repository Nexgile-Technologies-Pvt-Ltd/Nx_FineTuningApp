"""A small world for tests: made-up models, stand-ins for every program, and real processes."""

from __future__ import annotations

import io
import json
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, BinaryIO

import httpx
import sqlalchemy as sa
from nx_engine.contracts.compute import Machine, ProbeReport
from nx_engine.contracts.registry import (
    BaseModel,
    FileRole,
    NewVersion,
    Version,
    VersionFile,
)
from nx_engine.contracts.security import UnderHoldError
from nx_engine.contracts.serving import Endpoint, Engine, StartFailedError
from nx_engine.core.db import Database
from nx_engine.core.types import utc_now
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.compute import FakeCompute, workstation
from nx_engine.fakes.registry import FakeRegistry, sample_new_version
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.serving.controller import Controller
from nx_engine.modules.serving.conversion import Converter
from nx_engine.modules.serving.door import Door
from nx_engine.modules.serving.engines import Launcher, ServerEngine
from nx_engine.modules.serving.forms import Forms
from nx_engine.modules.serving.guard.keeper import Watch
from nx_engine.modules.serving.llama_cpp import LlamaCpp, free_port
from nx_engine.modules.serving.readable import Readable
from nx_engine.modules.serving.service import SavedProcesses
from nx_engine.modules.serving.sources import Sources
from nx_engine.modules.serving.vllm import Vllm
from sqlalchemy.orm import ORMExecuteState, Session

from .test_conversion import sha

HERE = Path(__file__).parent
MB = 1024**2
GB = 1024 * MB
SERVER = "a model that is running"
BASE = "made-up-base"
CONFIG: dict[str, object] = {
    "num_hidden_layers": 2,
    "hidden_size": 64,
    "num_attention_heads": 4,
    "max_position_embeddings": 1024,
}
LORA = {"peft_type": "LORA", "r": 16, "lora_alpha": 32, "bias": "none"}


def weights(says: str, parameters: int = 1000) -> bytes:
    """A made-up safetensors file: a real head, and words instead of numbers."""
    head = json.dumps({"w": {"dtype": "F16", "shape": [parameters], "data_offsets": [0, 0]}})
    return len(head).to_bytes(8, "little") + head.encode() + f" says: {says}".encode()


class SmallComputer(FakeCompute):
    """Each model server that runs takes some of its memory."""

    room = 100
    """For so many model servers."""

    def probe(self, *, refresh: bool = False) -> ProbeReport:
        busy = sum(p.used_by == SERVER and p.is_running() for p in self.programs.values())
        machine: Machine = replace(
            workstation(),
            gpus=(),
            memory_total_bytes=64 * GB,
            memory_free_bytes=max(0, self.room - busy) * GB,
        )
        return replace(super().probe(refresh=refresh), machine=machine, chosen_gpu_id=None)


class World:
    def __init__(
        self,
        database: Database,
        folder: Path,
        *,
        idle: float = 1800,
        compute: FakeCompute | None = None,
        engine: Engine = Engine.LLAMA_CPP,
        **more: Any,
    ) -> None:
        """`more` goes to the controller."""
        self.database = database
        self.folder = folder / "Modelle ä"
        tools = [sys.executable, str(HERE / "stand_in_tools.py")]
        stand_in = [sys.executable, str(HERE / "stand_in_vllm.py")]
        self.compute = compute or FakeCompute()
        self.compute.commands = self.compute.commands or {
            "python": stand_in if engine is Engine.VLLM else tools,
            "llama-quantize": tools,
            "llama-server": [sys.executable, str(HERE / "stand_in_server.py")],
        }
        self.catalogue = FakeCatalogue([make_model(BASE)])
        self.registry = FakeRegistry(samples=False)
        self.files: dict[str, bytes] = {}
        self.free_port: Callable[[], int] = free_port
        self.processes = SavedProcesses(
            database.session, database.read_session, lambda: self.compute
        )
        self.security = FakeSecurity()
        self.converter = converter = Converter(
            lambda: self.compute,
            database.session,
            database.read_session,
            self.folder / "served",
            Readable(lambda: self.security.files),
            look_every=0.01,
        )
        launcher = Launcher(
            lambda: self.compute,
            lambda: httpx.Client(trust_env=False),
            self.processes,
            self.folder / "logs",
            lambda: self.free_port(),
            look_every=0.02,
        )
        self.vllm = Vllm(
            lambda: self.compute,
            lambda: httpx.Client(trust_env=False),
            launcher,
            self.folder / "vllm",
        )
        engines: dict[Engine, ServerEngine] = {
            Engine.LLAMA_CPP: LlamaCpp(
                lambda: self.compute,
                lambda: httpx.Client(trust_env=False),
                converter,
                launcher,
            ),
            Engine.VLLM: self.vllm,
        }
        self.forms = Forms(database.session, database.read_session, utc_now)
        self.sources = Sources(
            lambda: self.catalogue,
            lambda: self.registry,
            self.open_file,
            self.folder / "served",
            self.forms.of,
        )
        self.door = Door(
            lambda: httpx.AsyncClient(trust_env=False),
            hold_seconds=20,
            watch=lambda *request: self.watch(*request),
        )
        self.controller = Controller(
            lambda plan, gpu, bound: engines[bound or engine],
            self.sources,
            self.door,
            lambda: self.compute,
            utc_now,
            idle=timedelta(seconds=idle),
            look_every=0.02,
            answers=self.forms.answers,
            **more,
        )
        self.http = httpx.Client(trust_env=False, timeout=20)
        self.patience = timedelta(seconds=20)
        self.add_base("the base")

    def watch(self, line_id: str, version_id: str, request_id: str | None) -> Watch | None:
        """The guardrails of a live version. There are none here."""
        return None

    # --- what is there ---

    def open_file(self, digest: str, *, project_id: str | None = None) -> BinaryIO:
        assert project_id, "On a team server each project has files of its own (NFR-4)."
        return io.BytesIO(self.files[digest])

    def add_base(self, says: str, parameters: int = 1000) -> None:
        folder = self.folder / "base"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "model.safetensors").write_bytes(weights(says, parameters))
        (folder / "config.json").write_text(json.dumps(CONFIG))
        (folder / "tokenizer.json").write_text("{}")
        self.catalogue.put_local_files(BASE, folder)

    def base(self) -> BaseModel:
        local = self.catalogue.local_files(BASE)
        return BaseModel(
            model_id=BASE, name="Made up", revision="0" * 40, digest=local.weights_digest
        )

    def file(self, name: str, content: bytes, role: FileRole) -> VersionFile:
        digest = sha(content)
        self.files[digest] = content
        return VersionFile(name=name, digest=digest, size_bytes=len(content), role=role)

    def adapter(self, says: str, config: Any = LORA, **changes: Any) -> Version:
        """A tuned version that answers with these words."""
        files = (
            self.file("adapter_model.safetensors", weights(says), FileRole.ADAPTER),
            self.file("adapter_config.json", json.dumps(config).encode(), FileRole.ADAPTER_CONFIG),
        )
        return self.add(says, replace(sample_new_version(says), files=files, **changes))

    def merged(self, says: str) -> Version:
        files = (
            self.file("model.safetensors", weights(says), FileRole.WEIGHTS),
            self.file("config.json", json.dumps(CONFIG).encode(), FileRole.CONFIG),
            self.file("tokenizer.json", b"{}", FileRole.TOKENIZER),
        )
        return self.add(says, replace(sample_new_version(says), files=files))

    def add(self, says: str, new: NewVersion) -> Version:
        if new.base == sample_new_version(says).base:
            new = replace(new, base=self.base())
        version = self.registry.register(new)
        self.catalogue.models[version.id] = make_model(version.id, base_model_id=BASE)
        return version

    def set_memory(self, *, total: int, free: int, on_gpu: bool = False) -> None:
        machine: Machine = workstation()
        gpu = replace(machine.gpus[0], memory_total_bytes=total, memory_free_bytes=free)
        self.compute.machine = (
            replace(machine, gpus=(gpu,))
            if on_gpu
            else replace(machine, gpus=(), memory_total_bytes=total, memory_free_bytes=free)
        )

    def set_gpus(self, count: int, **changes: Any) -> None:
        """All of the same type, and all free."""
        machine = workstation()
        gpus = [replace(machine.gpus[0], id=f"GPU-sample-{n}", **changes) for n in range(count)]
        self.compute.machine = replace(machine, gpus=tuple(gpus))

    # --- what it does ---

    def ready(self, endpoint: Endpoint) -> Endpoint:
        try:
            return self.controller.wait_until_ready(endpoint.id, self.patience)
        except StartFailedError:
            print(f"It was at: {self.controller.get(endpoint.id).step}")
            for log in sorted((self.folder / "logs").glob("*.log"))[-3:]:
                print(f"{log.name}:\n{log.read_text(encoding='utf-8', errors='replace')[-3000:]}")
            raise

    def ask(self, endpoint: Endpoint, text: str = "Hello") -> httpx.Response:
        now = self.controller.get(endpoint.id)
        return self.http.post(
            f"{now.base_url}/chat/completions",
            json={"messages": [{"role": "user", "content": text}]},
            headers={"Authorization": f"Bearer {now.api_key}"},
        )

    def said(self, endpoint: Endpoint, text: str = "Hello") -> str:
        answer = self.ask(endpoint, text)
        assert answer.status_code == 200, answer.text
        content: str = answer.json()["choices"][0]["message"]["content"]
        return content

    def servers(self) -> list[int]:
        """The process IDs of the model servers that run now."""
        return [
            p.process.pid
            for p in self.compute.programs.values()
            if p.used_by == SERVER and p.is_running()
        ]

    def started(self) -> int:
        """How many model servers were ever started."""
        return sum(p.used_by == SERVER for p in self.compute.programs.values())

    def close(self) -> None:
        self.controller.close()
        for program in self.compute.programs.values():
            program.end()
        self.http.close()


def eventually(check: Callable[[], bool], seconds: float = 10) -> None:
    until = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < until, "it did not happen in time"
        time.sleep(0.01)


@contextmanager
def legal_hold(object_id: str) -> Iterator[None]:
    """Refuses to delete rows of this version or line, as `security/retention/guard.py` does. A
    statement that names no version or line could touch them, so it is refused as well."""

    def look(state: ORMExecuteState) -> None:
        if isinstance(state.statement, sa.Delete):
            named = {
                value
                for name, value in state.statement.compile().params.items()
                if name.startswith(("version_id", "line_id"))
            }
            if not named or object_id in named:
                raise UnderHoldError("A legal hold protects this, so nobody can delete it.")

    sa.event.listen(Session, "do_orm_execute", look)
    try:
        yield
    finally:
        sa.event.remove(Session, "do_orm_execute", look)
