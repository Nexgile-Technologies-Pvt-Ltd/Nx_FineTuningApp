"""GGUF files are made only from safetensors that were checked (NFR-10)."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace

import pytest
from nx_engine.contracts.catalogue import LocalModel
from nx_engine.contracts.registry import weights_digest
from nx_engine.contracts.security import EncryptionMissingError
from nx_engine.contracts.serving import NotSupportedError, NotTrustedError, ServingError
from nx_engine.core.db import Database
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.security import FakeSecurity, FakeWorkspaceFiles
from nx_engine.modules.serving.conversion import (
    AdapterSource,
    CancelledError,
    Converter,
    Precision,
    TrainedModel,
    explain,
    settings_for_llama_cpp,
)
from nx_engine.modules.serving.readable import Readable

LORA = {"peft_type": "LORA", "r": 16, "lora_alpha": 32, "bias": "none"}


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def local_model(folder: Path, **more: bytes) -> LocalModel:
    """Made-up files that look like a model."""
    folder.mkdir(parents=True, exist_ok=True)
    contents = {
        "model.safetensors": b"made-up weights",
        "config.json": b"{}",
        "tokenizer.json": b"{}",
        "README.md": b"text",
    } | {name.replace("__", "."): content for name, content in more.items()}
    for name, content in contents.items():
        (folder / name).write_bytes(content)
    files = {name: sha(content) for name, content in contents.items()}
    return LocalModel(
        model_id="model-1",
        folder=folder,
        revision="0" * 40,
        files=files,
        weights_digest=weights_digest(
            {n: d for n, d in files.items() if n.endswith(".safetensors")}
        ),
    )


def adapter(content: bytes = b"made-up adapter", digest: str | None = None) -> AdapterSource:
    return AdapterSource(
        digest=digest or sha(content), open_weights=lambda: io.BytesIO(content), config=LORA
    )


class Setup(SimpleNamespace):
    converter: Converter
    source: LocalModel
    calls: Callable[[], list[str]]
    wish: Callable[[str], None]


@pytest.fixture
def setup(workspace: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Setup:
    tools = tmp_path / "tools"
    tools.mkdir()
    script = tools / "stand_in_tools.py"
    shutil.copy(Path(__file__).with_name("stand_in_tools.py"), script)
    command = [sys.executable, str(script)]
    compute = FakeCompute(commands={"python": command, "llama-quantize": command})
    wishes = tools / "wish.txt"
    monkeypatch.setenv("NX_STAND_IN", str(wishes))
    folder = tmp_path / "Modelle ä"
    security = FakeSecurity()
    log = tools / "calls.txt"
    return Setup(
        converter=Converter(
            lambda: compute,
            workspace.session,
            workspace.read_session,
            folder,
            Readable(lambda: security.files),
            look_every=0.01,
        ),
        source=local_model(tmp_path / "base model"),
        calls=lambda: log.read_text().splitlines() if log.exists() else [],
        wish=lambda text: wishes.write_text(text) and None,
    )


def test_a_model_is_converted_once(setup: Setup) -> None:
    first = setup.converter.model(setup.source)
    assert first.path.read_text().startswith("GGUF made up from")
    assert first.sha256 == sha(first.path.read_bytes())
    assert setup.converter.model(setup.source) == first
    assert len(setup.calls()) == 1
    assert [p.name for p in setup.converter.folder.iterdir()] == [first.path.name]


def test_smaller_weights_are_other_files(setup: Setup) -> None:
    made = {p: setup.converter.model(setup.source, p) for p in Precision}
    assert len({m.path for m in made.values()}) == 3
    assert made[Precision.Q4].path.read_text().endswith("as q4_k_m")
    assert "--outtype q8_0" in setup.calls()[1]


def test_changed_weights_are_refused(setup: Setup) -> None:
    (setup.source.folder / "model.safetensors").write_bytes(b"made-up w3ights")
    with pytest.raises(NotTrustedError, match="changed"):
        setup.converter.model(setup.source)
    assert setup.calls() == []


@pytest.mark.parametrize("name", ["modeling_mine.py", "pytorch_model.bin", "x.gguf", "added.json"])
def test_files_that_do_not_belong_there_are_refused(setup: Setup, name: str) -> None:
    (setup.source.folder / name).write_bytes(b"anything")
    with pytest.raises(NotTrustedError, match=name):
        setup.converter.model(setup.source)
    assert setup.calls() == []


def test_a_model_without_safetensors_is_refused(setup: Setup, tmp_path: Path) -> None:
    empty = LocalModel(
        model_id="m",
        folder=tmp_path / "tools",
        revision="r",
        files={"config.json": sha(b"")},
        weights_digest="0" * 64,
    )
    (tmp_path / "tools" / "stand_in_tools.py").rename(tmp_path / "tools" / "moved")
    with pytest.raises(NotTrustedError, match="no weights as safetensors"):
        setup.converter.model(empty)


def test_a_gguf_file_that_somebody_changed_is_made_again(setup: Setup) -> None:
    first = setup.converter.model(setup.source)
    first.path.write_bytes(b"GGUF from somewhere else")
    again = setup.converter.model(setup.source)
    assert again.path.read_bytes() != b"GGUF from somewhere else"
    assert again.sha256 == first.sha256
    assert len(setup.calls()) == 2


def test_a_copy_with_a_new_date_is_not_made_again(setup: Setup) -> None:
    first = setup.converter.model(setup.source)
    first.path.touch()
    assert setup.converter.model(setup.source) == first
    assert len(setup.calls()) == 1


def test_an_adapter_is_converted_for_its_base(setup: Setup) -> None:
    made = setup.converter.adapter(adapter(), setup.source)
    assert "adapter_config.json,adapter_model.safetensors" in made.path.read_text()
    assert "--base" in setup.calls()[0]
    with pytest.raises(NotTrustedError, match="changed after its training"):
        setup.converter.adapter(adapter(digest="1" * 64), setup.source)


def test_a_changed_adapter_with_its_old_date_is_made_again(setup: Setup) -> None:
    first = setup.converter.adapter(adapter(), setup.source)
    right, state = first.path.read_bytes(), first.path.stat()
    first.path.write_bytes(right[:-1] + b"?")
    os.utime(first.path, ns=(state.st_atime_ns, state.st_mtime_ns))
    again = setup.converter.adapter(adapter(), setup.source)
    assert again.path.read_bytes() == right


def test_rslora_gets_the_scale_that_peft_uses() -> None:
    """PEFT: `scaling = lora_alpha / math.sqrt(r)`, llama.cpp: `alpha / rank`."""
    settings = settings_for_llama_cpp({**LORA, "use_rslora": True})
    assert settings["lora_alpha"] == pytest.approx(32 * math.sqrt(16))
    assert settings_for_llama_cpp(LORA)["lora_alpha"] == 32


@pytest.mark.parametrize(
    "extra",
    [
        {"use_dora": True},
        {"modules_to_save": ["lm_head"]},
        {"rank_pattern": {"q_proj": 8}},
        {"bias": "all"},
        {"peft_type": "IA3"},
    ],
)
def test_what_llama_cpp_would_ignore_is_refused(extra: dict[str, object]) -> None:
    with pytest.raises(NotSupportedError) as refused:
        settings_for_llama_cpp({**LORA, **extra})
    assert "Merge the adapter" in refused.value.next_step
    json.dumps(refused.value.detail)


def test_the_end_of_a_converter_is_explained() -> None:
    def said(text: str, code: int = 1) -> ServingError:
        return explain(code, text.encode())

    assert isinstance(said("ERROR Model MadeUpForCausalLM is not supported!"), NotSupportedError)
    unknown = "NotImplementedError: BPE pre-tokenizer was not recognized"
    assert isinstance(said(unknown), NotSupportedError)
    assert isinstance(said("RuntimeError: nx-refused: code"), NotTrustedError)
    assert "disk is full" in said("OSError: [Errno 28] No space left on device").detail
    assert "memory" in said("", -9).detail
    other = said("Traceback: C:\\Users\\sample\\secret.txt")
    assert "secret" not in other.detail + other.next_step


def test_a_failed_conversion_leaves_nothing(setup: Setup) -> None:
    setup.wish("Model Sample is not supported!")
    with pytest.raises(NotSupportedError):
        setup.converter.model(setup.source)
    assert list(setup.converter.folder.iterdir()) == []


def test_a_conversion_can_be_cancelled(setup: Setup) -> None:
    setup.wish("hang")
    stop = threading.Event()
    threading.Timer(0.5, stop.set).start()
    started = time.monotonic()
    with pytest.raises(CancelledError):
        setup.converter.model(setup.source, is_cancelled=stop.is_set)
    assert time.monotonic() - started < 20
    assert list(setup.converter.folder.iterdir()) == []


def test_the_disk_is_too_small(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=1000))
    with pytest.raises(ServingError, match="not enough space") as refused:
        setup.converter.model(setup.source)
    assert "1.0 GB" in refused.value.next_step
    assert setup.calls() == []


def test_leftovers_are_removed_at_the_start(setup: Setup) -> None:
    (setup.converter.folder / "work-old").mkdir(parents=True)
    (setup.converter.folder / "nobody-knows-it.gguf").write_bytes(b"GGUF")
    setup.converter.clean_up()
    assert list(setup.converter.folder.iterdir()) == []


def test_nothing_is_left_of_weights_that_were_deleted(setup: Setup, tmp_path: Path) -> None:
    """The registry can delete the files of a version (#197, #170)."""
    make = setup.converter
    local = local_model(tmp_path / "merged", model__safetensors=b"merged weights")
    merged = TrainedModel(**{f.name: getattr(local, f.name) for f in fields(local)})
    kept, gone = adapter(b"kept"), adapter(b"gone")
    of_base, of_kept = make.model(setup.source), make.adapter(kept, setup.source)
    make.let_go(of_kept.path)  # Its server has ended, so it is locked.
    deleted = [make.adapter(gone, setup.source), make.model(merged)]
    deleted.append(make.model(merged, Precision.Q8))
    make.forget({gone.digest, local.files["model.safetensors"], local.files["config.json"]})
    assert of_base.path.exists() and list(of_kept.path.parent.iterdir())
    assert not any(file.path.parent.exists() for file in deleted)
    assert make.known_model(local.weights_digest, Precision.Q8) is None
    # The app was closed in the middle of a deletion.
    make.clean_up(lambda digest: digest != kept.digest)
    assert of_base.path.exists() and not of_kept.path.parent.exists()


def test_weights_of_the_user_are_readable_only_while_a_server_needs_them(setup: Setup) -> None:
    """DSK-12. Two servers can use the same adapter."""
    make, own = setup.converter, adapter()
    base, made = make.model(setup.source), make.adapter(own, setup.source)
    content, folder = made.path.read_bytes(), made.path.parent
    assert make.adapter(own, setup.source) == made
    make.let_go(made.path)
    make.let_go(base.path)
    assert made.path.read_bytes() == content
    make.let_go(made.path)
    assert base.path.exists()  # Everybody can load a base model again.
    (locked,) = folder.iterdir()
    assert locked != made.path and not locked.read_bytes().startswith(b"GGUF")
    before = len(setup.calls())
    assert make.adapter(own, setup.source) == made and made.path.read_bytes() == content
    assert len(setup.calls()) == before


def test_a_locked_file_that_was_changed_is_made_again(setup: Setup) -> None:
    make, own = setup.converter, adapter()
    made = make.adapter(own, setup.source)
    content, folder = made.path.read_bytes(), made.path.parent
    make.let_go(made.path)
    (locked,) = folder.iterdir()
    locked.write_bytes(locked.read_bytes()[:-3])
    before = len(setup.calls())
    assert make.adapter(own, setup.source).path.read_bytes() == content
    assert len(setup.calls()) > before and list(folder.iterdir()) == [made.path]


def test_after_a_power_cut_nothing_stays_readable(setup: Setup) -> None:
    make = setup.converter
    left, used = make.adapter(adapter(b"left"), setup.source), make.adapter(adapter(), setup.source)
    make._readable._users.pop(left.path.parent)  # What a new start of the app knows.
    make.lock_unused()
    assert not left.path.exists() and list(left.path.parent.iterdir())
    assert used.path.exists()


def test_a_file_that_cannot_be_locked_does_not_stay(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(self: object, folder: Path) -> None:
        raise OSError(28, "No space left on device")

    made = setup.converter.adapter(adapter(), setup.source)
    monkeypatch.setattr(FakeWorkspaceFiles, "lock_folder", full)
    setup.converter.let_go(made.path)
    assert not made.path.parent.exists()


def test_a_server_without_a_key_keeps_its_files_as_they_are(setup: Setup) -> None:
    """`security` tells the operator that nothing on this server is encrypted."""

    def missing() -> FakeWorkspaceFiles:
        raise EncryptionMissingError("Made up.")

    setup.converter._readable = Readable(missing)
    made = setup.converter.adapter(adapter(), setup.source)
    setup.converter.let_go(made.path)
    assert setup.converter.adapter(adapter(), setup.source) == made and made.path.exists()


def test_a_locked_key_leaves_only_base_models(setup: Setup) -> None:
    base, own = setup.converter.model(setup.source), adapter()
    made = setup.converter.adapter(own, setup.source)
    setup.converter.forget_trained()
    assert base.path.exists() and not made.path.exists()
    assert setup.converter.adapter(own, setup.source).path.exists()  # The key came back.
