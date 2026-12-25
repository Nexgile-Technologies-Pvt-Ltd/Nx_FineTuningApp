"""What is sent of a version, and what is known of it before."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from nx_engine.contracts.registry import Version
from nx_engine.contracts.serving import NotSupportedError, NotTrustedError
from nx_engine.modules.serving.conversion import AdapterSource, write_adapter
from nx_engine.modules.serving.outside.base import ADAPTER, Facts, PackageFile
from nx_engine.modules.serving.sources import NamedFile, Sources
from nx_engine.modules.serving.tensor_files import open_binary

_SMALL = 64 * 1024 * 1024
_TEMPLATES = ("chat_template.jinja", "chat_template.json")


def facts_of(version: Version, sources: Sources, *, rank: int | None = None) -> Facts:
    """From the small files alone, so this is quick."""
    files = {it.name: it for it in sources.files_of(version)}
    config = _read(files.get("config.json"))
    if config is None:
        raise NotTrustedError("The description of this model cannot be read.")
    names = config.get("architectures")
    if not isinstance(names, list) or not names:
        raise NotSupportedError("The description of this model does not say of which type it is.")
    inner = config.get("text_config")
    longest = (inner if isinstance(inner, dict) else config).get("max_position_embeddings")
    tokenizer = _read(files.get("tokenizer_config.json")) or {}
    kind, written = tokenizer.get("tokenizer_class"), config.get("transformers_version")
    return Facts(
        architecture=str(names[0])[:200],
        config=config,
        is_adapter=version.is_adapter,
        adapter_rank=rank,
        weights_bytes=sum(it.size for it in files.values() if it.name.endswith(".safetensors")),
        context_tokens=longest if isinstance(longest, int) and longest > 0 else None,
        tokenizer_class=str(kind)[:200] if kind else None,
        has_chat_template=bool(tokenizer.get("chat_template"))
        or any(name in files for name in _TEMPLATES),
        written_with=str(written)[:50] if written else None,
    )


def _read(file: NamedFile | None) -> Mapping[str, Any] | None:
    if file is None:
        return None
    with file.open() as stream:
        try:
            found = json.loads(stream.read(_SMALL))
        except ValueError:
            return None
    return found if isinstance(found, dict) else None


@contextmanager
def package(
    version: Version, sources: Sources, adapter: AdapterSource | None, folder: Path
) -> Iterator[Sequence[PackageFile]]:
    """All files with their names there. An adapter gets the form that every server reads, so its
    two files are written first. `adapter` comes from `Sources.find`, which has checked it."""
    files = [
        PackageFile(name=it.name, sha256=it.sha256, size=it.size, open=it.open)
        for it in sources.files_of(version)
    ]
    if adapter is None:
        yield files
        return
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="work-", dir=folder) as work:
        place = Path(work) / ADAPTER
        config = {**adapter.config, "base_model_name_or_path": None}
        write_adapter(adapter, config, place)
        yield [*files, *_written(place)]


def _written(place: Path) -> Iterable[PackageFile]:
    for path in sorted(place.iterdir()):
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        yield PackageFile(
            name=f"{ADAPTER}/{path.name}",
            sha256=digest,
            size=path.stat().st_size,
            open=partial(open_binary, path),
        )
