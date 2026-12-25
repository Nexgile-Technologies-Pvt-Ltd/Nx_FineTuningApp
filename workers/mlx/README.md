# The training worker for Apple Silicon

A separate program that trains one run on the GPU of a Mac and ends. It reads the same run folder and writes the same events as [the worker for NVIDIA GPUs](../trainer/README.md), so the rest of the app does not notice the difference.

```
uv sync --extra cpu     # on Linux, for the tests. On a Mac leave out the extra
uv run python -m nx_mlx --run-dir <run folder> --model-dir <base model folder>
uv run pytest
```

| File | What it does |
| --- | --- |
| `mlx_backend.py` | Loads the model, makes the steps, and watches the memory |
| `adapter.py` | Adds, writes and reads an adapter in the format of MLX-LM |
| `plan.py` | Which rows go into which step, and the learning rate of each step |
| `mac.py` | Asks macOS how full the memory is |

Everything else comes from `workers/trainer/nx_trainer/`.

It trains LoRA adapters on weights in 16, 8 and 4 bits. It does not do preference tuning (DPO), because MLX-LM does not have it. The launch screen says so before the start.

The tests train a random model with two tiny layers on the processor of any Linux computer or Mac. They prove that the path works, and say nothing about the GPU of a Mac, about quality or about speed.
