"""The llama.cpp server: how to start it, and what a request for one adapter looks like.

It has all adapters of one base model in memory. Which of them is on is a field of each
request (docs/decisions/E15.6.md has the measurements behind the choices here).
"""

from __future__ import annotations

import logging
import os
import re
import socket
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import httpx

from nx_engine.contracts.compute import Compute, ComputeError, Gpu, PackKind
from nx_engine.contracts.serving import (
    Engine,
    NotSupportedError,
    ServingError,
    StartFailedError,
)
from nx_engine.modules.serving.conversion import (
    AdapterSource,
    Converter,
    Precision,
    Reads,
    has_no_memory,
    tail,
)
from nx_engine.modules.serving.door import HOST, Prepare, Upstream
from nx_engine.modules.serving.engines import (
    Client,
    IsCancelled,
    Launcher,
    Load,
    LoadedAdapter,
    LoadedModel,
    RunningServer,
    Weights,
)

log = logging.getLogger(__name__)

PROGRAM = "llama-server"
KEY = "LLAMA_API_KEY"
"""The key goes through the environment. Other users could read the arguments."""
SHARES = 2
"""A server on the processor takes this part of its cores. Its threads wait for each other
without letting go of a core, so two servers that both take all cores stand still
(docs/decisions/E15.5.md has the measurement)."""


class LlamaCpp:
    """Runs on Windows, macOS and Linux, on a GPU or on the processor."""

    engine = Engine.LLAMA_CPP
    adds_adapters = False

    def __init__(
        self,
        compute: Callable[[], Compute],
        client: Client,
        converter: Converter,
        launcher: Launcher,
    ) -> None:
        self._compute = compute
        self._client = client
        self._converter = converter
        self._launcher = launcher

    def prepare_model(
        self, digest: str, weights: Weights, precision: Precision, is_cancelled: IsCancelled
    ) -> LoadedModel:
        made = self._converter.known_model(digest, precision, is_cancelled)
        if made is None:
            with weights() as source:
                made = self._converter.model(source, precision, is_cancelled=is_cancelled)
        return LoadedModel(
            made.path, made.size_bytes, made.reads, sha256=made.sha256, made_with=made.converter
        )

    def prepare_adapter(
        self, source: AdapterSource, base: Weights, is_cancelled: IsCancelled
    ) -> LoadedAdapter:
        with base() as model:
            made = self._converter.adapter(source, model, is_cancelled=is_cancelled)
        return LoadedAdapter(source.digest, made.path, made.size_bytes, sha256=made.sha256)

    def let_go(self, prepared: Sequence[LoadedModel | LoadedAdapter]) -> None:
        """Making a GGUF file takes minutes, so it stays for the next time, but locked."""
        for it in prepared:
            self._converter.let_go(it.path)

    def start(self, load: Load, is_cancelled: IsCancelled) -> RunningServer:
        device = self._device(load.only_on) if load.on_gpu else "none"
        if load.only_on and device is None:
            raise NotSupportedError(
                f"The model server cannot tell “{load.only_on.name}” apart from another GPU of "
                "this computer, so it cannot start a copy there.",
                next_step="Install the add-on pack for GPU servers. It can use GPUs of one type.",
            )
        names = tuple(adapter.digest for adapter in load.adapters)
        server = self._launcher.start(
            PackKind.MODEL_SERVER,
            PROGRAM,
            lambda port: arguments(load, port, device),
            key_name=KEY,
            folder=load.model.path.parent,
            make_upstream=lambda url, key: Upstream(url, key, load.slots, prepare(names)),
            adapters=frozenset(names),
            explain=explain,
            is_port_taken=lambda log: PORT_TAKEN.search(log) is not None,
            is_cancelled=is_cancelled,
        )
        if load.model.reads and not self._reads_the_same(server, load.model.reads):
            server.end()
            raise NotSupportedError(
                "The model server reads a text in other pieces than this model did in its "
                "training, so its answers would be worse than in the tests.",
                next_step="Serve this model on a computer with the add-on pack for GPU servers.",
            )
        return server

    def _reads_the_same(self, server: RunningServer, wanted: Reads) -> bool:
        try:
            with self._client() as http:
                answer = http.post(
                    f"{server.upstream.base_url}/tokenize",
                    json={"content": wanted.text, "add_special": False, "parse_special": True},
                    headers={"Authorization": f"Bearer {server.upstream.key}"},
                    timeout=30,
                )
            found = answer.json()["tokens"]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            log.warning("The model server did not say how it reads a text.")
            return True
        return tuple(found) == wanted.tokens

    def _device(self, only_on: Gpu | None) -> str | None:
        """Only for computers with several GPUs, where the user has chosen one."""
        report = self._compute().probe()
        chosen = only_on or report.chosen_gpu
        if chosen is None or len(report.machine.gpus) < 2:
            return None
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            log = Path(folder) / "devices.txt"
            try:
                asked = self._compute().start_program(
                    PackKind.MODEL_SERVER,
                    PROGRAM,
                    ["--list-devices"],
                    folder=Path(folder),
                    log=log,
                    used_by="a model that is starting",
                )
            except ComputeError:
                return None  # The start itself then says why.
            until = time.monotonic() + 30
            while asked.is_running() and time.monotonic() < until:
                time.sleep(0.05)
            asked.end()
            return find_device(tail(log).decode("utf-8", "replace"), chosen.name)


def arguments(load: Load, port: int, device: str | None = None) -> list[str]:
    """Adapters are named from the folder of the model, because "," and ":" separate them there."""
    here = load.model.path.parent
    more: list[str] = []
    if load.adapters:
        # "Off" until a request asks for it. `--lora-init-without-apply` does not do that.
        more += ["--lora-scaled", ",".join(f"{_from(here, a.path)}:0.0" for a in load.adapters)]
    if device:
        more += ["--device", device]
    if not load.on_gpu:
        more += ["--threads", str(max(1, (os.cpu_count() or 2) // SHARES))]
    return [
        *("--host", HOST, "--port", str(port)),
        *("--no-slots", "--no-ui", "--offline"),
        "--jinja",
        *("-lv", "2"),  # Warnings and errors only. Prompts are never in this log.
        *("-m", load.model.path.name),
        *("-c", str(load.context_tokens * load.slots), "-np", str(load.slots)),
        *more,
    ]


def _from(folder: Path, file: Path) -> str:
    return Path(os.path.relpath(file, folder)).as_posix()


def prepare(adapters: Sequence[str]) -> Prepare:
    """A request names every adapter. One that it leaves out would keep its default."""

    def with_adapter(body: dict[str, Any], adapter: str | None) -> dict[str, Any]:
        scales = [{"id": n, "scale": float(name == adapter)} for n, name in enumerate(adapters)]
        return {**body, "lora": scales}

    return with_adapter


PORT_TAKEN = re.compile(rb"couldn't bind HTTP server socket")

_DLL_MISSING = (0xC0000135, 0xC0000135 - 2**32)
"""STATUS_DLL_NOT_FOUND, as an unsigned and as a signed number."""
_LIBRARY = re.compile(rb"error while loading shared libraries: ([\w.+-]+)")
_OLD_SYSTEM = re.compile(rb"version `(GLIBC|GLIBCXX|CXXABI)_[\d.]+' not found")
_ADAPTER = re.compile(rb"failed to (load|apply) lora adapter", re.I)
_UNKNOWN = re.compile(rb"unknown (model architecture|pre-tokenizer type)", re.I)


def explain(exit_code: int | None, log: bytes) -> ServingError:
    """Why it did not start. Known patterns only: the log names files of the user."""
    if has_no_memory(exit_code, log):
        return StartFailedError(
            "The memory was not enough to load this model.",
            next_step="Close other programs or stop another model, then try again.",
        )
    if exit_code in _DLL_MISSING:
        return StartFailedError(
            "Windows did not find a part of the model server.",
            next_step="Open Compute, choose Add-on packs, then Repair.",
        )
    if found := _LIBRARY.search(log):
        name = found[1].decode("ascii", "replace")
        return StartFailedError(
            f"This computer has no “{name}”, which the model server needs.",
            next_step=f"Ask your administrator to install the system package with {name}.",
        )
    if _OLD_SYSTEM.search(log):
        return StartFailedError(
            "This system is too old for the model server.",
            next_step="Use Ubuntu 22.04, Red Hat 10 or a newer system, or a GPU server.",
        )
    if _UNKNOWN.search(log):
        return NotSupportedError("The model server does not know this type of model.")
    if _ADAPTER.search(log):
        return NotSupportedError(
            "The model server cannot put this adapter on its base model.",
            next_step="Merge the adapter into its base model, and serve the merged weights.",
        )
    return StartFailedError(f"The model server ended while it loaded the model (code {exit_code}).")


def free_port() -> int:
    """A port that is free now. Another program can still take it before the server does."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((HOST, 0))
        port: int = probe.getsockname()[1]
        return port


_DEVICE = re.compile(r"^\s+(\S+): (.+) \(\d+ MiB, \d+ MiB free\)$", re.M)


def find_device(listed: str, gpu_name: str) -> str | None:
    """The name that llama.cpp has for the GPU that the user chose, from `--list-devices`.
    None when it cannot be told apart from another one. The server then uses all of them."""
    fits = [m[1] for m in _DEVICE.finditer(listed) if m[2].strip().lower() == gpu_name.lower()]
    return fits[0] if len(fits) == 1 else None
