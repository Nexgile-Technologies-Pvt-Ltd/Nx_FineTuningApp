# The training worker for NVIDIA GPUs

A separate program that trains one run and ends. It reads the run folder that the engine prepared, writes events, and never touches the database. The run file, the events and the exit codes are explained in [the guide of the training module](../../engine/nx_engine/modules/training/README.md).

```
uv sync --extra cpu
uv run python -m nx_trainer --run-dir <run folder> --model-dir <base model folder>
uv run pytest
```

Use `--extra cuda` for a real run on Windows or Linux. The training pack is built from this lockfile with that extra.

| File | What it does |
| --- | --- |
| `session.py` | One run from start to end: phases, events, the run record, the exit code |
| `rows.py` | Turns rows into tokens, and marks which ones count in the loss |
| `checkpoints.py` | Seals, checks and removes checkpoints |
| `stopping.py` | Remembers the best checkpoint, and says when to stop |
| `pace.py` | Speed and time left |
| `failures.py` | Failures with a cause and a next step |
| `environment.py` | Versions, and the settings that keep the libraries offline |
| `stage.py` | One stage: its rows, when to check, save and stop, its events and its result |
| `torch_backend.py` | The only file that uses PyTorch, PEFT and TRL |

The worker for Apple Silicon, in `workers/mlx/`, uses all of these except the last one.

The tests train a random model with two tiny layers on the processor. They prove that the path works, and say nothing about quality or speed.
