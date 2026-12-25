"""What a person does with an export on a computer without our app. It needs Python 3.11 or newer and
nothing else, so copy this file and the ZIP file to any computer:

    python other_computer.py unpack export.zip here        unpack it, and compare every digest
    python other_computer.py read here                     read the datasets and the test cases
    python other_computer.py ask here <environment> <answers.json> [more for the server …]

`ask` takes the command from README.md in the export, as a person would copy it, and starts it with
the programs of the environment: the folder where vLLM, or on a Mac MLX-LM, is installed. Then it
asks every open test question at temperature 0 and writes down the answers.

Each command prints one line of JSON at the end. It exits with 1 when something is not right.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

LIST = "export.json"
WAIT = 600
"""Seconds for the start. A large model takes minutes to load, and vLLM compiles things once."""


class NotRight(Exception):
    """The export does not do what it says. The text says where."""


# --- the files ---------------------------------------------------------------


def unpack(archive: Path, folder: Path) -> dict[str, Any]:
    if folder.exists() and any(folder.iterdir()):
        raise NotRight(f"{folder} is not empty.")
    with zipfile.ZipFile(archive) as opened:
        opened.extractall(folder)
    return check(folder)


def check(folder: Path) -> dict[str, Any]:
    """Every file is there, unchanged, and none came along that the list does not name."""
    listed = {it["path"]: it for it in read_json(folder / LIST)["files"]}
    there = {
        file.relative_to(folder).as_posix(): file for file in folder.rglob("*") if file.is_file()
    }
    if missing := listed.keys() - there.keys():
        raise NotRight(f"Not in the folder: {', '.join(sorted(missing))}")
    if more := there.keys() - listed.keys() - {LIST}:
        raise NotRight(f"Not in {LIST}: {', '.join(sorted(more))}")
    changed = [name for name, it in listed.items() if sha256(there[name]) != it["sha256"]]
    if changed:
        raise NotRight(f"Changed on the way: {', '.join(changed)}")
    return {
        "files": len(listed),
        "bytes": sum(it["size_bytes"] for it in listed.values()),
        "names": sorted(listed),
    }


def sha256(file: Path) -> str:
    with file.open("rb") as opened:
        return hashlib.file_digest(opened, "sha256").hexdigest()


def read(folder: Path) -> dict[str, Any]:
    """Datasets are JSON lines and Parquet, test sets are JSON lines. Both files of a dataset hold
    the same rows. Parquet needs pyarrow, which this only uses where it is installed."""
    datasets = {}
    for place in sorted((folder / "datasets").iterdir()):
        rows = {file.stem: read_lines(file) for file in sorted(place.glob("*.jsonl"))}
        in_parquet = {file.stem: read_parquet(file) for file in sorted(place.glob("*.parquet"))}
        for part, found in in_parquet.items():
            if found is not None and found != [questions(row) for row in rows[part]]:
                raise NotRight(f"{part}.parquet and {part}.jsonl of {place.name} differ.")
        datasets[place.name] = {
            "rows": {part: len(found) for part, found in rows.items()},
            "parquet": sorted(part for part, found in in_parquet.items() if found is not None),
        }
    tests = {file.stem: len(cases(file)) for file in sorted((folder / "tests").glob("*.jsonl"))}
    return {"datasets": datasets, "tests": tests}


def read_parquet(file: Path) -> list[Any] | None:
    try:
        import pyarrow.parquet as parquet  # type: ignore[import-untyped]
    except ImportError:
        return None
    return [questions(row) for row in parquet.read_table(file).to_pylist()]


def questions(row: dict[str, Any]) -> list[tuple[str, str]]:
    messages = row["messages"]
    if isinstance(messages, str):
        messages = json.loads(messages)
    return [(message["role"], message["content"]) for message in messages]


def read_json(file: Path) -> Any:
    return json.loads(file.read_text("utf-8"))


def read_lines(file: Path) -> list[dict[str, Any]]:
    # Not `splitlines`: a text may hold other characters that it takes for the end of a line.
    return [json.loads(line) for line in file.read_text("utf-8").split("\n") if line]


def cases(file: Path) -> list[dict[str, Any]]:
    """The first line describes the test set. It goes into each case, for its system prompt."""
    head, *found = read_lines(file)
    return [{**case, "system_prompt": head["system_prompt"]} for case in found]


# --- the model ---------------------------------------------------------------


def ask(folder: Path, environment: Path, result: Path, more: list[str]) -> dict[str, Any]:
    guide = (folder / "README.md").read_text("utf-8")
    command = command_of(guide)
    model = re.search(r'-d \'{"model": "([^"]+)"', guide)
    if model is None:
        raise NotRight("README.md does not say how to ask the model.")
    answers = []
    with served(folder, environment, [*command, *more]) as url:
        for file in sorted((folder / "tests").glob("*.jsonl")):
            for case in cases(file):
                said = answer(url, model[1], messages_of(case))
                answers.append({"id": case["id"], "question": case["question"], "answer": said})
        # The base model alone must not know it, or the answers prove nothing about the adapter.
        # Only vLLM offers both at once. The list of MLX-LM 0.32.2 is empty text on a computer
        # that never downloaded a model from Hugging Face.
        base = [it for it in models(url) if it != model[1]] if command[0] == "vllm" else []
        alone = answer(url, base[0], messages_of(case)) if base else None
    result.write_text(json.dumps(answers, ensure_ascii=False, indent=1), "utf-8")
    return {"command": shlex.join(command), "answers": len(answers), "base_alone": alone}


def command_of(guide: str) -> list[str]:
    found = re.search(r"^```\n((?:vllm serve|mlx_lm\.server) .+)\n```$", guide, re.MULTILINE)
    if found is None:
        raise NotRight("README.md names no command that starts a server.")
    return shlex.split(found[1])


def messages_of(case: dict[str, Any]) -> list[dict[str, str]]:
    if case.get("passages"):
        raise NotRight("This script cannot ask questions with passages yet.")
    system = [{"role": "system", "content": case["system_prompt"]}] if case["system_prompt"] else []
    turns = [{"role": it["role"], "content": it["content"]} for it in case.get("history") or []]
    return [*system, *turns, {"role": "user", "content": case["question"]}]


@contextlib.contextmanager
def served(folder: Path, environment: Path, command: list[str]) -> Iterator[str]:
    """Runs the server in the folder of the export, with nothing of this computer but its programs."""
    programs = environment.absolute() / "bin"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        log = Path(home) / "server.log"
        kept = ("HF_ENDPOINT", "HF_TOKEN", "VLLM_CPU_KVCACHE_SPACE", "CUDA_VISIBLE_DEVICES")
        system = os.pathsep.join([str(programs), "/usr/local/bin", "/usr/bin", "/bin"])
        with log.open("wb") as writes:
            server = subprocess.Popen(
                [
                    *(str(programs / command[0]), *command[1:]),
                    *("--host", "127.0.0.1", "--port", str(port)),
                ],
                cwd=folder,
                env={
                    **{name: os.environ[name] for name in kept if name in os.environ},
                    "PATH": system,
                    "HOME": home,
                    "LANG": "C.UTF-8",
                    "NO_PROXY": "127.0.0.1",
                    "VLLM_NO_USAGE_STATS": "1",
                },
                stdout=writes,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        url = f"http://127.0.0.1:{port}"
        # `# type: ignore` below: mypy on Windows does not know process groups, and this file only
        # runs on Linux and macOS.
        try:
            until = time.monotonic() + WAIT
            while not is_ready(url):
                if server.poll() is not None or time.monotonic() > until:
                    last = log.read_text("utf-8", "replace")[-4000:]
                    raise NotRight(f"The server did not start. The end of its log:\n{last}")
                time.sleep(0.5)
            yield url
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(server.pid, signal.SIGTERM)  # type: ignore[attr-defined]
            with contextlib.suppress(subprocess.TimeoutExpired):
                server.wait(20)
            with contextlib.suppress(ProcessLookupError):
                os.killpg(server.pid, signal.SIGKILL)  # type: ignore[attr-defined]
            shutil.rmtree(home, ignore_errors=True)


def is_ready(url: str) -> bool:
    try:
        with OPENER.open(f"{url}/health", timeout=5):
            return True
    except (urllib.error.URLError, OSError):
        return False


def models(url: str) -> list[str]:
    with OPENER.open(f"{url}/v1/models", timeout=30) as said:
        return [it["id"] for it in json.load(said)["data"]]


def answer(url: str, model: str, messages: list[dict[str, str]]) -> str:
    body = {"model": model, "messages": messages, "temperature": 0, "max_tokens": 200}
    request = urllib.request.Request(
        f"{url}/v1/chat/completions",
        json.dumps(body).encode(),
        {"Content-Type": "application/json"},
    )
    with OPENER.open(request, timeout=300) as said:
        return str(json.load(said)["choices"][0]["message"]["content"] or "")


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
"""The server is on this computer, so no proxy gets to see the questions."""


def main(words: list[str]) -> int:
    match words:
        case ["unpack", archive, folder]:
            said = unpack(Path(archive), Path(folder))
        case ["check", folder]:
            said = check(Path(folder))
        case ["read", folder]:
            said = read(Path(folder))
        case ["ask", folder, environment, result, *more]:
            said = ask(Path(folder), Path(environment), Path(result), more)
        case _:
            print(__doc__)
            return 2
    print(json.dumps(said, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except NotRight as problem:
        print(problem, file=sys.stderr)
        sys.exit(1)
