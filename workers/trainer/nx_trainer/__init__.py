"""Training worker for NVIDIA GPUs and the CPU, built on TRL and PEFT.

Start it with a run folder that the engine prepared:

    python -I -m nx_trainer --run-dir <run folder> --model-dir <base model folder>

Modules without `torch` in their name import neither PyTorch nor MLX, and the worker for
Apple Silicon in `workers/mlx/` uses them too.
"""

__version__ = "0.1.0"
