"""Makes one model of a base model and its adapter. The Python of the add-on pack for training runs it:

    <pack python> -I merge_adapter.py <base folder> <adapter folder> <new folder>

For the path test of #112: the result is a model that can do the work without any tuning here.
"""

# mypy: ignore-errors

import shutil
import sys
from pathlib import Path

import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM


def main(base: Path, adapter: Path, target: Path) -> None:
    model = AutoModelForCausalLM.from_pretrained(base, dtype=torch.float32, use_kernels=False)
    PeftModel.from_pretrained(model, adapter).merge_and_unload().save_pretrained(target)
    for file in base.iterdir():
        if not (target / file.name).exists():
            shutil.copy(file, target)


if __name__ == "__main__":
    main(*(Path(word) for word in sys.argv[1:]))
