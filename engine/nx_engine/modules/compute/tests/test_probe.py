"""DSK-5: what this computer has, and what it can run."""

from __future__ import annotations

import json
import socket
from collections.abc import Callable
from pathlib import Path

import pytest
from nx_engine.contracts.compute import (
    Ability,
    GpuVendor,
    Method,
    OperatingSystem,
    ProbeReport,
    Verdict,
)
from nx_engine.modules.compute.detect import nvidia_use
from nx_engine.modules.compute.probe import GpuNotFoundError, Probe, for_support
from nx_engine.modules.compute.settings import MemorySettings, Settings
from nx_engine.modules.compute.system import Answer, Failure, System
from nx_engine.modules.compute.tests import sample_systems as samples

GIB = samples.GIB
Maker = Callable[[], System]


def check(system: Maker, settings: Settings | None = None) -> ProbeReport:
    return Probe(settings or MemorySettings(), Path("/sample"), system=system).report()


def find(report: ProbeReport, method: Method, size: str) -> Verdict:
    return next(v for v in report.verdicts if v.method is method and v.model_size == size)


# --- acceptance criteria ---------------------------------------------------


def test_this_computer_is_checked_in_time_and_without_a_network(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("The check opened a connection.")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    report = check(System, None)
    assert report.duration_ms < 10_000
    assert report.machine.memory_total_bytes
    assert report.machine.disk_free_bytes
    assert {v.method for v in report.verdicts} == set(Method)


@pytest.mark.parametrize("system", samples.ALL.values(), ids=samples.ALL.keys())
def test_every_no_says_what_is_missing_and_offers_a_way(system: Maker) -> None:
    for verdict in check(system).verdicts:
        assert verdict.reason
        if verdict.ability is Ability.DOES_NOT_RUN:
            assert verdict.missing
            offers = " ".join(verdict.alternatives)
            assert "GPU server" in offers or "smaller model" in offers


def test_nvidia_on_linux() -> None:
    report = check(samples.linux_nvidia)
    gpu = report.chosen_gpu
    assert gpu is not None
    assert (gpu.vendor, gpu.memory_total_bytes) == (GpuVendor.NVIDIA, 24564 * 1024**2)
    assert (gpu.driver_version, gpu.can_train) == ("590.48.01", True)
    assert len(report.machine.gpus) == 1, "the card on the bus is the same one"
    assert find(report, Method.QLORA_4BIT, "8B").ability is Ability.RUNS
    assert find(report, Method.CHAT, "8B").ability is Ability.RUNS
    large = find(report, Method.LORA, "14B")
    assert large.ability is Ability.DOES_NOT_RUN
    assert large.missing
    assert "more GPU memory" in large.missing
    assert "Load the weights in 4 bits (QLoRA). That fits." in large.alternatives
    assert find(report, Method.LORA, "72B").alternatives[0].startswith("Choose a smaller model: ")


def test_nvidia_on_windows() -> None:
    report = check(samples.windows_nvidia)
    assert report.machine.os_version == "Microsoft Windows 11 Enterprise 10.0.26100"
    assert report.machine.processor == "Sample Processor 9000"
    assert [g.vendor for g in report.machine.gpus] == [GpuVendor.NVIDIA, GpuVendor.INTEL]
    assert report.chosen_gpu is not None
    assert report.chosen_gpu.id == "GPU-bbbb"
    assert report.machine.is_virtual is False


def test_apple_silicon() -> None:
    report = check(samples.mac)
    gpu = report.chosen_gpu
    assert gpu is not None
    assert gpu.name == "Apple M3 Pro GPU"
    assert gpu.shares_system_memory
    assert gpu.memory_total_bytes == 24 * GIB
    assert gpu.memory_free_bytes == 1_050_000 * 16384
    assert find(report, Method.QLORA_4BIT, "4B").ability is Ability.RUNS
    dpo = find(report, Method.DPO, "0.6B")
    assert dpo.ability is Ability.DOES_NOT_RUN
    assert "MLX-LM does not offer it" in dpo.reason


def test_a_laptop_without_a_suitable_gpu_can_still_chat() -> None:
    report = check(samples.windows_laptop)
    chat = find(report, Method.CHAT, "4B")
    assert chat.ability is Ability.RUNS_SLOWLY
    assert "processor" in chat.reason
    training = find(report, Method.QLORA_4BIT, "0.6B")
    assert training.ability is Ability.DOES_NOT_RUN
    assert "only on NVIDIA GPUs and on Apple Silicon" in training.reason
    assert "Send the run to a GPU server." in training.alternatives


# --- corner cases ----------------------------------------------------------


def test_the_strong_gpu_is_chosen_and_the_user_can_change_it() -> None:
    settings = MemorySettings()
    probe = Probe(settings, Path("/sample"), system=samples.two_gpus)
    assert probe.report().chosen_gpu_id == "GPU-strong"
    assert not probe.report().chosen_by_user

    changed = probe.choose("GPU-weak")
    assert (changed.chosen_gpu_id, changed.chosen_by_user) == ("GPU-weak", True)
    assert find(changed, Method.LORA, "14B").ability is Ability.DOES_NOT_RUN
    # The choice is still there after a restart.
    assert check(samples.two_gpus, settings).chosen_gpu_id == "GPU-weak"

    assert probe.choose(None).chosen_gpu_id == "GPU-strong"
    with pytest.raises(GpuNotFoundError):
        probe.choose("GPU-that-is-not-there")


def test_a_missing_driver_is_named() -> None:
    report = check(samples.driver_missing)
    gpu = report.machine.gpus[0]
    assert gpu.name == "NVIDIA AD102 [GeForce RTX 4090]"
    assert gpu.problem == "The NVIDIA driver is missing."
    assert gpu.next_step
    assert "580 or later" in gpu.next_step
    verdict = find(report, Method.LORA, "0.6B")
    assert verdict.missing == "A working NVIDIA driver"
    assert "580 or later" in verdict.alternatives[0]


def test_an_old_driver_is_named_with_the_version_needed() -> None:
    gpu = check(samples.driver_old).machine.gpus[0]
    assert gpu.compute_capability is None
    assert gpu.problem == (
        "The NVIDIA driver is too old. It is version 470.82.01, and 580 or later is needed."
    )


@pytest.mark.parametrize(
    ("message", "problem"),
    [
        (
            "NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver.",
            "installed but not running",
        ),
        (
            "Failed to initialize NVML: Driver/library version mismatch",
            "has not restarted since",
        ),
        ("Something else", "reports an error"),
    ],
)
def test_a_driver_that_does_not_run_is_named(message: str, problem: str) -> None:
    report = check(lambda: samples.driver_not_running(message))
    assert problem in (report.machine.gpus[0].problem or "")
    assert find(report, Method.LORA, "0.6B").ability is Ability.DOES_NOT_RUN


def test_a_gpu_that_pytorch_no_longer_supports() -> None:
    old = "GPU-old, Tesla P100-PCIE-16GB, 16384, 16000, 590.48.01, 6.0"
    report = check(lambda: samples.linux_nvidia(old))
    assert "too old for training" in (report.machine.gpus[0].problem or "")
    assert find(report, Method.LORA, "0.6B").missing == "A newer GPU"


def test_amd_and_intel_cards_get_a_clear_no() -> None:
    for system in (samples.linux_amd, samples.windows_laptop):
        gpu = check(system).machine.gpus[0]
        assert not gpu.can_train
        assert gpu.problem == "This version trains only on NVIDIA GPUs and on Apple Silicon."
    amd = check(samples.linux_amd).machine.gpus[0]
    assert amd.name == "AMD Navi 31 [Radeon RX 7900 XTX]"
    assert (amd.memory_total_bytes, amd.memory_free_bytes) == (24 * GIB, 23 * GIB)


def test_free_and_total_are_shown_when_the_gpu_is_in_use() -> None:
    busy = "GPU-aaaa, NVIDIA GeForce RTX 4090, 24564, 3000, 590.48.01, 8.9"
    report = check(lambda: samples.linux_nvidia(busy))
    verdict = find(report, Method.QLORA_4BIT, "8B")
    assert verdict.ability is Ability.DOES_NOT_RUN
    assert "The GPU has 24.0 GB, and other programs leave only 2.9 GB free." in verdict.reason
    assert verdict.alternatives[0] == "Close programs that use the GPU, then check again."


def test_unknown_values_are_unknown_and_not_zero() -> None:
    report = check(samples.windows_remote_vm)
    machine = report.machine
    assert (machine.is_virtual, machine.is_remote_session) == (True, True)
    assert machine.memory_total_bytes is None
    assert machine.gpus[0].memory_total_bytes is None
    assert find(report, Method.LORA, "0.6B").ability is Ability.UNKNOWN
    assert find(report, Method.CHAT, "0.6B").ability is Ability.UNKNOWN
    note = " ".join(report.notes)
    assert "the memory of NVIDIA A40-12Q" in note
    assert "remote desktop" in note


def test_a_change_is_noticed_at_the_next_check() -> None:
    settings = MemorySettings()
    assert check(samples.two_gpus, settings).changes == ()
    assert check(samples.two_gpus, settings).changes == ()

    probe = Probe(settings, Path("/sample"), system=samples.linux_nvidia)
    settings.put("probe.chosen_gpu", "GPU-weak")
    report = probe.report()
    assert "NVIDIA T400 4GB is no longer there." in report.changes
    assert "NVIDIA GeForce RTX 4090 is new." in report.changes
    assert "The GPU you chose is not there, so the strongest one is used." in report.notes
    assert not report.chosen_by_user

    newer = "GPU-aaaa, NVIDIA GeForce RTX 4090, 24564, 23500, 610.10, 8.9"
    assert check(lambda: samples.linux_nvidia(newer), settings).changes == (
        "The driver of NVIDIA GeForce RTX 4090 changed from 590.48.01 to 610.10.",
    )


def test_check_again_looks_again() -> None:
    systems = iter([samples.linux_nvidia, samples.driver_missing])
    probe = Probe(MemorySettings(), Path("/sample"), system=lambda: next(systems)())
    assert probe.report() is probe.report()
    assert probe.report().chosen_gpu is not None
    again = probe.report(refresh=True)
    assert again.machine.gpus[0].problem == "The NVIDIA driver is missing."


def test_programs_that_never_answer_do_not_hold_up_the_check() -> None:
    def hanging() -> System:
        silent = Answer(failure=Failure.TIMEOUT)
        return samples.SampleSystem(
            OperatingSystem.WINDOWS,
            programs={samples.SMI: silent, "powershell": silent},
            windows_memory=(16 * GIB, 8 * GIB),
        )

    report = check(hanging)
    assert report.machine.memory_total_bytes == 16 * GIB
    assert any("did not list the graphics cards" in note for note in report.notes)
    # The real thing: a program that sleeps is stopped when the time is up.
    system = System(time_limit=0.5)
    program = "ping" if system.os is OperatingSystem.WINDOWS else "sleep"
    assert system.run(program, "30").failure in (Failure.TIMEOUT, Failure.FAILED)
    assert system.seconds_left() < 0.5


def test_an_old_macos_and_an_intel_mac() -> None:
    old = check(lambda: samples.mac(version="14.5"))
    assert "Version 15 or later" in (old.machine.gpus[0].problem or "")
    assert find(old, Method.LORA, "0.6B").missing == "A newer version of macOS"
    intel = check(samples.intel_mac)
    assert intel.machine.gpus == ()
    assert "Intel Macs cannot train" in find(intel, Method.LORA, "0.6B").reason


def test_the_copy_for_support_holds_no_personal_data() -> None:
    report = check(samples.linux_nvidia)
    copy = for_support(report, "1.2.3")
    data = json.loads(copy)
    assert data["chosen_gpu"] == "gpu-1"
    assert data["machine"]["gpus"][0]["name"] == "NVIDIA GeForce RTX 4090"
    assert "GPU-aaaa" not in copy
    assert "/sample" not in copy
    assert len(data["verdicts"]) == len(report.verdicts)


@pytest.mark.parametrize(
    ("system", "percent"),
    [
        (samples.linux_nvidia("GPU-other, 90\nGPU-aaaa, 37"), 37),
        (samples.linux_nvidia("GPU-aaaa, 0"), 0),
        # In a virtual machine, or with a GPU that is split into parts.
        (samples.linux_nvidia("GPU-aaaa, [N/A]"), None),
        (samples.linux_nvidia("GPU-other, 90"), None),
        (samples.driver_not_running("NVIDIA-SMI has failed"), None),
        (samples.driver_missing(), None),
    ],
)
def test_how_busy_a_gpu_is(system: samples.SampleSystem, percent: float | None) -> None:
    assert nvidia_use(system, "GPU-aaaa") == percent


GIB = 1024**3


@pytest.mark.parametrize("place", ["v2", "v1"])
def test_the_limit_of_a_container_counts_and_not_the_whole_computer(place: str) -> None:
    folder = "/sys/fs/cgroup/" + ("" if place == "v2" else "memory/")
    limit, used = ("max", "current") if place == "v2" else ("limit_in_bytes", "usage_in_bytes")
    files = samples.linux_files(total=64, free=48) | {
        f"{folder}memory.{limit}": f"{4 * GIB}\n",
        f"{folder}memory.{used}": f"{3 * GIB}\n",
        f"{folder}memory.stat": f"anon {GIB}\ninactive_file {GIB}\nactive_file {GIB}\n",
    }
    in_a_pod = samples.SampleSystem(OperatingSystem.LINUX, files=files)
    machine = check(lambda: in_a_pod).machine
    assert (machine.memory_total_bytes, machine.memory_free_bytes) == (4 * GIB, 2 * GIB)


@pytest.mark.parametrize("limit", ["max\n", f"{0x7FFFFFFFFFFFF000}\n", ""])
def test_a_container_without_a_limit_may_use_the_whole_computer(limit: str) -> None:
    files = samples.linux_files(total=64, free=48) | {
        "/sys/fs/cgroup/memory.max": limit,
        "/sys/fs/cgroup/memory.current": f"{60 * GIB}\n",
    }
    in_a_pod = samples.SampleSystem(OperatingSystem.LINUX, files=files)
    machine = check(lambda: in_a_pod).machine
    assert (machine.memory_total_bytes, machine.memory_free_bytes) == (64 * GIB, 48 * GIB)
