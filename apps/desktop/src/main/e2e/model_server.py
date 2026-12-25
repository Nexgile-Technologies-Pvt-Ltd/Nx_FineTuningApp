"""A model server of a company for a test: `python model_server.py`. The model is made up, and its weights are zeros.

It prints one line with its port and the size of the weights, and stops when its standard input ends.
"""

from __future__ import annotations

import json
import sys

from nx_engine.modules.catalogue.tests.sample_hub import SampleHub, safetensors, sample_model

LARGE = 10_000_000
"""So many numbers, of four bytes each."""


def main() -> None:
    hub = SampleHub()
    tensors: dict[str, tuple[int, ...]] = {"embed": (64, 8), "head": (64, 8), "sample": (LARGE,)}
    weights = safetensors(tensors)
    hub.publish("sample/tiny", {**sample_model(), "model.safetensors": weights})
    sys.stdout.write(json.dumps({"port": hub.port, "size": len(weights)}) + "\n")
    sys.stdout.flush()
    sys.stdin.read()
    hub.close()


if __name__ == "__main__":
    main()
