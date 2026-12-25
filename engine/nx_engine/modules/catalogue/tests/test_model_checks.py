"""What counts as a safe model file, which files are taken, and what a licence text says."""

from __future__ import annotations

import json
import struct
import tomllib
from datetime import date
from pathlib import Path

import pytest

from nx_engine.contracts.catalogue import LicenceClass, ModelGap
from nx_engine.modules.catalogue.installed import load_installed
from nx_engine.modules.catalogue.weights.choice import choose, weight_files
from nx_engine.modules.catalogue.weights.content import check_file
from nx_engine.modules.catalogue.weights.licences import KNOWN, find_licence, read_card, words_of
from nx_engine.modules.catalogue.weights.problems import ModelFilesError, NotSafeError
from nx_engine.modules.catalogue.weights.service import installed_lists
from nx_engine.modules.catalogue.weights.settings import check_settings, gaps, known_types

from .sample_hub import CONFIG, PICKLE, safetensors

TODAY = date(2026, 12, 25)


def file_with(folder: Path, name: str, content: bytes) -> Path:
    path = folder / name
    path.write_bytes(content)
    return path


# --- the type of a file --------------------------------------------------------------------------


def test_a_real_weight_file_passes(tmp_path: Path) -> None:
    path = file_with(tmp_path, "a.safetensors", safetensors({"one": (2, 3), "two": (4,)}))
    header = check_file(path, "a.safetensors")
    assert header is not None
    assert header.names == {"one", "two"}
    assert header.numbers == 10
    assert header.types == {"F32"}


def header_only(header: object, after: bytes = b"") -> bytes:
    raw = header if isinstance(header, bytes) else json.dumps(header).encode()
    return struct.pack("<Q", len(raw)) + raw + after


TWICE = b'{"a":{"dtype":"U8","shape":[1],"data_offsets":[0,1]},"a":{"dtype":"U8","shape":[1],"data_offsets":[0,1]}}'


@pytest.mark.parametrize(
    ("content", "words"),
    [
        (PICKLE, "pickle"),
        (b"PK\x03\x04" + bytes(40), "ZIP archive"),
        (b"GGUF" + bytes(40), "GGUF"),
        (b"\x7fELF" + bytes(40), "a program"),
        (b"MZ" + bytes(40), "a program"),
        (b"<!DOCTYPE html><html>Sign in</html>", "web page"),
        (b"version https://git-lfs.github.com/spec/v1\noid sha256:00\n", "Git LFS pointer"),
        (b"", "too short"),
        (b"\xff" * 16, "does not begin with a header"),
        (header_only(b"[1, 2]"), "does not begin with a header"),
        (header_only(b"{not json}"), "header cannot be read"),
        (header_only(TWICE, b"1"), "header cannot be read"),
        (header_only({"__metadata__": {"a": 1}}), "notes that are not text"),
        (
            header_only({"a": {"dtype": "U8", "shape": [1], "data_offsets": [1, 2]}}, b"12"),
            "gap or an overlap",
        ),
        (
            header_only({"a": {"dtype": "U8", "shape": [9], "data_offsets": [0, 1]}}, b"1"),
            "size that it should have",
        ),
        (
            header_only({"a": {"dtype": "OBJECT", "shape": [1], "data_offsets": [0, 1]}}, b"1"),
            "not described correctly",
        ),
        (
            header_only({"a": {"dtype": "U8", "shape": [1], "data_offsets": [0, 1]}}, b"1 more"),
            "size does not match",
        ),
    ],
)
def test_a_file_that_is_only_named_safetensors_is_refused(
    tmp_path: Path, content: bytes, words: str
) -> None:
    path = file_with(tmp_path, "model.safetensors", content)
    with pytest.raises(NotSafeError) as error:
        check_file(path, "model.safetensors")
    assert "model.safetensors" in error.value.detail
    assert words in error.value.detail


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("tokenizer.json", PICKLE),
        ("tokenizer.model", b"\x80\x03]q\x00."),
        ("tokenizer.model", b"anything"),
        ("chat_template.jinja", b"\xff\xfe\x00"),
        ("LICENSE", b"text\x00with a zero"),
    ],
)
def test_other_files_are_checked_by_content_too(tmp_path: Path, name: str, content: bytes) -> None:
    with pytest.raises(NotSafeError):
        check_file(file_with(tmp_path, name, content), name)


def test_damaged_settings_are_found(tmp_path: Path) -> None:
    with pytest.raises(ModelFilesError, match="not valid JSON"):
        check_file(file_with(tmp_path, "config.json", b"{"), "config.json")


# --- which files are taken --------------------------------------------------------------------------


def test_only_known_files_are_taken() -> None:
    names = [
        ".gitattributes", "1_Pooling/config.json", "LICENSE", "USAGE_POLICY", "README.md",
        "config.json", "custom_code.py", "consolidated.safetensors", "metal/model.bin",
        "model.safetensors", "original/model.safetensors", "pytorch_model.bin", "tokenizer.json",
        "training_args.bin", "optimizer.pt", "Config.json", "../config.json", "onnx/model.onnx",
    ]  # fmt: skip
    taken, left = choose(names, ["model.safetensors"])
    assert set(taken) == {
        "1_Pooling/config.json", "LICENSE", "README.md", "USAGE_POLICY", "config.json",
        "model.safetensors", "tokenizer.json",
    }  # fmt: skip
    reasons = {name: item.reason for item in left for name in item.names}
    assert reasons["pytorch_model.bin"].startswith("Pickle")
    assert reasons["custom_code.py"] == "Program code"
    assert reasons["original/model.safetensors"].startswith("Weights in another form")
    assert ".gitattributes" not in reasons


def test_the_index_names_the_weights() -> None:
    names = ["model-1.safetensors", "model-2.safetensors", "consolidated.safetensors"]
    index = {"weight_map": {"a": "model-1.safetensors", "b": "model-2.safetensors"}}
    assert weight_files(names, index) == ("model-1.safetensors", "model-2.safetensors")
    with pytest.raises(ModelFilesError, match="1 of its 2 weight files"):
        weight_files(names[:1], index)
    with pytest.raises(NotSafeError):
        weight_files(names, {"weight_map": {"a": "../../secret.safetensors"}})
    with pytest.raises(NotSafeError):
        weight_files([*names, "x.bin"], {"weight_map": {"a": "x.bin"}})
    with pytest.raises(ModelFilesError):
        weight_files(names, {"weight_map": {}})


@pytest.mark.parametrize(
    ("names", "words"),
    [
        (["pytorch_model.bin", "config.json"], "only as pickle files"),
        (["adapter_config.json", "adapter_model.safetensors"], "an adapter"),
        (["model-q4.gguf"], "does not offer its weights as safetensors"),
        (["consolidated.safetensors"], "consolidated.safetensors"),
        (["README.md"], "no weights"),
    ],
)
def test_a_repository_without_fitting_weights_says_what_it_has(
    names: list[str], words: str
) -> None:
    with pytest.raises(ModelFilesError) as error:
        weight_files(names, None)
    assert words in error.value.detail


# --- the settings file ---------------------------------------------------------------------------


def test_a_model_with_its_own_code_is_refused() -> None:
    settings = {
        **CONFIG,
        "model_type": "sample_own_type",
        "auto_map": {"AutoModelForCausalLM": "modeling_sample.SampleForCausalLM"},
    }
    with pytest.raises(NotSafeError, match="needs its own program code"):
        check_settings(settings)


def test_extra_code_does_not_matter_when_the_library_knows_the_model() -> None:
    """The training software then uses the code of the library, and `.py` files are never taken."""
    settings = {**CONFIG, "auto_map": {"AutoModelForCausalLM": "modeling_sample.Sample"}}
    assert check_settings(settings).name == "Qwen3ForCausalLM"


@pytest.mark.parametrize(
    "extra",
    [
        {"attn_implementation": "someone/kernel"},
        {"_attn_implementation": "paged|someone/kernel@main:fast"},
        {"text_config": {"attn_implementation": {"": "sdpa", "inner": "someone/kernel"}}},
        {"experts_implementation": "someone/experts"},
    ],
)
def test_settings_that_load_code_from_elsewhere_are_refused(extra: dict[str, object]) -> None:
    with pytest.raises(NotSafeError, match="program code at another place"):
        check_settings({**CONFIG, **extra})


def test_normal_ways_to_compute_are_fine() -> None:
    check_settings({**CONFIG, "attn_implementation": "sdpa"})


def test_an_unknown_kind_of_model_is_refused() -> None:
    with pytest.raises(ModelFilesError, match="does not know this kind"):
        check_settings({**CONFIG, "model_type": "sample_future_type"})
    with pytest.raises(ModelFilesError, match="not named"):
        check_settings({"hidden_size": 8})
    with pytest.raises(ModelFilesError, match="does not write text"):
        check_settings({**CONFIG, "model_type": "clip"})
    with pytest.raises(ModelFilesError, match=r"no usable “config.json”"):
        check_settings({})


def test_numbers_are_read_from_the_text_part() -> None:
    shape = check_settings(
        {
            "model_type": "mistral3",
            "vocab_size": 5,
            "text_config": {
                "max_position_embeddings": 262144,
                "num_hidden_layers": 40,
                "vocab_size": 9,
            },
        }
    )
    assert (shape.context_length, shape.layers, shape.vocabulary_size) == (262144, 40, 9)
    assert shape.hidden_size is None
    assert not shape.experts
    assert check_settings({**CONFIG, "num_local_experts": 8}).experts


def test_the_list_of_types_is_from_the_library_that_the_worker_uses() -> None:
    root = Path(__file__).parents[5]
    worker = tomllib.loads((root / "workers/trainer/pyproject.toml").read_text("utf-8"))
    pinned = [d for d in str(worker).split("'") if d.startswith("transformers==")]
    assert pinned == [f"transformers=={known_types().transformers}"], (
        "Transformers has another version now. Run "
        "`python -m nx_engine.modules.catalogue.model_types <wheel of that version>`."
    )


def test_what_a_model_lacks_for_training() -> None:
    complete = frozenset({"tokenizer.json", "chat_template.jinja"})
    assert gaps(complete, {}) == ()
    assert gaps(frozenset({"tokenizer.json"}), {"chat_template": "{{ x }}"}) == ()
    assert gaps(frozenset({"tokenizer.json"}), {}) == (ModelGap.CHAT_TEMPLATE,)
    assert gaps(frozenset({"vocab.json", "merges.txt", "chat_template.json"}), {}) == ()
    assert gaps(frozenset(), {}) == (ModelGap.TOKENIZER, ModelGap.CHAT_TEMPLATE)


# --- the licence ---------------------------------------------------------------------------------

MIT = (Path(__file__).parent / "licence_texts" / "mit.txt").read_text("utf-8")
APACHE = (Path(__file__).parent / "licence_texts" / "apache-2.0.txt").read_text("utf-8")


def found(
    texts: dict[str, str], card: dict[str, str] | None = None, said: str | None = None
) -> tuple[str | None, LicenceClass | None]:
    answer = find_licence(
        list(texts.items()),
        card or {},
        link="https://example.com/",
        commit="0" * 40,
        read_on=TODAY,
        said=said,
    )
    licence = answer.licence
    return (licence.name, licence.licence_class) if licence else (None, None)


def test_the_unchanged_texts_are_recognised() -> None:
    assert found({"LICENSE": APACHE}) == ("Apache-2.0", LicenceClass.PERMISSIVE)
    assert found({"LICENSE.txt": MIT}, {"license": "mit"}) == ("MIT", LicenceClass.PERMISSIVE)
    wrapped = " ".join(APACHE.split())  # other line breaks
    assert found({"LICENSE": wrapped}) == ("Apache-2.0", LicenceClass.PERMISSIVE)


def test_the_model_card_is_enough_when_there_is_no_text() -> None:
    assert found({}, {"license": "apache-2.0"}) == ("Apache-2.0", LicenceClass.PERMISSIVE)


@pytest.mark.parametrize(
    "text",
    [
        MIT + "\nThe software must not be used by companies with a revenue over 20 million.",
        MIT.replace("without restriction", "without much restriction"),
        "You may use this model for research only.",
        APACHE + "\nAdditional terms: no commercial use.",
    ],
)
def test_a_changed_text_is_a_licence_with_limits(text: str) -> None:
    """Also when the card still names the well-known licence."""
    for card in ({}, {"license": "mit"}, {"license": "apache-2.0"}):
        name, licence_class = found({"LICENSE": text}, card)
        assert name not in ("MIT", "Apache-2.0")
        assert licence_class is LicenceClass.RESTRICTED


def test_a_licence_that_the_app_does_not_know_needs_a_person() -> None:
    card = {"license": "other", "license_name": "sample-community-licence"}
    assert found({}, card) == ("sample-community-licence", LicenceClass.RESTRICTED)
    assert found({}, {"license": "llama3.1"}) == ("llama3.1", LicenceClass.RESTRICTED)
    assert found({}, {}, said="Our own model") == ("Our own model", LicenceClass.RESTRICTED)
    assert found({}, {}) == (None, None)


def test_a_card_and_a_text_that_disagree_do_not_give_a_free_licence() -> None:
    assert found({"LICENSE": MIT}, {"license": "apache-2.0"})[1] is LicenceClass.RESTRICTED


def test_the_head_of_a_model_card_is_read() -> None:
    card = (
        "---\nlicense: 'other'\nlicense_name: sample\ntags:\n- text\n---\n# Title\nlicense: mit\n"
    )
    assert read_card(card) == {"license": "other", "license_name": "sample"}
    assert read_card("# No head\nlicense: mit") == {}


def test_the_known_texts_begin_and_end_as_written() -> None:
    for known, text in zip(KNOWN, (APACHE, MIT), strict=False):
        assert known.begins in words_of(text)
        assert known.ends in words_of(text)


# --- the lists that come with the app --------------------------------------------------------------


def test_every_open_model_of_the_catalogue_has_its_list_of_files() -> None:
    lists = installed_lists()
    entries = {e.id: e for e in load_installed().entries.values() if e.repository}
    assert lists.keys() == entries.keys()
    for model_id, entry in entries.items():
        assert lists[model_id]["commit"] == entry.revision, (
            f"{model_id} has another commit now. Run "
            "`python -m nx_engine.modules.catalogue.file_lists`."
        )
        files = lists[model_id]["files"]
        weights = sum(size for name, (size, _) in files.items() if name.endswith(".safetensors"))
        assert weights == entry.download_bytes.value
        assert all(len(digest) == 64 for _, digest in files.values())
