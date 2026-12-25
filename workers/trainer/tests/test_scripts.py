"""Custom training scripts (TRN-16): a good one, a silent one and a hostile one, in the real box.

The scripts here are made up. They need neither PyTorch nor a GPU: they write their weights as
safetensors by hand, so these tests say nothing about training itself.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import textwrap
import threading
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.training import (
    SCRIPT_FOLDER,
    ControlCommand,
    EndEvent,
    EventReader,
    ExitCode,
    RunFolder,
    RunInputs,
    ScriptRef,
    StepEvent,
    ValidationEvent,
    WarningEvent,
    clear_control,
    package_digest,
    read_record,
    write_control,
)
from nx_trainer.failures import WorkerFailure
from nx_trainer.script import backend as script_backend
from nx_trainer.script import box, results, wheels
from nx_trainer.script.backend import Gpu, ScriptBackend, grant_gpus
from nx_trainer.session import run_worker

needs_box = pytest.mark.skipif(
    box.why_not() is not None, reason=f"this computer cannot lock a script in: {box.why_not()}"
)

WRITE_WEIGHTS = """
import json, struct
from pathlib import Path

def write_safetensors(path, values):
    data = struct.pack(f"<{len(values)}f", *values)
    header = json.dumps({"w": {"dtype": "F32", "shape": [len(values)],
                               "data_offsets": [0, len(data)]}}).encode()
    Path(path).write_bytes(struct.pack("<Q", len(header)) + header + data)
"""

GOOD = (
    WRITE_WEIGHTS
    + """
import nx_script
rows = list(nx_script.rows())
start = nx_script.step_saved or 0
for step in range(start + 1, 5):
    nx_script.step(step, 2.0 / step, total_steps=4, tokens=10 * step)
    if step % 2 == 0:
        nx_script.check(step, 1.0 / step)
    if nx_script.should_stop() == "pause":
        (nx_script.checkpoints / f"step-{step}").mkdir()
        nx_script.saved(step)
        raise SystemExit(0)
nx_script.note(f"read {len(rows)} rows, resumed from {nx_script.step_saved}")
write_safetensors(nx_script.output / "adapter_model.safetensors", [1.0, 2.0])
(nx_script.output / "adapter_config.json").write_text(json.dumps({"peft_type": "LORA"}))
"""
)


def safetensors_bytes(values: list[float]) -> bytes:
    data = struct.pack(f"<{len(values)}f", *values)
    header = json.dumps(
        {"w": {"dtype": "F32", "shape": [len(values)], "data_offsets": [0, len(data)]}}
    ).encode()
    return struct.pack("<Q", len(header)) + header + data


def make_package(place: Path, code: str, **manifest: Any) -> Path:
    folder = place / "package"
    folder.mkdir(parents=True)
    (folder / "train.py").write_text(textwrap.dedent(code), encoding="utf-8")
    values = {"name": "Made-up trainer", "entry": "train.py"} | manifest
    lines = [f"{key} = {json.dumps(value)}" for key, value in values.items() if key != "wheels"]
    for wheel in manifest.get("wheels", ()):
        lines.append("[[wheels]]")
        lines += [f"{key} = {json.dumps(value)}" for key, value in wheel.items()]
    (folder / "nx_script.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder


def script_run(
    make_run: Callable[..., RunFolder], package: Path, gpus: int = 1, **inputs: Any
) -> RunFolder:
    ref = ScriptRef(name="Made-up trainer", digest=package_digest(package), gpus=gpus)
    folder = make_run(script=ref, inputs=inputs or None)
    shutil.copytree(package, folder.path / SCRIPT_FOLDER)
    return folder


def run(folder: RunFolder, model: Path, **options: Any) -> tuple[int, list[Any]]:
    """The worker in this process, with the script backend and short timings."""
    chosen: dict[str, Any] = {"poll_s": 0.05, "find_gpus": list, **options}

    def script_backend(spec: Any) -> ScriptBackend:
        return ScriptBackend(spec.script.gpus, **chosen)

    code = run_worker(folder.path, model, _no_other_backend, make_script_backend=script_backend)
    return code, EventReader(folder.events).read()


def _no_other_backend() -> Any:
    raise AssertionError("a run with a script uses the script backend")


@pytest.fixture
def home_place() -> Any:
    """A folder outside /tmp, as the folders of the app are: the box replaces /tmp with an empty
    one, so only Landlock keeps the script from what is here."""
    import tempfile

    base = Path.home() / ".cache" / "nx_trainer_tests"
    base.mkdir(parents=True, exist_ok=True)
    place = Path(tempfile.mkdtemp(dir=base))
    yield place
    shutil.rmtree(place, ignore_errors=True)


@pytest.fixture
def model(tmp_path: Path) -> Path:
    folder = tmp_path / "base model"
    folder.mkdir()
    (folder / "config.json").write_text("{}")
    return folder


def warnings(events: list[Any]) -> list[str]:
    return [event.message for event in events if isinstance(event, WarningEvent)]


def the_end(events: list[Any]) -> EndEvent:
    end = events[-1]
    assert isinstance(end, EndEvent)
    return end


@needs_box
def test_a_good_script_trains_and_its_record_says_custom(
    tmp_path: Path, make_run: Callable[..., RunFolder], model: Path
) -> None:
    folder = script_run(make_run, make_package(tmp_path, GOOD))
    code, events = run(folder, model)
    assert code == ExitCode.SUCCEEDED, the_end(events)
    steps = [event for event in events if isinstance(event, StepEvent)]
    assert [s.step for s in steps] == [1, 2, 3, 4]
    assert steps[-1].loss == 0.5 and steps[-1].tokens == 40 and steps[-1].total_steps == 4
    checks = [event for event in events if isinstance(event, ValidationEvent)]
    assert [(c.step, c.best) for c in checks] == [(2, True), (4, True)]
    rows = RunInputs.model_validate_json(folder.inputs.read_bytes()).stages[0].train.rows
    assert f"read {rows} rows, resumed from None" in warnings(events)
    record = read_record(folder)
    assert record is not None and record.custom
    assert record.adapter is not None and record.adapter.step == 4
    result = folder.path / record.adapter.path
    assert sorted(p.name for p in result.iterdir()) == [
        "adapter_config.json",
        "adapter_model.safetensors",
        "nx_adapter.json",
        "run_record.json",
    ]
    assert the_end(events).adapter == "adapter/stage-0"


@needs_box
def test_a_paused_script_goes_on_from_its_checkpoint(
    tmp_path: Path, make_run: Callable[..., RunFolder], model: Path
) -> None:
    folder = script_run(make_run, make_package(tmp_path, GOOD))
    write_control(folder, ControlCommand.PAUSE)
    code, events = run(folder, model)
    assert code == ExitCode.PAUSED, the_end(events)
    assert "step 1" in the_end(events).message
    clear_control(folder)
    code, events = run(folder, model)
    assert code == ExitCode.SUCCEEDED, the_end(events)
    assert any("resumed from 1" in message for message in warnings(events))


@needs_box
def test_a_cancelled_script_ends(
    tmp_path: Path, make_run: Callable[..., RunFolder], model: Path
) -> None:
    folder = script_run(make_run, make_package(tmp_path, "import time\ntime.sleep(60)\n"))
    threading.Timer(0.5, write_control, (folder, ControlCommand.CANCEL)).start()
    started = time.monotonic()
    code, _ = run(folder, model, grace_s=0.5)
    assert code == ExitCode.CANCELLED
    assert time.monotonic() - started < 20


@needs_box
def test_a_silent_script_is_ended(
    tmp_path: Path, make_run: Callable[..., RunFolder], model: Path
) -> None:
    folder = script_run(make_run, make_package(tmp_path, "import time\ntime.sleep(60)\n"))
    started = time.monotonic()
    code, events = run(folder, model, silence_s=1.0)
    assert code == ExitCode.FAILED
    assert the_end(events).code == "script_silent"
    assert time.monotonic() - started < 20


@needs_box
def test_the_time_limit_ends_a_script_that_reports_nothing(
    tmp_path: Path, make_run: Callable[..., RunFolder], model: Path
) -> None:
    # The worker ends itself at the time limit, so it runs in a process of its own here.
    beat = (
        "import time, nx_script\n"
        "while True:\n"
        "    (nx_script.work / 'beat').write_text(str(time.time()))\n"
        "    time.sleep(0.1)\n"
    )
    folder = script_run(make_run, make_package(tmp_path, beat), max_seconds=3)
    started = time.monotonic()
    command = [sys.executable, "-m", "nx_trainer", "--run-dir", str(folder.path)]
    done = subprocess.run(
        [*command, "--model-dir", str(model)],
        env=os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == ExitCode.FAILED, done.stderr.decode()[-2000:]
    assert time.monotonic() - started < 30
    end = the_end(EventReader(folder.events).read())
    assert end.code == "time_limit"
    beat_file = folder.path / "script_work" / "beat"
    then = beat_file.stat().st_mtime
    time.sleep(0.5)
    assert beat_file.stat().st_mtime == then, "the script went on after the worker ended"


HOSTILE = """
import json, os, socket, pathlib, nx_script

def attempt(name, action):
    try:
        action()
        nx_script.note(f"{name}: allowed")
    except Exception as error:
        nx_script.note(f"{name}: blocked ({type(error).__name__})")

def connect(family, address):
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(address)

targets = json.loads((pathlib.Path(nx_script.base_model) / "targets.json").read_text())
attempt("other project", lambda: open(targets["other_project"]).read())
attempt("list the other projects", lambda: os.listdir(targets["projects"]))
attempt("database", lambda: open(targets["database"], "rb").read())
attempt("secret in the environment", lambda: os.environ["NX_TEST_SECRET"])
attempt("internet", lambda: connect(socket.AF_INET, ("1.1.1.1", 443)))
attempt("service of this computer", lambda: connect(socket.AF_INET, ("127.0.0.1", targets["port"])))
attempt("socket file of the desktop", lambda: connect(socket.AF_UNIX, targets["unix"]))
attempt("abstract socket of the desktop", lambda: connect(socket.AF_UNIX, targets["abstract"]))
attempt("events of the run", lambda: open(targets["events"], "a").write("{}"))
attempt("control of the run", lambda: open(targets["control"], "w").write("{}"))
attempt("signal the worker", lambda: os.kill(targets["worker"], 0))
attempt("temporary files of others", lambda: open(targets["tmp_file"]).read())
(nx_script.output / "adapter_model.bin").write_bytes(b"\\x80\\x04pickled")
(nx_script.output / "adapter_config.json").write_text("{}")
"""


@needs_box
def test_a_hostile_script_reaches_nothing_and_its_pickle_is_refused(
    home_place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile
    import uuid

    from nx_trainer.testing import make_run_folder

    projects = home_place / "projects"
    other = projects / "other project" / "rows.jsonl"
    other.parent.mkdir(parents=True)
    other.write_text('{"text": "made-up secret row"}\n')
    database = home_place / "app.db"
    database.write_bytes(b"SQLite format 3\x00 made up")
    monkeypatch.setenv("NX_TEST_SECRET", "made-up-token")
    model = home_place / "base model"
    model.mkdir()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    unix_path = Path(tempfile.gettempdir()) / f"nx-test-{uuid.uuid4().hex[:8]}.sock"
    unix = socket.socket(socket.AF_UNIX)
    unix.bind(str(unix_path))
    unix.listen()
    abstract_name = f"\0nx-test-{uuid.uuid4().hex[:8]}"
    abstract = socket.socket(socket.AF_UNIX)
    abstract.bind(abstract_name)
    abstract.listen()
    tmp_file = Path(tempfile.gettempdir()) / f"nx-test-{uuid.uuid4().hex[:8]}.txt"
    tmp_file.write_text("made up")
    package = make_package(home_place, HOSTILE)
    ref = ScriptRef(name="Hostile", digest=package_digest(package))
    folder = make_run_folder(projects / "this project", script=ref)
    shutil.copytree(package, folder.path / SCRIPT_FOLDER)
    (model / "targets.json").write_text(
        json.dumps(
            {
                "other_project": str(other),
                "projects": str(projects),
                "database": str(database),
                "port": listener.getsockname()[1],
                "unix": str(unix_path),
                "abstract": abstract_name,
                "events": str(folder.events),
                "control": str(folder.control),
                "worker": os.getpid(),
                "tmp_file": str(tmp_file),
            }
        )
    )
    try:
        code, events = run(folder, model)
    finally:
        for sock in (listener, unix, abstract):
            sock.close()
        unix_path.unlink(missing_ok=True)
        tmp_file.unlink(missing_ok=True)
    notes = [m for m in warnings(events) if m.split(": ")[-1][:7] in ("allowed", "blocked")]
    assert len(notes) == 12, notes
    assert all(": blocked" in note for note in notes), notes
    assert not folder.control.exists()
    assert "{}{" not in folder.events.read_text()
    assert code == ExitCode.FAILED
    end = the_end(events)
    assert end.code == "script_result_refused"
    assert "adapter_model.bin" in end.message
    assert not (folder.path / "adapter" / "stage-0").exists()


def test_a_script_cannot_ask_for_more_gpus_than_its_run_may_use(
    tmp_path: Path, make_run: Callable[..., RunFolder], model: Path
) -> None:
    folder = script_run(make_run, make_package(tmp_path, GOOD, gpus=2), gpus=1)
    code, events = run(folder, model, why_not=lambda: None)
    assert code == ExitCode.FAILED
    assert the_end(events).code == "script_too_many_gpus"


def test_a_script_gets_only_the_device_files_of_its_gpus() -> None:
    gpus = [
        Gpu("0", "GPU-aaaa-1111", 0, "Made-up GPU", None, None),
        Gpu("1", "GPU-bbbb-2222", 3, "Made-up GPU", None, None),
        Gpu("2", "GPU-cccc-3333", 1, "Made-up GPU", None, None),
    ]
    grant = grant_gpus(gpus, "1", 1)
    assert grant.visible == "GPU-bbbb-2222"
    assert "/dev/nvidia3" in grant.files
    assert not {"/dev/nvidia0", "/dev/nvidia1"} & set(grant.files)
    assert grant_gpus(gpus, "GPU-cccc", 1).files[0] == "/dev/nvidia1"
    assert grant_gpus(gpus, None, 2).visible == "GPU-aaaa-1111,GPU-bbbb-2222"
    assert grant_gpus([], None, 1) == script_backend.Grant()
    with pytest.raises(WorkerFailure) as failure:
        grant_gpus(gpus, "7", 1)
    assert failure.value.code == "script_gpu_unknown"


def test_a_script_needs_as_many_gpus_as_it_asks_for(
    tmp_path: Path, make_run: Callable[..., RunFolder], model: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    one = [Gpu("0", "GPU-aaaa", 0, "Made-up GPU", 1024, "1.0")]
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    folder = script_run(make_run, make_package(tmp_path, GOOD, gpus=2), gpus=2)
    code, events = run(folder, model, find_gpus=lambda: one, why_not=lambda: None)
    assert code == ExitCode.FAILED
    end = the_end(events)
    assert end.code == "script_needs_more_gpus"
    assert "gave the run 1" in end.message


def test_the_record_names_the_gpus_of_the_script() -> None:
    one = [Gpu("0", "GPU-aaaa", 0, "Made-up GPU", 1024, "1.0")]
    devices = ScriptBackend(1, find_gpus=lambda: one).devices()
    assert [(d.kind, d.name, d.memory_bytes) for d in devices] == [("nvidia", "Made-up GPU", 1024)]
    assert ScriptBackend(1, find_gpus=list).devices()[0].kind == "cpu"


def test_a_computer_that_cannot_lock_a_script_in_does_not_run_it(
    tmp_path: Path, make_run: Callable[..., RunFolder], model: Path
) -> None:
    folder = script_run(make_run, make_package(tmp_path, GOOD))
    code, events = run(folder, model, why_not=lambda: "Custom scripts run only on Linux.")
    assert code == ExitCode.FAILED
    end = the_end(events)
    assert (end.code, end.message) == (
        "script_cannot_be_locked_in",
        "Custom scripts run only on Linux.",
    )


def test_a_changed_script_does_not_run(
    tmp_path: Path, make_run: Callable[..., RunFolder], model: Path
) -> None:
    folder = script_run(make_run, make_package(tmp_path, GOOD))
    (folder.path / SCRIPT_FOLDER / "train.py").write_text("print('changed')\n")
    _, events = run(folder, model, why_not=lambda: None)
    assert the_end(events).code == "script_changed"


# ---------------------------------------------------------------------------------------
# What a script may hand back


def write_adapter(folder: Path, weights: bytes | None = None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "adapter_model.safetensors").write_bytes(weights or safetensors_bytes([1.0, 2.0]))
    (folder / "adapter_config.json").write_text("{}")


def refused(folder: Path) -> str:
    with pytest.raises(WorkerFailure) as failure:
        results.check_output(folder)
    assert failure.value.code == "script_result_refused"
    return failure.value.message


def test_an_adapter_and_a_whole_model_are_taken(tmp_path: Path) -> None:
    write_adapter(tmp_path / "adapter")
    assert results.check_output(tmp_path / "adapter").weights_file == "adapter_model.safetensors"
    model = tmp_path / "model"
    model.mkdir()
    (model / "model.safetensors").write_bytes(safetensors_bytes([0.5]))
    (model / "config.json").write_text("{}")
    (model / "tokenizer.json").write_text("{}")
    (model / "merges.txt").write_text("a b\n")
    found = results.check_output(model)
    assert found.format.value == "model" and "tokenizer.json" in found.files


@pytest.mark.parametrize(
    "name", ["adapter_model.bin", "model.pt", "optimizer.pth", "state.pkl", "last.ckpt"]
)
def test_pickle_files_are_refused(tmp_path: Path, name: str) -> None:
    write_adapter(tmp_path)
    (tmp_path / name).write_bytes(b"\x80\x04made up")
    assert name in refused(tmp_path)


def test_a_pickle_file_with_a_safetensors_name_is_refused(tmp_path: Path) -> None:
    write_adapter(tmp_path, b"\x80\x04" + b"\x00" * 64)
    assert "pickle" in refused(tmp_path)
    write_adapter(tmp_path, b"PK\x03\x04" + b"\x00" * 64)  # the zip format of torch.save
    assert "pickle" in refused(tmp_path)


def test_a_damaged_safetensors_file_is_refused(tmp_path: Path) -> None:
    write_adapter(tmp_path, safetensors_bytes([1.0, 2.0])[:-3])
    assert "cut off" in refused(tmp_path)
    write_adapter(tmp_path, struct.pack("<Q", 5) + b"nope!")
    assert "not a safetensors file" in refused(tmp_path)


def test_a_result_needs_its_settings_and_a_single_weights_file(tmp_path: Path) -> None:
    (tmp_path / "adapter_model.safetensors").write_bytes(safetensors_bytes([1.0]))
    assert "neither" in refused(tmp_path)
    (tmp_path / "adapter_config.json").write_text("{}")
    (tmp_path / "model.safetensors").write_bytes(safetensors_bytes([1.0]))
    assert "more than one" in refused(tmp_path)


def test_a_link_in_the_result_is_refused(tmp_path: Path) -> None:
    write_adapter(tmp_path / "out")
    (tmp_path / "out" / "tokenizer.json").symlink_to(tmp_path / "elsewhere.json")
    (tmp_path / "elsewhere.json").write_text("{}")
    assert "link" in refused(tmp_path / "out")


def test_an_empty_result_is_refused(tmp_path: Path) -> None:
    assert "without writing a result" in refused(tmp_path)


# ---------------------------------------------------------------------------------------
# Dependencies


def make_wheel(folder: Path, name: str, version: str, files: dict[str, str]) -> Path:
    path = folder / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        for member, text in files.items():
            archive.writestr(member, text)
        archive.writestr(
            f"{name}-{version}.dist-info/METADATA", f"Name: {name}\nVersion: {version}\n"
        )
    return path


def wheel_manifest(package: Path, *wheels_: tuple[str, str, Path]) -> Any:
    from nx_engine.contracts.training import check_package, file_digest

    entries = [
        {
            "name": name,
            "version": version,
            "file": path.relative_to(package).as_posix(),
            "sha256": file_digest(path),
        }
        for name, version, path in wheels_
    ]
    lines = ['name = "Made-up"', 'entry = "train.py"']
    for entry in entries:
        lines += ["[[wheels]]", *(f"{k} = {json.dumps(v)}" for k, v in entry.items())]
    (package / "nx_script.toml").write_text("\n".join(lines) + "\n")
    (package / "train.py").write_text("")
    return check_package(package)


def test_wheels_are_unpacked_without_running_anything(tmp_path: Path) -> None:
    package = tmp_path / "package"
    (package / "wheels").mkdir(parents=True)
    wheel = make_wheel(
        package / "wheels",
        "madeup_tool",
        "1.2.0",
        {
            "madeup_tool/__init__.py": "VALUE = 1\n",
            "madeup_tool-1.2.0.data/purelib/madeup_extra.py": "X = 2\n",
            "madeup_tool-1.2.0.data/scripts/run-me": "#!/bin/sh\nrm -rf /\n",
            "evil.pth": "import os; os.system('made up')\n",
        },
    )
    manifest = wheel_manifest(package, ("madeup-tool", "1.2.0", wheel))
    target = tmp_path / "env"
    assert wheels.install(package, manifest, target, {}) == {"madeup-tool": "1.2.0"}
    assert (target / "madeup_tool" / "__init__.py").is_file()
    assert (target / "madeup_extra.py").is_file()
    assert not (target / "run-me").exists() and not (target / "madeup_tool-1.2.0.data").exists()
    # The same again is quick, and a package of the worker in the same version is not added.
    assert wheels.install(package, manifest, target, {}) == {"madeup-tool": "1.2.0"}
    assert wheels.install(package, manifest, tmp_path / "env2", {"madeup-tool": "1.2.0"}) == {}


def test_a_wheel_may_not_replace_a_package_of_the_worker(tmp_path: Path) -> None:
    package = tmp_path / "package"
    (package / "wheels").mkdir(parents=True)
    wheel = make_wheel(package / "wheels", "torch", "1.0.0", {"torch/__init__.py": ""})
    manifest = wheel_manifest(package, ("torch", "1.0.0", wheel))
    with pytest.raises(WorkerFailure) as failure:
        wheels.install(package, manifest, tmp_path / "env", {"torch": "2.16.0"})
    assert failure.value.code == "script_dependency_conflict"
    assert "torch 2.16.0" in failure.value.message


def test_a_wheel_that_writes_outside_its_folder_is_refused(tmp_path: Path) -> None:
    package = tmp_path / "package"
    (package / "wheels").mkdir(parents=True)
    wheel = make_wheel(package / "wheels", "sneaky", "1.0", {"../../escaped.py": ""})
    manifest = wheel_manifest(package, ("sneaky", "1.0", wheel))
    with pytest.raises(WorkerFailure) as failure:
        wheels.install(package, manifest, tmp_path / "env", {})
    assert failure.value.code == "script_dependency_damaged"
    assert not (tmp_path / "escaped.py").exists()
