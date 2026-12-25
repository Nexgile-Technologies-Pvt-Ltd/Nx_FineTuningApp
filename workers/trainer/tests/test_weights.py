"""Files of weights, compared with what the libraries themselves make of them."""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.mark.parametrize("dtype", ["bfloat16", "float16"])
def test_half_of_the_bits_gives_the_numbers_of_pytorch(
    mini: Path, tmp_path: Path, dtype: str
) -> None:
    import torch
    from nx_trainer.weights import write_in_16_bits
    from safetensors.torch import load_file, save_file

    torch.manual_seed(1)
    # Also ties, numbers that are too small for 16 bits, and the largest ones.
    special = torch.tensor([1 + 2**-8, 1 + 3 * 2**-8, -1e-30, 0.0, -0.0, 6e4, 1e-3])
    before = {
        "many": torch.randn(300, 7) * 0.05,
        "special": special,
        "one": torch.tensor(0.1),
        "counts": torch.arange(5),
    }
    save_file(before, tmp_path / "before", metadata={"format": "pt"})
    write_in_16_bits(tmp_path / "before", tmp_path / "after", dtype)
    after = load_file(tmp_path / "after")
    assert list(after) and set(after) == set(before)
    for name, value in before.items():
        expected = value.to(getattr(torch, dtype)) if value.is_floating_point() else value
        assert after[name].dtype == expected.dtype
        assert after[name].shape == expected.shape
        assert torch.equal(after[name], expected), name
