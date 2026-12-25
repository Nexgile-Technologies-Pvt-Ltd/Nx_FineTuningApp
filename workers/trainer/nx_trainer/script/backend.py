"""Runs a custom script as the training of a run (TRN-16).

The worker stays outside the walls. It prepares the script, starts it in its box, and turns what
the script reports into the usual events. It keeps the rules that a script cannot keep by
itself: the time limit, the silence limit, pause and cancel, the number of GPUs, and that only
safetensors come out.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nx_engine.contracts.training import (
    SCRIPT_FOLDER,
    SCRIPT_WORK,
    AdapterResult,
    ComputeFormat,
    ControlCommand,
    DeviceInfo,
    PhaseName,
    RunSpec,
    StageOutcome,
    StepEvent,
    ValidationEvent,
    check_package,
    file_digest,
    package_digest,
    write_atomic,
)

from nx_trainer import __version__
from nx_trainer.environment import SETTINGS, packages
from nx_trainer.failures import RunPaused, WorkerFailure
from nx_trainer.rows import read_rows
from nx_trainer.script import api, box, child, results, wheels
from nx_trainer.script.child import REFUSED
from nx_trainer.session import OUT_OF_TIME, STAGE_DONE, Result, RunCancelled, Session

ENVIRONMENT = "script_env"
"""In the run folder: the wheels of the package, unpacked."""
WORK = SCRIPT_WORK
SAVED = "script_saved.json"
"""In the run folder, where the script cannot write: its newest checkpoint."""
CONFIG = "script_box.json"
GRACE_S = 120.0
"""How long a script may take to save and end after pause, cancel or `time`."""
TIME_MARGIN_S = 180.0
"""`time` goes to the script this long before the time of the run is up."""
MAX_REPORT_BYTES = 64 * 1024
NVIDIA_FILES = ("/dev/nvidiactl", "/dev/nvidia-uvm", "/dev/nvidia-uvm-tools", "/dev/nvidia-caps")


@dataclass(frozen=True, slots=True)
class Gpu:
    index: str
    uuid: str
    minor: int
    name: str
    memory_bytes: int | None
    driver: str | None


@dataclass(frozen=True, slots=True)
class Grant:
    """The GPUs that the script gets, and the device files that it may open for them. It cannot
    open the files of any other GPU, so it cannot use more than these."""

    gpus: tuple[Gpu, ...] = ()
    present: bool = False
    """This computer has NVIDIA GPUs."""

    @property
    def files(self) -> tuple[str, ...]:
        if not self.gpus:
            return ()
        return (*(f"/dev/nvidia{gpu.minor}" for gpu in self.gpus), *NVIDIA_FILES)

    @property
    def visible(self) -> str | None:
        return ",".join(gpu.uuid for gpu in self.gpus) if self.gpus else None


def nvidia_gpus(run: Callable[..., Any] = subprocess.run) -> list[Gpu]:
    """Every NVIDIA GPU of this computer, from nvidia-smi. The fields are those of
    `nvidia-smi --help-query-gpu`; `minor_number` names the device file /dev/nvidia<minor>."""
    if not Path("/dev/nvidiactl").exists() or shutil.which("nvidia-smi") is None:
        return []
    try:
        done = run(
            [
                "nvidia-smi",
                "--query-gpu=index,uuid,minor_number,name,memory.total,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for line in done.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) != 6 or not parts[2].isdigit():
            continue
        memory = int(parts[4]) * 1024 * 1024 if parts[4].isdigit() else None
        found.append(Gpu(parts[0], parts[1], int(parts[2]), parts[3], memory, parts[5] or None))
    return found


def grant_gpus(gpus: Sequence[Gpu], visible: str | None, wanted: int) -> Grant:
    """The GPUs that the engine gave this run with CUDA_VISIBLE_DEVICES, by index or UUID.
    Without it, the first ones up to `wanted`."""
    if not gpus:
        return Grant()
    if visible is None:
        return Grant(tuple(gpus[:wanted]), True)
    given = []
    for entry in (part.strip() for part in visible.split(",")):
        if not entry:
            continue
        match = [gpu for gpu in gpus if entry == gpu.index or gpu.uuid.startswith(entry)]
        if len(match) != 1:
            raise WorkerFailure(
                "script_gpu_unknown",
                f"The GPU {entry[:40]} that this run should use is not one of this computer.",
                "Start the run again, so that the app chooses its GPUs again.",
            )
        given.append(match[0])
    return Grant(tuple(given), True)


class ScriptBackend:
    """A `Backend` whose training is a custom script."""

    def __init__(
        self,
        gpus: int,
        *,
        python: str = sys.executable,
        silence_s: float | None = None,
        poll_s: float = 0.5,
        grace_s: float = GRACE_S,
        find_gpus: Callable[[], list[Gpu]] = nvidia_gpus,
        why_not: Callable[[], str | None] = box.why_not,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = f"nx_trainer {__version__} (custom script)"
        self._wanted = gpus
        self._python = python
        self._silence_s = silence_s
        self._poll_s = poll_s
        self._grace_s = grace_s
        self._find_gpus = find_gpus
        self._why_not = why_not
        self._clock = clock
        self._grant: Grant | None = None

    @property
    def grant(self) -> Grant:
        if self._grant is None:
            self._grant = grant_gpus(
                self._find_gpus(), os.environ.get("CUDA_VISIBLE_DEVICES"), self._wanted
            )
        return self._grant

    def devices(self) -> tuple[DeviceInfo, ...]:
        # Not with PyTorch: CUDA in this process would take memory on the GPUs of the script.
        if not self.grant.gpus:
            import platform

            return (DeviceInfo(kind="cpu", name=platform.processor() or platform.machine()),)
        return tuple(
            DeviceInfo(kind="nvidia", name=g.name, memory_bytes=g.memory_bytes, driver=g.driver)
            for g in self.grant.gpus
        )

    def choose_format(self, spec: RunSpec) -> tuple[ComputeFormat, str | None]:
        """The script chooses its number format itself. The record keeps what was asked for."""
        return spec.precision.compute, None

    def train(self, session: Session) -> Result:
        spec, folder = session.spec, session.folder
        script = spec.script
        if script is None:  # pragma: no cover - run_worker chooses this backend only for one
            raise WorkerFailure("script_missing", "The run has no script.", "Start it again.")
        reason = self._why_not()
        if reason:
            raise WorkerFailure(
                "script_cannot_be_locked_in",
                reason,
                "Run custom scripts on a Linux computer or GPU server that allows user namespaces.",
            )
        package = folder.path / SCRIPT_FOLDER
        if not package.is_dir() or package_digest(package) != script.digest:
            raise WorkerFailure(
                "script_changed",
                "The script in the run folder is not the one that the run file names.",
                "Start the run again, so that the app puts the script in place again.",
            )
        manifest = check_package(package)
        if manifest.gpus > script.gpus:
            raise WorkerFailure(
                "script_too_many_gpus",
                f"The script asks for {manifest.gpus} GPUs, and this run may use {script.gpus}.",
                "Ask an administrator to allow more GPUs, or lower gpus in nx_script.toml.",
            )
        grant = self.grant
        if grant.present and len(grant.gpus) < manifest.gpus:
            raise WorkerFailure(
                "script_needs_more_gpus",
                f"The script needs {manifest.gpus} GPUs, and this computer gave the run "
                f"{len(grant.gpus)}.",
                "Start the run on a computer or GPU server with more free GPUs.",
            )
        worker_packages = packages()
        added = wheels.install(package, manifest, folder.path / ENVIRONMENT, worker_packages)
        if added:
            session.environment = session.environment.model_copy(
                update={"packages": dict(sorted({**worker_packages, **added}.items()))}
            )
        saved = _read_saved(folder.path)
        work = folder.path / WORK
        if saved is None:
            shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(work / "output", ignore_errors=True)
        for name in (api.REPORTS, api.CONTROL):
            (work / name).unlink(missing_ok=True)
        (work / "checkpoints").mkdir(parents=True, exist_ok=True)
        for stage in session.inputs.stages:
            for file in (stage.train, *([stage.validation] if stage.validation else [])):
                for _ in read_rows(folder.path, file):  # checks that the rows are unchanged
                    break
        session.phase(PhaseName.TRAINING, 0)
        silence_s = self._silence_s or manifest.silence_minutes * 60.0
        run = _Run(self, session, work, saved, silence_s)
        code = run.start(self._config(session, manifest, work, saved, grant), grant)
        return run.finish(code)

    def _config(
        self, session: Session, manifest: Any, work: Path, saved: int | None, grant: Grant
    ) -> Path:
        spec, folder = session.spec, session.folder.path
        model = session.model_dir.resolve()
        data = [folder / stage.train.path for stage in session.inputs.stages]
        validation = [
            str(folder / stage.validation.path) if stage.validation else None
            for stage in session.inputs.stages
        ]
        start = (
            [str(session.folder.resolve(session.inputs.start_adapter))]
            if session.inputs.start_adapter
            else []
        )
        reads = [
            path
            for path in box.python_paths()
            # A library folder that holds this run would open the other runs too.
            if not folder.is_relative_to(path)
        ]
        config = {
            "parent": os.getpid(),
            "script": str(folder / SCRIPT_FOLDER),
            "entry": manifest.entry,
            "environment": str(folder / ENVIRONMENT),
            "walls": {
                "read": [
                    *box.SYSTEM_READ,
                    *reads,
                    str(folder / SCRIPT_FOLDER),
                    str(folder / ENVIRONMENT),
                    str(folder / "data"),
                    str(model),
                    *start,
                ],
                "write": [str(work), *box.EMPTY],
                "devices": [*box.SYSTEM_DEVICES, *grant.files],
            },
            "api": {
                "settings": spec.stages[0].settings.model_dump(mode="json"),
                "base_model": str(model),
                "data": [str(path) for path in data],
                "validation": validation,
                "work": str(work),
                "resume_from": str(work / "checkpoints" / f"step-{saved}") if saved else None,
                "step_saved": saved,
                "seed": spec.seed,
                "gpus": max(1, len(grant.gpus)),
            },
        }
        path = folder / CONFIG
        write_atomic(path, json.dumps(config, indent=2))
        return path

    def environment(self, grant: Grant, work: Path) -> dict[str, str]:
        """Nothing of the worker's own environment, so no key or token reaches the script."""
        python_bin = str(Path(self._python).parent)
        values = {
            **SETTINGS,
            "PATH": os.pathsep.join([python_bin, "/usr/local/bin", "/usr/bin", "/bin"]),
            "HOME": str(work),
            "TMPDIR": "/tmp",  # noqa: S108 - an empty one of the script's own
            "LANG": "C.UTF-8",
            "PYTHONUNBUFFERED": "1",
            "HF_HOME": str(work / "cache"),
            "XDG_CACHE_HOME": str(work / "cache"),
            "TORCH_HOME": str(work / "cache"),
            "CUDA_DEVICE_ORDER": "PCI_BUS_ID",
        }
        if grant.visible:
            values["CUDA_VISIBLE_DEVICES"] = grant.visible
        elif grant.present:
            values["CUDA_VISIBLE_DEVICES"] = ""
        return values


class _Run:
    """One process of the script, from its start to its end."""

    def __init__(
        self,
        backend: ScriptBackend,
        session: Session,
        work: Path,
        saved: int | None,
        silence_s: float,
    ) -> None:
        self.backend = backend
        self.session = session
        self.work = work
        self.saved = saved
        self.silence_s = silence_s
        self.reports = _Reports(work / api.REPORTS)
        self.told: str | None = None
        self.told_at = 0.0
        self.silent = False
        self.refused: str | None = None
        self.lowest: float | None = None
        self.without_improvement = 0
        self.total_steps = 0
        self.tokens = session.tokens
        self.unreadable = 0

    def start(self, config: Path, grant: Grant) -> int:
        backend, clock = self.backend, self.backend._clock
        process = subprocess.Popen(
            [backend._python, "-I", "-c", box.bootstrap(child.__name__, "start"), str(config)],
            env=backend.environment(grant, self.work),
            cwd=self.work,
            stdin=subprocess.DEVNULL,
        )
        last_sign = clock()
        try:
            while process.poll() is None:
                if self._read():
                    last_sign = clock()
                now = clock()
                self._pass_on_commands(now)
                if self.told and now - self.told_at > backend._grace_s:
                    break
                if now - last_sign > self.silence_s:
                    self.silent = True
                    break
                time.sleep(backend._poll_s)
        finally:
            if process.poll() is None:
                process.kill()  # the box ends with it, and all that the script started
            code = process.wait()
        self._read()
        return code

    def _pass_on_commands(self, now: float) -> None:
        command = self.session.command
        told = None
        if command is ControlCommand.CANCEL:
            told = "cancel"
        elif command is ControlCommand.PAUSE:
            told = "pause"
        elif self.session.seconds_left < TIME_MARGIN_S:
            told = "time"
        if told and told != self.told and self.told != "cancel":
            write_atomic(self.work / api.CONTROL, told)
            self.told, self.told_at = told, now

    def _read(self) -> bool:
        """Turns new reports into events. True when there was any."""
        any_report = False
        for report in self.reports.new():
            any_report = True
            if report is None:
                self._unreadable()
                continue
            try:
                self._handle(report)
            except (TypeError, ValueError, KeyError):
                self._unreadable()
        return any_report

    def _unreadable(self) -> None:
        self.unreadable += 1
        if self.unreadable == 1:
            self.session.warn(
                "script_report_unreadable",
                "The script wrote a report that the app cannot read. It was left out.",
                "Report through the functions of nx_script only.",
            )

    def _handle(self, report: dict[str, Any]) -> None:
        session, kind = self.session, report.get("kind")
        settings = session.spec.stages[0].settings
        if kind == "step":
            step = _whole(report["step"], 1)
            loss = _finite(report.get("loss"))
            self.total_steps = max(self.total_steps, step, _whole(report.get("total_steps") or 0))
            if report.get("tokens") is not None:
                self.tokens = _whole(report["tokens"])
            session.step, session.tokens = step, self.tokens
            session.event(
                StepEvent,
                stage=0,
                step=step,
                total_steps=self.total_steps,
                epoch=_finite(report.get("epoch")) or 0.0,
                loss=loss,
                not_finite=("loss",) if loss is None and report.get("not_finite") else (),
                learning_rate=_finite(report.get("learning_rate")) or settings.learning_rate,
                tokens=self.tokens,
            )
        elif kind == "check":
            step = _whole(report["step"], 0)
            loss = _finite(report.get("loss"))
            best = loss is not None and (self.lowest is None or loss < self.lowest)
            if best:
                self.lowest, self.without_improvement = loss, 0
                session.best_step = step
            else:
                self.without_improvement += 1
            session.event(
                ValidationEvent,
                stage=0,
                step=step,
                loss=loss,
                not_finite=("loss",) if loss is None else (),
                best=best,
                checks_without_improvement=self.without_improvement,
            )
        elif kind == "saved":
            step = _whole(report["step"], 1)
            if (self.work / "checkpoints" / f"step-{step}").is_dir():
                self.saved = step
                write_atomic(self.session.folder.path / SAVED, json.dumps({"step": step}))
            else:
                session.warn(
                    "script_checkpoint_missing",
                    f"The script said that it saved step {step}, but its folder is not there.",
                    'Save into nx_script.checkpoints / f"step-{step}" before calling saved.',
                )
        elif kind == "note":
            session.warn("script_note", str(report["message"])[:500])
        elif kind == "refused":
            self.refused = str(report["message"])[:500]
        elif kind != "alive":
            raise ValueError(kind)

    def finish(self, code: int) -> Result:
        session = self.session
        if self.refused or (code == REFUSED and not self.told):
            raise WorkerFailure(
                "script_cannot_be_locked_in",
                self.refused or "The script could not be locked in.",
                "Run custom scripts on a Linux computer or GPU server that allows user namespaces.",
            )
        if self.told == "cancel":
            raise RunCancelled
        if self.told == "pause":
            where = (
                f"It goes on from the checkpoint of step {self.saved}."
                if self.saved
                else "The script saved no checkpoint, so it starts again from the beginning."
            )
            raise RunPaused("pause", f"The run was paused. {where}")
        if self.silent:
            minutes = round(self.silence_s / 60, 1)
            raise WorkerFailure(
                "script_silent",
                f"The script reported nothing for {minutes:g} minutes, so it was ended.",
                "Let the script call nx_script.step or nx_script.alive more often, or raise "
                "silence_minutes in nx_script.toml.",
            )
        out_of_time = self.told == "time"
        if code != 0:
            if out_of_time:
                raise WorkerFailure(
                    OUT_OF_TIME,
                    "The time for this run was up before the script wrote its result.",
                    "Give it more time, or let the script save its result when should_stop() "
                    "says time.",
                )
            raise WorkerFailure(
                "script_failed",
                f"The script ended with exit code {code}.",
                "Look at the log of the run for the error of the script.",
            )
        found = results.check_output(self.work / "output")
        target = session.adapter_folder(0)
        results.copy_output(self.work / "output", found, target)
        spec = session.spec
        adapter = AdapterResult(
            path=session.relative(target),
            digest=file_digest(target / found.weights_file),
            format=found.format,
            base_model=spec.base_model,
            weights_bits=spec.precision.weights_bits,
            stage=0,
            step=session.step,
        )
        if out_of_time:
            session.out_of_time = True
            outcome_code = OUT_OF_TIME
            message = f"The time for this run was up, so the script stopped at step {session.step}."
        else:
            outcome_code, message = "finished", "The custom script is finished."
        session.stage_end(
            StageOutcome(
                stage=0,
                code=outcome_code,
                message=message,
                steps=session.step,
                best_step=session.best_step,
                result_step=session.step,
            )
        )
        write_atomic(target / STAGE_DONE, adapter.model_dump_json(by_alias=True, indent=2) + "\n")
        return Result(outcome_code, message, 0, session.step, session.best_step, adapter)


class _Reports:
    """Reads the lines that the script appended since the last call."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._offset = 0
        self._rest = b""

    def new(self) -> Iterator[dict[str, Any] | None]:
        """None for a line that is not a report."""
        try:
            with self._path.open("rb") as file:
                file.seek(self._offset)
                chunk = file.read(4 * 1024 * 1024)
        except OSError:
            return
        self._offset += len(chunk)
        lines = (self._rest + chunk).split(b"\n")
        self._rest = lines.pop()
        if len(self._rest) > MAX_REPORT_BYTES:
            self._rest = b""
            yield None
        for line in lines:
            if not line.strip():
                continue
            try:
                report = json.loads(line) if len(line) <= MAX_REPORT_BYTES else None
            except ValueError:
                report = None
            yield report if isinstance(report, dict) else None


def _read_saved(folder: Path) -> int | None:
    try:
        step = json.loads((folder / SAVED).read_text(encoding="utf-8"))["step"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(step, int) or not (folder / WORK / "checkpoints" / f"step-{step}").is_dir():
        return None
    return step


def _whole(value: object, least: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        raise ValueError(value)
    return value


def _finite(value: object) -> float | None:
    if value is None or isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if number == number and abs(number) != float("inf") else None
