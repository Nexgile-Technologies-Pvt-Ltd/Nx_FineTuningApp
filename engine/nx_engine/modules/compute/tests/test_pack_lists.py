"""The lists that come with the app. `test_real_pack.py` installs from them."""

from __future__ import annotations

from pathlib import PurePosixPath

import pytest
from nx_engine.contracts.compute import OperatingSystem, PackKind
from nx_engine.modules.compute.packs.build import DOCUMENT_MODELS
from nx_engine.modules.compute.packs.lists import FOLDER
from nx_engine.modules.compute.packs.manifest import Manifest

LISTS = {
    file.stem: Manifest.model_validate_json(file.read_bytes()) for file in FOLDER.glob("*-*.json")
}
DOCUMENTS = [manifest for manifest in LISTS.values() if manifest.kind is PackKind.DOCUMENTS]


@pytest.mark.parametrize("name", LISTS)
def test_a_list_says_what_it_is_for(name: str) -> None:
    manifest = LISTS[name]
    platform = f"{manifest.platform.os.value}-{manifest.platform.architecture}"
    assert name == f"{manifest.kind.value}-{platform}"
    assert manifest.programs["python"].startswith("python/")


def test_every_system_can_read_documents() -> None:
    assert {manifest.platform.os for manifest in DOCUMENTS} == {
        OperatingSystem.LINUX,
        OperatingSystem.WINDOWS,
        OperatingSystem.MACOS,
    }


@pytest.mark.parametrize("manifest", DOCUMENTS, ids=lambda it: it.platform.os.value)
def test_the_models_for_documents_are_safe_and_from_one_commit(manifest: Manifest) -> None:
    """NFR-10: no pickle, and nothing that can change at its address."""
    files = {
        str(PurePosixPath(part.to, part.name)): part
        for part in manifest.parts
        if part.to.startswith("models/")
    }
    wanted = {f"{model.to}/{name}": model for model in DOCUMENT_MODELS for name in model.files}
    assert set(files) == set(wanted)
    for place, part in files.items():
        assert part.format == "file" and place.endswith((".safetensors", ".json"))
        assert f"/{wanted[place].repository}/resolve/{wanted[place].commit}/" in part.url


@pytest.mark.parametrize("manifest", DOCUMENTS, ids=lambda it: it.platform.os.value)
def test_what_must_not_be_in_the_pack_for_documents(manifest: Manifest) -> None:
    names = {part.name.split("-")[0].lower() for part in manifest.parts if part.format == "wheel"}
    assert {"docling", "rapidocr", "torch", "opencv_python_headless"} <= names
    assert names.isdisjoint({"python_bidi", "onnxruntime", "onnx", "opencv_python", "kernels"})
