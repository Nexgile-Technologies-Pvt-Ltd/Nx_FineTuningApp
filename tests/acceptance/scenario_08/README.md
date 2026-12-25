# Scenario 8: the clean exit

A person exports a version with its data, tests and settings, and the model answers on a server that has nothing of our app.

```
uv run python tests/acceptance/run.py 8              # in a browser
uv run python tests/acceptance/run.py 8 --window     # in the desktop window
```

The test trains a tiny model on this computer, so it needs no graphics card. It takes about 6 minutes with everything below. What is not named is "not run", and the result says so.

| Variable | What it names | Without it |
| --- | --- | --- |
| `NX_VLLM` | The environment with vLLM, on Linux: the folder that holds `bin/vllm` | The two tests with vLLM do not run |
| `NX_MLX` | The environment of `workers/mlx` | The test with an adapter from a Mac does not run |
| `NX_PACKS` | A folder that keeps the add-on packs of the app (3 GB) for the next time | The app loads them again, which takes some minutes |

The test with the USB stick needs `mtools` (`apt install mtools`).

## The other server

On a computer with an NVIDIA GPU, follow [the guide of vLLM](https://docs.vllm.ai/en/stable/getting_started/installation/). Without one, this is what the test ran with:

```
uv venv --python 3.12 /somewhere/vllm
VIRTUAL_ENV=/somewhere/vllm uv pip install "vllm==0.35.0" \
  "triton @ https://github.com/triton-lang/triton-cpu/releases/download/v3.8.0/triton-3.8.0+cpu-cp312-abi3-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl" \
  --extra-index-url https://wheels.vllm.ai/0.35.0/cpu --index-strategy first-index --torch-backend cpu
```

And for the adapter of a Mac, in `workers/mlx`:

```
UV_PROJECT_ENVIRONMENT=/somewhere/mlx uv sync --extra cpu     # on a Mac without the extra
```

## By hand, on a real second computer

`other_computer.py` is all that the second computer needs, besides Python 3.11 and vLLM. Copy it there with the ZIP file that the app has saved:

```
python other_computer.py unpack export.zip here              # every digest is compared
python other_computer.py read here                           # the datasets and the test cases
python other_computer.py ask here /somewhere/vllm answers.json
```

`ask` takes the command from `README.md` in the export and asks every open test question. On a computer without a GPU, add `--dtype float32` at its end. The answers of the app are on the page of the test run. Do not copy real test cases into an issue.
