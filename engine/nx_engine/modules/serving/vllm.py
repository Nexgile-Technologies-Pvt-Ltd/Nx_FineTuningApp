"""vLLM: for Linux with an NVIDIA GPU. It answers many requests at once.

It reads safetensors itself, so nothing is converted. It also takes a new adapter while it
runs. The makers of vLLM warn that this is unsafe outside a closed, trusted environment
(https://docs.vllm.ai/en/v0.35.0/features/lora/). Here only this file can do it: it has the
only key of the server, and `tools/serve_vllm.py` closes every other route.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Collection, Sequence
from pathlib import Path
from typing import Any

import httpx

from nx_engine.contracts.catalogue import LocalModel
from nx_engine.contracts.compute import Compute, ComputeError, Gpu, PackKind
from nx_engine.contracts.serving import (
    Engine,
    NotSupportedError,
    NotTrustedError,
    ServingError,
    StartFailedError,
)
from nx_engine.modules.serving.conversion import (
    READ_BY_THE_CONVERTER,
    AdapterSource,
    Precision,
    TrainedModel,
    check_source,
    disk_error,
    has_no_memory,
    rank_and_alpha,
    write_adapter,
)
from nx_engine.modules.serving.door import HOST, Upstream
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
from nx_engine.modules.serving.tools import serve_vllm as tool

BASE = "base"
"""The name of the model without an adapter. An adapter has its digest as its name."""
AT_ONCE = 16
"""Requests that are calculated together (proposed). More wait in vLLM's own queue."""
GPU_PLACES = 4
"""Adapters that are in the memory of the GPU at the same time (proposed). vLLM keeps the
others in the memory of the computer, and exchanges them when they are asked for."""
RANKS = (32, 64, 128, 256, 320, 512)
"""The places are as large as the largest adapter that may come. vLLM allows these sizes,
and smaller ones. A server that starts with small adapters still has room for rank 32."""
ADD_SECONDS = 300.0

type State = tuple[tuple[str, int, int], ...]


class Vllm:
    """One model on one GPU, with 16-bit weights."""

    engine = Engine.VLLM
    adds_adapters = True

    def __init__(
        self, compute: Callable[[], Compute], client: Client, launcher: Launcher, folder: Path
    ) -> None:
        self._compute = compute
        self._client = client
        self._launcher = launcher
        self._folder = folder
        self._checked: dict[Path, State] = {}
        """Folders whose files were compared with their digests, and how they looked then."""
        self._trained: dict[Path, frozenset[str]] = {}
        """Folders with weights of the user, and the SHA-256 of these files."""

    def clean_up(self) -> None:
        """At the start of the app. The folders hold only links and copies."""
        shutil.rmtree(self._folder, ignore_errors=True)

    def forget(self, digests: Collection[str] | None = None) -> None:
        """Delete what was made from these files, or from all files of the user."""
        for place, made_from in list(self._trained.items()):
            if digests is None or not made_from.isdisjoint(digests):
                del self._trained[place]
                self._checked.pop(place, None)
                shutil.rmtree(place, ignore_errors=True)

    def prepare_model(
        self, digest: str, weights: Weights, precision: Precision, is_cancelled: IsCancelled
    ) -> LoadedModel:
        if precision is not Precision.FULL:
            raise NotSupportedError("This model server only reads weights with 16 bits.")

        place = self._folder / f"model-{digest[:32]}"

        def fill(folder: Path) -> None:
            with weights() as source:
                check_source(source, is_cancelled)
                if isinstance(source, TrainedModel):
                    self._trained[place] = frozenset(
                        digest for name, digest in source.files.items() if _is_weights(name)
                    )
                _link(source, folder)

        self._place(place, fill)
        return LoadedModel(place, _size(place), made_with=self._tool())

    def prepare_adapter(
        self, source: AdapterSource, base: Weights, is_cancelled: IsCancelled
    ) -> LoadedAdapter:
        rank, _ = rank_and_alpha(source.config)
        ranks = source.config.get("rank_pattern")
        if isinstance(ranks, dict):
            rank = max([rank, *(r for r in ranks.values() if isinstance(r, int))])
        if rank > RANKS[-1]:
            raise NotSupportedError(
                f"This adapter has rank {rank}, and the model server loads at most {RANKS[-1]}.",
                next_step="Merge the adapter into its base model, and serve the merged weights.",
            )
        config = {**source.config, "base_model_name_or_path": None}
        text = json.dumps([source.digest, config], sort_keys=True)
        folder = self._folder / f"adapter-{hashlib.sha256(text.encode()).hexdigest()[:32]}"

        def fill(folder: Path) -> None:
            write_adapter(source, config, folder / "files")

        self._trained[folder] = frozenset({source.digest})
        # A date can be set by anybody. An adapter is small, so it is written every time.
        self._checked.pop(folder, None)
        place = self._place(folder, fill) / "files"
        return LoadedAdapter(source.digest, place, _size(place), rank)

    def _tool(self) -> str | None:
        try:
            pack = self._compute().require_pack(PackKind.GPU_SERVER)
        except ComputeError:
            return None  # Its start says what is missing.
        return f"{pack.kind.value} {pack.version}"

    def let_go(self, prepared: Sequence[LoadedModel | LoadedAdapter]) -> None:
        """Weights of the user go, because nobody else may read them (DSK-12). Copies of a base
        model go too, because they need as much space as the model. Links to one can stay."""
        for place in {it.path for it in prepared if isinstance(it, LoadedModel)}:
            if place not in self._trained and not _are_links(place):
                self._checked.pop(place, None)
                shutil.rmtree(place, ignore_errors=True)
        for it in prepared:
            place = it.path if isinstance(it, LoadedModel) else it.path.parent
            if self._trained.pop(place, None) is not None:
                self._checked.pop(place, None)
                shutil.rmtree(place, ignore_errors=True)

    def start(self, load: Load, is_cancelled: IsCancelled) -> RunningServer:
        ranks = [adapter.rank for adapter in load.adapters]
        largest = next(size for size in RANKS if size >= max(ranks, default=0))
        cache = self._folder / "cache"
        server = self._launcher.start(
            PackKind.GPU_SERVER,
            "python",
            lambda port: arguments(load, port, largest if load.adapters else None),
            key_name=tool.KEY,
            folder=self._folder,
            environment=self._environment(cache, load.only_on),
            make_upstream=lambda url, key: Upstream(url, key, AT_ONCE, prepare, mixes=True),
            adapters=frozenset(adapter.digest for adapter in load.adapters),
            explain=explain,
            is_port_taken=lambda log: PORT_TAKEN.search(log) is not None,
            is_cancelled=is_cancelled,
        )
        if load.adapters:
            server.load_adapter = lambda adapter: (
                adapter.rank <= largest and self._add(server, adapter)
            )
        return server

    def _environment(self, cache: Path, only_on: Gpu | None) -> dict[str, str]:
        try:
            gpu = only_on or self._compute().probe().chosen_gpu
        except ComputeError as error:
            raise ServingError(error.detail, next_step=error.next_step) from None
        return {
            # Only the controller has the key that these routes ask for.
            "VLLM_ALLOW_RUNTIME_LORA_UPDATING": "True",
            # Nothing leaves the computer: no figures for the makers, no downloads.
            "VLLM_NO_USAGE_STATS": "1",
            "DO_NOT_TRACK": "1",
            "HF_HUB_OFFLINE": "1",
            "HF_HOME": str(cache),
            "VLLM_CACHE_ROOT": str(cache),
            "VLLM_CONFIG_ROOT": str(cache),
            **({"CUDA_VISIBLE_DEVICES": gpu.id} if gpu else {}),
        }

    def _add(self, server: RunningServer, adapter: LoadedAdapter) -> bool:
        try:
            with self._client() as http:
                answer = http.post(
                    f"{server.upstream.base_url}/v1/load_lora_adapter",
                    json={"lora_name": adapter.digest, "lora_path": str(adapter.path)},
                    headers={"Authorization": f"Bearer {server.upstream.key}"},
                    timeout=ADD_SECONDS,
                )
        except httpx.HTTPError:
            raise StartFailedError(
                "The model server stopped answering while it loaded this adapter."
            ) from None
        if answer.status_code == 200:
            return True
        raise _BAD_ADAPTER

    # --- files ---

    def _place(self, place: Path, fill: Callable[[Path], None]) -> Path:
        """A folder with checked files. It is made again when anything in it has changed."""
        if place in self._checked and self._checked[place] == _state(place):
            return place
        self._folder.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="work-", dir=self._folder))
        try:
            fill(work)
            shutil.rmtree(place, ignore_errors=True)
            work.rename(place)
        except OSError as error:
            raise disk_error(error) from None
        finally:
            shutil.rmtree(work, ignore_errors=True)
        self._checked[place] = _state(place)
        return place


def arguments(load: Load, port: int, largest_rank: int | None) -> list[str]:
    """Without adapters, vLLM starts without room for them. Not every model can have some."""
    more: list[str] = []
    if largest_rank is not None:
        more = [
            "--enable-lora",
            *("--max-loras", str(GPU_PLACES)),
            *("--max-lora-rank", str(largest_rank)),
            *("--lora-modules", *(f"{a.digest}={a.path}" for a in load.adapters)),
        ]
    return [
        *("-I", str(Path(tool.__file__).resolve()), "serve", str(load.model.path)),
        *("--host", HOST, "--port", str(port)),
        *("--served-model-name", BASE),
        *("--load-format", "safetensors"),
        *("--max-model-len", str(load.context_tokens), "--max-num-seqs", str(AT_ONCE)),
        # Not a share of the GPU, which is vLLM's own way. It would take 92 % of it.
        *("--kv-cache-memory-bytes", str(load.cache_bytes)),
        # A model that also sees pictures would load them from any address in a request.
        "--language-model-only",
        "--disable-fastapi-docs",
        "--disable-uvicorn-access-log",
        *more,
    ]


def prepare(body: dict[str, Any], adapter: str | None) -> dict[str, Any]:
    """vLLM chooses the adapter by the name of the model."""
    if "content" in body and not {"messages", "prompt"} & body.keys():
        # `/tokenize` as llama.cpp has it. The callers know only that form.
        body = {"prompt": body["content"], "add_special_tokens": body.get("add_special", False)}
    return {**body, "model": adapter or BASE}


PORT_TAKEN = re.compile(rb"\[Errno 98\]|address already in use", re.I)

_BAD_ADAPTER = NotSupportedError(
    "The model server cannot put this adapter on its base model.",
    next_step="Merge the adapter into its base model, and serve the merged weights.",
)
_NO_CACHE = re.compile(rb"No available memory for the cache blocks", re.I)
_OWN_CODE = re.compile(rb"trust_remote_code")
_UNKNOWN = re.compile(rb"Model architectures? .{0,200} (is|are) not supported", re.S)
_ADAPTER = re.compile(
    rb"does not support LoRA|unsupported LoRA|greater than max_lora_rank|LoRA adapter", re.I
)
_DRIVER = re.compile(rb"NVIDIA driver on your system is too old|No CUDA GPUs are available", re.I)


def explain(exit_code: int | None, log: bytes) -> ServingError:
    """Why it did not start. Known patterns only: the log names files of the user."""
    if has_no_memory(exit_code, log) or _NO_CACHE.search(log):
        return StartFailedError(
            "The memory of the GPU was not enough to load this model.",
            next_step="Stop another model or a training run, then try again.",
        )
    if _DRIVER.search(log):
        return StartFailedError(
            "The model server cannot use the GPU.",
            next_step="Open Compute and check the computer. The driver may be too old.",
        )
    if _OWN_CODE.search(log):
        return NotTrustedError(
            "This model asks to run its own code. The app never allows that.",
            next_step="Choose a model that needs no code of its own.",
        )
    if _UNKNOWN.search(log):
        return NotSupportedError("The model server does not know this type of model.")
    if _ADAPTER.search(log):
        return _BAD_ADAPTER
    return StartFailedError(f"The model server ended while it loaded the model (code {exit_code}).")


def _is_weights(name: str) -> bool:
    return name.lower().endswith(".safetensors")


def _link(source: LocalModel, folder: Path) -> None:
    """A second name for each file costs no space. Another drive needs a copy."""
    for name in source.files:
        file = source.folder / name
        if file.suffix.lower() not in READ_BY_THE_CONVERTER or Path(name).name != name:
            continue
        try:
            os.link(file, folder / name)
        except OSError:
            shutil.copyfile(file, folder / name)


def _are_links(folder: Path) -> bool:
    try:
        return all(file.stat().st_nlink > 1 for file in folder.glob("*.safetensors"))
    except OSError:
        return False


def _state(folder: Path) -> State:
    try:
        found = [(p.name, p.stat()) for p in folder.rglob("*") if p.is_file()]
    except OSError:
        return ()
    return tuple(sorted((name, s.st_size, s.st_mtime_ns) for name, s in found))


def _size(folder: Path) -> int:
    return sum(p.stat().st_size for p in folder.glob("*.safetensors"))
