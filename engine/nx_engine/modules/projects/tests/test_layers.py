"""Which layers an adapter changed most (VIS-14)."""

from __future__ import annotations

import io
import json
import math
from collections.abc import Iterator, Mapping
from dataclasses import replace
from datetime import date
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue, ModelArchitecture
from nx_engine.contracts.registry import (
    FileRole,
    LoadPermit,
    LoadPurpose,
    Method,
    Registry,
    SignatureInvalidError,
    VersionFile,
)
from nx_engine.core import artifacts, registry
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.projects import CLAIMS_LINE_ID, FRAUD_LINE_ID
from nx_engine.fakes.registry import LIVE_VERSION_ID, ROLLBACK_VERSION_ID, FakeRegistry
from nx_engine.modules.projects.layers.measure import NotMeasurableError, measure, place
from nx_engine.modules.projects.layers.tensors import BadTensorsError, Tensors

from .adapters import (
    SETTINGS,
    STORY,
    STORY_BEFORE,
    STORY_LAYERS,
    STORY_SETTINGS,
    TINY,
    peft,
    peft_name,
    tensor_file,
)
from .support import check_sample, real_with_sample_data


def sizes(tensors: Mapping[str, Any], settings: Mapping[str, Any] = SETTINGS) -> dict[Any, float]:
    change = measure(Tensors(io.BytesIO(tensor_file(tensors))), settings)
    return {(part.layer, part.module): part.size for part in change.parts}


# --- The numbers ----------------------------------------------------------------------------------


def test_the_values_match_a_calculation_by_hand() -> None:
    assert sizes(TINY) == {
        (0, "self_attn.q_proj"): pytest.approx(10),
        (2, "mlp.down_proj"): pytest.approx(15),
        (2, "self_attn.q_proj"): pytest.approx(20),
    }
    change = measure(Tensors(io.BytesIO(tensor_file(TINY))), SETTINGS)
    assert change.total == pytest.approx(math.sqrt(10**2 + 25**2))


@pytest.mark.parametrize("rank", [1, 3, 8])
def test_the_short_way_gives_the_same_as_the_whole_product(rank: int) -> None:
    numbers = np.random.default_rng(rank)
    down, up = numbers.normal(size=(rank, 40)), numbers.normal(size=(24, rank))
    pair = peft({(5, "mlp.up_proj"): (down.tolist(), up.tolist())})
    settings = SETTINGS | {"r": rank, "lora_alpha": 16}
    whole = float(np.linalg.norm(16 / rank * (up @ down)))
    assert sizes(pair, settings)[5, "mlp.up_proj"] == pytest.approx(whole, rel=1e-5)


def test_the_scale_of_the_adapter_counts() -> None:
    rank_4 = {
        peft_name(0, "q", "A"): [[1.0, 0.0]] * 4,
        peft_name(0, "q", "B"): [[1.0, 1.0, 1.0, 1.0]],
    }
    settings = SETTINGS | {"r": 4, "lora_alpha": 8}
    assert sizes(rank_4, settings)[0, "q"] == pytest.approx(4 * 8 / 4)
    assert sizes(rank_4, settings | {"use_rslora": True})[0, "q"] == pytest.approx(4 * 8 / 2)
    own = settings | {"alpha_pattern": {"layers.0.q": 16}}
    assert sizes(rank_4, own)[0, "q"] == pytest.approx(4 * 16 / 4)
    other = settings | {"alpha_pattern": {"ayers.0.q": 16, "^layers.0.q": 16}}
    assert sizes(rank_4, other)[0, "q"] == pytest.approx(4 * 8 / 4), "PEFT matches after a dot"


def test_a_pattern_from_a_file_is_never_run() -> None:
    settings = SETTINGS | {"alpha_pattern": {"(a+)+$": 16}}
    with pytest.raises(NotMeasurableError, match="pattern"):
        sizes(TINY, settings)


def test_an_adapter_of_mlx_has_its_matrices_the_other_way_round() -> None:
    """MLX-LM: `(scale * lora_b.T) @ lora_a.T`."""
    mlx = {
        "model.layers.7.self_attn.q_proj.lora_a": [[3.0], [4.0]],
        "model.layers.7.self_attn.q_proj.lora_b": [[1.0, 0.0, 0.0]],
    }
    settings = {"fine_tune_type": "lora", "lora_parameters": {"rank": 1, "scale": 20.0}}
    assert sizes(mlx, settings) == {(7, "self_attn.q_proj"): pytest.approx(100)}


def test_numbers_with_16_bits_are_read() -> None:
    raw = tensor_file(TINY, kind="BF16")
    change = measure(Tensors(io.BytesIO(raw)), SETTINGS)
    assert change.total == pytest.approx(math.sqrt(725), rel=1e-2)


def test_parts_outside_the_layers_and_parts_that_were_replaced() -> None:
    tensors = TINY | {
        "base_model.model.model.embed_tokens.lora_embedding_A": [[1.0, 0.0, 0.0]],
        "base_model.model.model.embed_tokens.lora_embedding_B": [[2.0], [0.0]],
        "base_model.model.lm_head.weight": [[1.0]],
    }
    change = measure(Tensors(io.BytesIO(tensor_file(tensors))), SETTINGS)
    outside = [part for part in change.parts if part.layer is None]
    assert {part.module: part.size for part in outside} == {"embed_tokens": pytest.approx(4)}
    assert change.not_measured == ("lm_head",)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("base_model.model.model.layers.12.self_attn.q_proj", (12, "self_attn.q_proj")),
        ("base_model.model.transformer.h.3.attn.c_attn", (3, "attn.c_attn")),
        ("model.layers.4.mlp.experts.7.down_proj", (4, "mlp.experts.7.down_proj")),
        ("base_model.model.lm_head", (None, "lm_head")),
    ],
)
def test_the_place_of_a_part(path: str, expected: tuple[int | None, str]) -> None:
    assert place(path) == expected


@pytest.mark.parametrize(
    ("settings", "words"),
    [
        (SETTINGS | {"use_dora": True}, "DoRA"),
        ({"fine_tune_type": "dora"}, "DoRA"),
        (SETTINGS | {"peft_type": "IA3"}, "not a LoRA adapter"),
        ({"peft_type": "LORA"}, "lora_alpha"),
        (SETTINGS | {"lora_alpha": True}, "lora_alpha"),
    ],
)
def test_what_the_file_alone_cannot_say(settings: dict[str, Any], words: str) -> None:
    with pytest.raises(NotMeasurableError, match=words):
        sizes(TINY, settings)


def _head(**changes: Any) -> bytes:
    entry = {"dtype": "F32", "shape": [1], "data_offsets": [0, 4]} | changes
    text = json.dumps({"x": entry}).encode()
    return len(text).to_bytes(8, "little") + text + b"\0\0\0\0"


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\xff" * 8,
        (2).to_bytes(8, "little") + b"{",
        (2).to_bytes(8, "little") + b"[]",
        _head(shape=[2]),
        _head(shape=[-1]),
        _head(data_offsets=[0, 400]),
        _head(data_offsets=[4, 0]),
        _head(dtype=3),
        _head(shape="1"),
    ],
)
def test_a_file_that_is_not_what_it_says(raw: bytes) -> None:
    with pytest.raises(BadTensorsError):
        Tensors(io.BytesIO(raw))


def test_half_a_change_and_a_broken_number() -> None:
    name = peft_name(0, "q", "A")
    with pytest.raises(BadTensorsError, match="one half"):
        sizes({name: [[1.0]]})
    with pytest.raises(BadTensorsError, match="fit together"):
        sizes({name: [[1.0], [1.0]], peft_name(0, "q", "B"): [[1.0]]})
    with pytest.raises(BadTensorsError, match="finite"):
        sizes({name: [[float("nan")]], peft_name(0, "q", "B"): [[1.0]]})


# --- What the route answers -----------------------------------------------------------------------


class SignedRegistry(FakeRegistry):
    """Checks the bytes and the signature, as the real one does."""

    def __init__(self) -> None:
        super().__init__()
        self.unsigned: set[str] = set()
        self.checked: list[tuple[str, LoadPurpose]] = []

    def check_load(
        self, version_id: str, purpose: LoadPurpose, *, base_digest: str | None = None
    ) -> LoadPermit:
        self.checked.append((version_id, purpose))
        if version_id in self.unsigned:
            raise SignatureInvalidError(f"{self.get(version_id).name} is not signed.")
        return super().check_load(version_id, purpose, base_digest=base_digest)

    def put(self, version_id: str, files: Mapping[str, bytes], **changes: Any) -> None:
        roles = {
            "adapter_model.safetensors": FileRole.ADAPTER,
            "adapter_config.json": FileRole.ADAPTER_CONFIG,
            "model.safetensors": FileRole.WEIGHTS,
        }
        made = []
        for name, raw in files.items():
            digest = artifacts.put(io.BytesIO(raw), "sample")
            made.append(
                VersionFile(name=name, digest=digest, size_bytes=len(raw), role=roles[name])
            )
        self.versions[version_id] = replace(
            self.versions[version_id], files=tuple(made), method=Method.SFT_LORA, **changes
        )


def adapter(tensors: Mapping[str, Any], **settings: Any) -> dict[str, bytes]:
    return {
        "adapter_model.safetensors": tensor_file(tensors),
        "adapter_config.json": json.dumps(SETTINGS | settings).encode(),
    }


@pytest.fixture
def versions() -> SignedRegistry:
    return SignedRegistry()


@pytest.fixture
def screen(client: TestClient, versions: SignedRegistry) -> Iterator[TestClient]:
    real_with_sample_data()
    versions.put(LIVE_VERSION_ID, adapter(TINY))
    registry.current().provide(Registry, versions)
    registry.current().provide(Catalogue, FakeCatalogue())
    yield client


def know_a_model(model_id: str, layers: int) -> None:
    shape = ModelArchitecture(
        name="sample",
        layers=layers,
        hidden_size=2,
        attention_heads=1,
        key_value_heads=1,
        intermediate_size=2,
        vocabulary_size=3,
        source_url="https://example.com/config.json",
        read_on=date(2026, 12, 1),
    )
    catalogue = FakeCatalogue()
    catalogue.models[model_id] = replace(make_model(model_id), architecture=shape)
    registry.current().provide(Catalogue, catalogue)


def ask(screen: TestClient, status: int = 200, line: str = CLAIMS_LINE_ID, **query: str) -> Any:
    answer = screen.get(f"/api/v1/projects/lines/{line}/layers", params=query)
    assert answer.status_code == status, answer.text
    return answer.json()


def test_layers_that_the_adapter_does_not_cover_are_not_trained(screen: TestClient) -> None:
    [change] = ask(screen, version_id=LIVE_VERSION_ID)["changes"]
    shown = [(it["layer"], it["size"]) for it in change["layers"][:3]]
    assert shown == [(0, pytest.approx(10)), (1, None), (2, pytest.approx(25))]
    assert [it["module"] for it in change["layers"][2]["modules"]] == [
        "self_attn.q_proj",
        "mlp.down_proj",
    ]
    assert change["total"] == pytest.approx(math.sqrt(725))


def test_the_other_layers_of_the_model_are_there_when_the_catalogue_knows_them(
    screen: TestClient, versions: SignedRegistry
) -> None:
    know_a_model("twelve", layers=12)
    live = versions.versions[LIVE_VERSION_ID]
    versions.versions[LIVE_VERSION_ID] = replace(live, base=replace(live.base, model_id="twelve"))
    [change] = ask(screen, version_id=LIVE_VERSION_ID)["changes"]
    assert len(change["layers"]) == 12
    assert change["layers_known"] is True
    assert {it["size"] for it in change["layers"][3:]} == {None}

    versions.versions[LIVE_VERSION_ID] = replace(live, base=replace(live.base, model_id="gone"))
    [change] = ask(screen, version_id=LIVE_VERSION_ID)["changes"]
    assert (len(change["layers"]), change["layers_known"]) == (3, False)


def test_two_adapters_on_the_same_base_model(screen: TestClient, versions: SignedRegistry) -> None:
    base = versions.get(LIVE_VERSION_ID).base
    versions.put(ROLLBACK_VERSION_ID, adapter(TINY, lora_alpha=4), base=base)
    found = ask(screen, version_id=LIVE_VERSION_ID, against_id=ROLLBACK_VERSION_ID)
    totals = [change["total"] for change in found["changes"]]
    assert totals == [pytest.approx(math.sqrt(725)), pytest.approx(2 * math.sqrt(725))]


def test_two_adapters_on_different_base_models_are_refused(
    screen: TestClient, versions: SignedRegistry
) -> None:
    base = replace(versions.get(LIVE_VERSION_ID).base, digest="b" * 64)
    versions.put(ROLLBACK_VERSION_ID, adapter(TINY), base=base)
    refused = ask(screen, 409, version_id=LIVE_VERSION_ID, against_id=ROLLBACK_VERSION_ID)
    assert refused["code"] == "projects.other_base_model"
    assert versions.checked == [], "nothing was opened"


def test_whole_weights_say_what_the_chart_would_need(
    screen: TestClient, versions: SignedRegistry
) -> None:
    files = {"model.safetensors": tensor_file({"x": [1.0]})}
    versions.put(ROLLBACK_VERSION_ID, files, parent_version_id=LIVE_VERSION_ID)
    [change] = ask(screen, version_id=ROLLBACK_VERSION_ID)["changes"]
    assert "fully tuned" in change["unmeasured"]["reason"]
    assert "merged" in change["unmeasured"]["reason"]
    assert "before the merge" in change["unmeasured"]["needs"]
    assert change["unmeasured"]["parent_version_id"] == LIVE_VERSION_ID
    assert change["layers"] == []
    assert versions.checked == []


def test_dora_says_what_the_chart_would_need(screen: TestClient, versions: SignedRegistry) -> None:
    versions.put(LIVE_VERSION_ID, adapter(TINY, use_dora=True))
    [change] = ask(screen, version_id=LIVE_VERSION_ID)["changes"]
    assert "weights of the base model" in change["unmeasured"]["needs"]


def test_a_damaged_or_unsigned_version_is_not_opened(
    screen: TestClient, versions: SignedRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask(screen, version_id=LIVE_VERSION_ID)  # Also when its numbers are known already.
    opened: list[str] = []
    monkeypatch.setattr(artifacts, "open", opened.append)
    versions.unsigned.add(LIVE_VERSION_ID)
    assert "not signed" in ask(screen, 409, version_id=LIVE_VERSION_ID)["detail"]
    versions.put(LIVE_VERSION_ID, adapter(TINY, lora_alpha=7))  # And when they are not.
    assert "not signed" in ask(screen, 409, version_id=LIVE_VERSION_ID)["detail"]
    versions.unsigned.clear()
    versions.damage(LIVE_VERSION_ID, "A file has changed.")
    assert "damaged" in ask(screen, 409, version_id=LIVE_VERSION_ID)["detail"]
    assert opened == []


def test_every_look_checks_the_version_first(screen: TestClient, versions: SignedRegistry) -> None:
    for _ in range(2):
        ask(screen, version_id=LIVE_VERSION_ID)
    assert versions.checked == [(LIVE_VERSION_ID, LoadPurpose.EVALUATION)] * 2


def test_a_file_with_the_right_digest_that_is_no_adapter(
    screen: TestClient, versions: SignedRegistry
) -> None:
    broken = adapter(TINY) | {"adapter_model.safetensors": b"not a tensor file"}
    versions.put(LIVE_VERSION_ID, broken)
    answer = ask(screen, 422, version_id=LIVE_VERSION_ID)
    assert answer["code"] == "projects.adapter_unreadable"
    versions.put(LIVE_VERSION_ID, adapter(TINY) | {"adapter_config.json": b"[]"})
    assert "settings" in ask(screen, 422, version_id=LIVE_VERSION_ID)["detail"]


def test_without_a_version_it_only_says_what_can_be_chosen(
    screen: TestClient, versions: SignedRegistry
) -> None:
    found = ask(screen)
    assert found["changes"] == []
    assert LIVE_VERSION_ID in {it["version_id"] for it in found["versions"]}
    assert versions.checked == []


def test_a_version_of_another_line_is_not_shown(screen: TestClient) -> None:
    answer = ask(screen, 404, line=FRAUD_LINE_ID, version_id=LIVE_VERSION_ID)
    assert answer["code"] == "projects.version_not_on_line"


def test_the_sample_of_the_screen_is_what_the_engine_answers(
    screen: TestClient, versions: SignedRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(registry.current()), "source", lambda *_: "fake")
    know_a_model("sixteen", layers=STORY_LAYERS)
    base = replace(versions.get(LIVE_VERSION_ID).base, model_id="sixteen")
    versions.put(LIVE_VERSION_ID, adapter(STORY, **STORY_SETTINGS), base=base)
    versions.put(ROLLBACK_VERSION_ID, adapter(STORY_BEFORE, **STORY_SETTINGS), base=base)
    found = ask(screen, version_id=LIVE_VERSION_ID, against_id=ROLLBACK_VERSION_ID)
    check_sample("layer-changes", found)
