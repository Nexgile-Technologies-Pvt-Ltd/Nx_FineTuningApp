"""The engine of scenario 8: `python engine.py`. `../support/own-engine.ts` starts it.

It is the real app, with the real add-on packs for training and for the model server. Only the Mac of
the last order is played. It prints one line with its address. Then it follows the orders on its
standard input, answers each with one line, and stops when the input ends. An order is a list in
JSON:

    ["model", folder, seed]       Make a tiny base model, see `make_model.py`.
    ["hub", folder, name, file]   Offer the model of a folder as Hugging Face does, and write the
                                  address into the file. Nothing there names a licence.
    ["mac", version, base]        Train the same run again with `workers/mlx`, which trains on Macs,
                                  and register the adapter as a run on a Mac would. `NX_MLX` names
                                  the environment of that worker.

`NX_PACKS` may name a folder that keeps the add-on packs for the next time.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import uvicorn
from nx_engine.contracts.compute import Compute, PackKind
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import NewVersion, Registry, VersionFile
from nx_engine.contracts.security import Security
from nx_engine.core import artifacts, registry
from nx_engine.core.api import create_app
from nx_engine.core.ids import new_id
from nx_engine.core.settings import Settings
from nx_engine.modules.catalogue.tests.sample_hub import SampleHub, names_of
from nx_engine.modules.registry.runs import file_role

PARTS = frozenset({"datasets", "evaluation", "training", "serving"})
TOKEN = "sample-token"
ROOT = Path(__file__).resolve().parents[3]


@contextmanager
def running(data: Path) -> Iterator[str]:
    os.environ["NX_TEST_SECRET_STORE"] = f"file:{data / 'test-secrets.json'}"
    app = create_app(
        Settings(data_dir=data, token=TOKEN, allow_fakes=True, enable_modules=PARTS),
    )
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
    thread = threading.Thread(target=server.run, args=([listener],), daemon=True)
    thread.start()
    try:
        until = time.monotonic() + 60
        while not server.started:
            assert thread.is_alive() and time.monotonic() < until, "the engine did not start"
            time.sleep(0.05)
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(30)


@dataclass
class Orders:
    hub: SampleHub
    data: Path

    def follow(self, order: list[str]) -> None:
        match order:
            case ["model", folder, seed]:
                self.make_model(Path(folder), int(seed))
            case ["hub", folder, name, answer]:
                self.offer(Path(folder), name, Path(answer))
            case ["mac", version_id, base]:
                self.from_a_mac(version_id, Path(base))
            case _:
                raise ValueError(f"Nobody knows the order {order}.")

    def offer(self, folder: Path, name: str, answer: Path) -> None:
        files = {it: (folder / it).read_bytes() for it in names_of(folder) if it != "LICENSE"}
        commit = self.hub.publish(name, files)
        answer.write_text(json.dumps({"url": self.hub.url, "commit": commit}), "utf-8")

    def make_model(self, folder: Path, seed: int) -> None:
        pack = registry.get(Compute).require_pack(PackKind.MODEL_SERVER)
        maker = Path(__file__).with_name("make_model.py")
        run(pack.programs["python"], "-I", maker, folder, seed)

    def from_a_mac(self, version_id: str, base: Path) -> None:
        versions = registry.get(Registry)
        made = versions.get(version_id)
        (there,) = self.data.glob(f"workspaces/*/runs/{made.run_id}")
        with tempfile.TemporaryDirectory() as folder:
            here = Path(folder)
            for name in ("run.yaml", "inputs.json"):
                shutil.copy(there / name, here)
            shutil.copytree(there / "data", here / "data")
            # The app encrypts the rows of a run that has ended, with the key of its project (DSK-12).
            project_id = registry.get(Projects).get_line(made.line_id).project_id
            registry.get(Security).files.for_project(project_id).unlock_folder(here / "data")
            python = Path(os.environ["NX_MLX"]) / "bin" / "python"
            # The code of this checkout, and not the copy that was installed with the environment.
            code = os.pathsep.join(
                str(ROOT / it) for it in ("workers/mlx", "workers/trainer", "engine")
            )
            words = ("-m", "nx_mlx", "--run-dir", here, "--model-dir", base)
            run(python, *words, tells=here / "events.jsonl", PYTHONPATH=code)
            *_, adapter = sorted((here / "adapter").iterdir())
            files = [
                VersionFile(
                    name=file.name,
                    digest=artifacts.put_file(file, "training"),
                    size_bytes=file.stat().st_size,
                    role=file_role(file.name),
                )
                for file in (adapter / "adapters.safetensors", adapter / "adapter_config.json")
            ]
        versions.register(
            NewVersion(
                line_id=made.line_id,
                run_id=new_id(),
                base=made.base,
                method=made.method,
                datasets=made.datasets,
                files=files,
                owner_name=made.owner_name,
                settings={**made.settings, "adapter_format": "mlx"},
                precision=made.precision,
            )
        )


def run(*command: object, tells: Path | None = None, **more: str) -> None:
    """`tells` is a file in which the command says why it failed, besides what it prints."""
    done = subprocess.run(
        [str(word) for word in command],
        env={**os.environ, **more},
        capture_output=True,
        text=True,
        timeout=280,
    )
    if done.returncode != 0:
        said = tells.read_text("utf-8")[-2000:] if tells and tells.exists() else ""
        raise RuntimeError(
            f"{command[0]} failed:\n{done.stdout[-2000:]}\n{done.stderr[-2000:]}\n{said}"
        )


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="nx é ", ignore_cleanup_errors=True) as folder:
        data = Path(folder)
        if packs := os.environ.get("NX_PACKS"):
            Path(packs).mkdir(parents=True, exist_ok=True)
            (data / "packs").symlink_to(packs, target_is_directory=True)
        hub = SampleHub()
        with running(data) as url:
            print(json.dumps({"url": url, "token": TOKEN}), flush=True)
            for line in sys.stdin:
                Orders(hub, data).follow(json.loads(line))
                print("done", flush=True)
        hub.close()


if __name__ == "__main__":
    main()
