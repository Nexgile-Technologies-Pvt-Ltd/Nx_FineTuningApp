"""Finds out what this computer has. A value that cannot be read stays None."""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from nx_engine.contracts.compute import Gpu, GpuVendor, Machine, OperatingSystem
from nx_engine.modules.compute.system import Answer, Failure, System

MINIMUM_NVIDIA_DRIVER = 580
"""For CUDA 13, which PyTorch 2.16 uses. See docs/decisions/E15.1.md."""
MINIMUM_CAPABILITY = (7, 5)
"""CUDA 13 no longer supports GPUs before Turing, which has capability 7.5."""
MINIMUM_MACOS = 15
"""MLX on PyPI asks for macOS 15 or later."""
APPLE_GPU_SHARE = 2 / 3
"""How much of its memory a Mac gives to the GPU without a change of settings
(proposed, on the careful side)."""

ONLY_NVIDIA_AND_APPLE = "This version trains only on NVIDIA GPUs and on Apple Silicon."

_PCI_VENDORS = {"10de": GpuVendor.NVIDIA, "1002": GpuVendor.AMD, "8086": GpuVendor.INTEL}
_VENDOR_NAMES = {GpuVendor.NVIDIA: "NVIDIA", GpuVendor.AMD: "AMD", GpuVendor.INTEL: "Intel"}
_VIRTUAL_MODELS = (
    "virtual machine",
    "vmware",
    "virtualbox",
    "kvm",
    "qemu",
    "hvm domu",
    "parallels",
    "bochs",
)
_WINDOWS_SMI = (
    r"C:\Windows\System32\nvidia-smi.exe",
    r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe",
)
_LINUX_SMI = ("/usr/bin/nvidia-smi", "/usr/lib/wsl/lib/nvidia-smi")


@dataclass(frozen=True, slots=True)
class Found:
    machine: Machine
    notes: tuple[str, ...] = ()


def detect(system: System, folder: Path) -> Found:
    """Everything at the same time, because a program may be slow to answer."""
    readers: dict[OperatingSystem, Callable[[System], _Basics]] = {
        OperatingSystem.LINUX: _linux,
        OperatingSystem.MACOS: _macos,
        OperatingSystem.WINDOWS: _windows,
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        nvidia_job = pool.submit(_nvidia, system)
        basics_job = pool.submit(readers.get(system.os, lambda _: _Basics()), system)
        nvidia, basics = nvidia_job.result(), basics_job.result()

    disk = system.disk(folder)
    others = [card for card in basics.cards if card.vendor is not GpuVendor.NVIDIA]
    silent = [card for card in basics.cards if card.vendor is GpuVendor.NVIDIA]
    gpus = [*nvidia.gpus]
    if not nvidia.gpus:
        gpus += [replace(card, problem=nvidia.problem, next_step=_DRIVER_STEP) for card in silent]
    gpus += others

    notes = list(basics.notes)
    if silent and not nvidia.gpus:
        notes.append(nvidia.problem)
    memory = basics.memory or (None, None)
    machine = Machine(
        os=system.os,
        os_version=basics.os_version or system.version(),
        architecture=system.architecture(),
        processor=basics.processor,
        cores=system.cores(),
        memory_total_bytes=memory[0],
        memory_free_bytes=memory[1],
        disk_total_bytes=disk[0] if disk else None,
        disk_free_bytes=disk[1] if disk else None,
        is_virtual=basics.is_virtual,
        is_remote_session=basics.is_remote,
        gpus=tuple(gpus),
    )
    return Found(machine, (*notes, *_unknown_values(machine)))


_DRIVER_STEP = (
    f"Install the NVIDIA driver {MINIMUM_NVIDIA_DRIVER} or later from "
    "nvidia.com/drivers, or ask your IT team. Then check again."
)


def _unknown_values(machine: Machine) -> list[str]:
    named = {
        "the processor": machine.processor,
        "the memory": machine.memory_total_bytes,
        "the free memory": machine.memory_free_bytes,
        "the free disk space": machine.disk_free_bytes,
    }
    names = [name for name, value in named.items() if value is None]
    names += [
        f"the memory of {gpu.name}"
        for gpu in machine.gpus
        if gpu.vendor in (GpuVendor.NVIDIA, GpuVendor.APPLE) and gpu.memory_total_bytes is None
    ]
    if not names:
        return []
    why = (
        " This is common in a virtual machine or over remote desktop."
        if (machine.is_virtual or machine.is_remote_session)
        else ""
    )
    return [f"Could not read {_list(names)}, so it is shown as unknown.{why}"]


def _list(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


# --- NVIDIA ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Nvidia:
    gpus: tuple[Gpu, ...] = ()
    problem: str = "The NVIDIA driver is missing."


_FIELDS = ("uuid", "name", "memory.total", "memory.free", "driver_version")


def _nvidia_smi(system: System) -> str | None:
    if found := system.find("nvidia-smi"):
        return found
    known = _WINDOWS_SMI if system.os is OperatingSystem.WINDOWS else _LINUX_SMI
    return next((path for path in known if system.exists(path)), None)


def _ask_nvidia(system: System, program: str, *fields: str) -> Answer:
    return system.run(
        program, f"--query-gpu={','.join(fields)}", "--format=csv,noheader,nounits", timeout=8
    )


def nvidia_use(system: System, gpu_id: str) -> float | None:
    """How much of the last moment the GPU was busy, in percent. That is what the driver calls
    `utilization.gpu`: the share of the time in which at least one program ran on it."""
    program = _nvidia_smi(system)
    if program is None:
        return None
    answer = _ask_nvidia(system, program, "uuid", "utilization.gpu")
    if not answer.ok:
        return None
    for row in csv.reader(answer.output.splitlines(), skipinitialspace=True):
        if len(row) == 2 and row[0].strip() == gpu_id:
            value = _value(row[1])
            return float(value) if value and value.isdigit() else None
    return None


def _nvidia(system: System) -> _Nvidia:
    program = _nvidia_smi(system)
    if program is None:
        return _Nvidia()

    def ask(*fields: str) -> Answer:
        return _ask_nvidia(system, program, *fields)

    fields: tuple[str, ...] = (*_FIELDS, "compute_cap")
    answer = ask(*fields)
    if answer.failure is Failure.FAILED and "not a valid field" in answer.output:
        # Older drivers do not know this field.
        fields = _FIELDS
        answer = ask(*fields)
    if answer.failure is Failure.TIMEOUT:
        return _Nvidia(problem="The NVIDIA driver did not answer in time.")
    if not answer.ok:
        return _Nvidia(problem=_driver_problem(answer.output))
    return _Nvidia(gpus=tuple(_nvidia_gpus(answer.output, fields)))


def _driver_problem(output: str) -> str:
    if "version mismatch" in output:
        return "The NVIDIA driver was updated, and the computer has not restarted since."
    if "couldn't communicate" in output:
        return "The NVIDIA driver is installed but not running."
    return "The NVIDIA driver is installed, but it reports an error."


def _nvidia_gpus(output: str, fields: tuple[str, ...]) -> list[Gpu]:
    gpus: list[Gpu] = []
    for row in csv.reader(output.splitlines(), skipinitialspace=True):
        if len(row) != len(fields):
            continue
        values = {name: _value(cell) for name, cell in zip(fields, row, strict=True)}
        gpu = Gpu(
            id=values["uuid"] or f"nvidia-{len(gpus)}",
            vendor=GpuVendor.NVIDIA,
            name=values["name"] or "NVIDIA GPU",
            memory_total_bytes=_mebibytes(values["memory.total"]),
            memory_free_bytes=_mebibytes(values["memory.free"]),
            driver_version=values["driver_version"],
            compute_capability=values.get("compute_cap"),
        )
        gpus.append(judge_nvidia(gpu))
    return gpus


def judge_nvidia(gpu: Gpu) -> Gpu:
    capability = _numbers(gpu.compute_capability)
    if capability and capability < MINIMUM_CAPABILITY:
        return replace(
            gpu,
            problem=(
                f"This GPU is too old for training. It has compute capability "
                f"{gpu.compute_capability}, and PyTorch needs 7.5 or higher."
            ),
            next_step="Use a computer with an NVIDIA RTX 20 series GPU or newer.",
        )
    driver = _numbers(gpu.driver_version)
    if driver and driver[0] < MINIMUM_NVIDIA_DRIVER:
        return replace(
            gpu,
            problem=(
                f"The NVIDIA driver is too old. It is version {gpu.driver_version}, "
                f"and {MINIMUM_NVIDIA_DRIVER} or later is needed."
            ),
            next_step=_DRIVER_STEP,
        )
    return replace(gpu, can_train=True, can_serve=True)


def _value(cell: str) -> str | None:
    """nvidia-smi writes "[N/A]", "[Not Supported]" and similar for what it cannot say."""
    cell = cell.strip()
    bare = cell.strip("[]").lower()
    unknown = ("n/a", "not supported", "unknown", "unknown error", "insufficient permissions", "")
    return None if bare in unknown else cell


def _mebibytes(value: str | None) -> int | None:
    match = re.match(r"\d+", value or "")
    return int(match.group()) * 1024**2 if match else None


def _numbers(version: str | None) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version or ""))


# --- the rest of the computer ----------------------------------------------


@dataclass(frozen=True, slots=True)
class _Basics:
    os_version: str | None = None
    processor: str | None = None
    memory: tuple[int | None, int | None] | None = None
    is_virtual: bool | None = None
    is_remote: bool | None = None
    cards: tuple[Gpu, ...] = ()
    notes: tuple[str, ...] = ()


def _linux(system: System) -> _Basics:
    processors = system.read("/proc/cpuinfo") or ""
    name = re.search(r"^model name\s*:\s*(.+)$", processors, re.MULTILINE)
    model = " ".join(
        filter(
            None,
            (system.read(f"/sys/class/dmi/id/{f}") for f in ("sys_vendor", "product_name")),
        )
    )
    flags = re.search(r"^flags\s*:.*$", processors, re.MULTILINE)
    is_virtual: bool | None = None
    if _is_virtual_model(model) or (flags and re.search(r"\bhypervisor\b", flags.group())):
        is_virtual = True
    elif model or flags:
        is_virtual = False
    return _Basics(
        processor=name.group(1).strip() if name else None,
        memory=_linux_memory(system),
        is_virtual=is_virtual,
        is_remote=bool(system.variable("SSH_CONNECTION")),
        cards=tuple(_linux_cards(system)),
    )


_LIMITS = (
    # https://docs.kernel.org/admin-guide/cgroup-v2.html
    ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory.stat"),
    # https://docs.kernel.org/admin-guide/cgroup-v1/memory.html
    (
        "/sys/fs/cgroup/memory/memory.limit_in_bytes",
        "/sys/fs/cgroup/memory/memory.usage_in_bytes",
        "/sys/fs/cgroup/memory/memory.stat",
    ),
)
"""The limit of the container that the app runs in, what is used of it, and by what."""


def _linux_memory(system: System) -> tuple[int | None, int | None] | None:
    text = system.read("/proc/meminfo")
    if text is None:
        return None
    values = {m[1]: int(m[2]) * 1024 for m in re.finditer(r"^(\w+):\s+(\d+) kB", text, re.M)}
    total, free = values.get("MemTotal"), values.get("MemAvailable")
    # `/proc/meminfo` shows the whole computer in a container too. Whoever needs more than the limit there is ended.
    for limit_file, used_file, stat_file in _LIMITS:
        limit, used = (system.read(it) or "" for it in (limit_file, used_file))
        if not limit.strip().isdigit():  # no such file, or "max"
            continue
        most = int(limit)
        if total is not None and most >= total:
            continue
        total = most
        if used.strip().isdigit():
            # Files that nobody used for a while are given back at once.
            idle = re.search(
                r"^(?:total_)?inactive_file (\d+)$", system.read(stat_file) or "", re.M
            )
            left = max(most - int(used) + (int(idle[1]) if idle else 0), 0)
            free = left if free is None else min(free, left)
    return total, free


def _linux_cards(system: System) -> list[Gpu]:
    """Display adapters (class 03) and accelerators (class 12) on the PCI bus."""
    cards = []
    for place in system.glob("/sys/bus/pci/devices/*"):
        kind = system.read(f"{place}/class") or ""
        vendor = _PCI_VENDORS.get((system.read(f"{place}/vendor") or "").removeprefix("0x"))
        if vendor is None or not kind.startswith(("0x03", "0x12")):
            continue
        address = place.rsplit("/", 1)[-1]
        device = (system.read(f"{place}/device") or "").removeprefix("0x")
        total = system.read(f"{place}/mem_info_vram_total")
        used = system.read(f"{place}/mem_info_vram_used")
        cards.append(
            _other_card(
                f"pci-{address}",
                vendor,
                _pci_name(system, address, vendor)
                or f"{_VENDOR_NAMES[vendor]} GPU (device {device})",
                total=int(total) if total else None,
                free=int(total) - int(used) if total and used else None,
            )
        )
    return cards


def _pci_name(system: System, address: str, vendor: GpuVendor) -> str | None:
    if system.find("lspci") is None:
        return None
    answer = system.run("lspci", "-mm", "-s", address, timeout=2)
    # 01:00.0 "VGA compatible controller" "NVIDIA Corporation" "AD102 [GeForce RTX 4090]" ...
    parts = re.findall(r'"([^"]*)"', answer.output) if answer.ok else []
    return f"{_VENDOR_NAMES[vendor]} {parts[2]}" if len(parts) > 2 and parts[2] else None


def _other_card(
    card_id: str,
    vendor: GpuVendor,
    name: str,
    *,
    total: int | None = None,
    free: int | None = None,
    driver: str | None = None,
) -> Gpu:
    is_nvidia = vendor is GpuVendor.NVIDIA
    return Gpu(
        id=card_id,
        vendor=vendor,
        name=name,
        memory_total_bytes=total,
        memory_free_bytes=free,
        shares_system_memory=vendor is GpuVendor.INTEL and total is None,
        driver_version=driver,
        problem=None if is_nvidia else ONLY_NVIDIA_AND_APPLE,
        next_step=None if is_nvidia else "You can still chat with a model on the processor.",
    )


def _macos(system: System) -> _Basics:
    def ask(name: str) -> str | None:
        answer = system.run("/usr/sbin/sysctl", "-n", name, timeout=3)
        return answer.output or None if answer.ok else None

    total_text = ask("hw.memsize")
    total = int(total_text) if total_text and total_text.isdigit() else None
    free = _macos_free(system.run("/usr/bin/vm_stat", timeout=3))
    chip = ask("machdep.cpu.brand_string")
    virtual = ask("kern.hv_vmm_present")
    cards: tuple[Gpu, ...] = ()
    notes: tuple[str, ...] = ()
    if system.architecture() == "arm64":
        cards = (_apple_gpu(chip, total, free, system.version()),)
    else:
        notes = ("This Mac has an Intel processor. The app needs Apple Silicon.",)
    return _Basics(
        processor=chip,
        memory=(total, free),
        is_virtual=None if virtual is None else virtual == "1",
        is_remote=bool(system.variable("SSH_CONNECTION")),
        cards=cards,
        notes=notes,
    )


def _macos_free(answer: Answer) -> int | None:
    page = re.search(r"page size of (\d+) bytes", answer.output)
    lines = re.finditer(r"^Pages ([\w ]+):\s+(\d+)\.", answer.output, re.MULTILINE)
    counts = {line[1]: int(line[2]) for line in lines}
    if not answer.ok or page is None or "free" not in counts:
        return None
    # Inactive and speculative pages are given back when a program asks for memory.
    usable = sum(counts.get(name, 0) for name in ("free", "inactive", "speculative"))
    return usable * int(page.group(1))


def _apple_gpu(chip: str | None, total: int | None, free: int | None, version: str | None) -> Gpu:
    limit = int(total * APPLE_GPU_SHARE) if total is not None else None
    gpu = Gpu(
        id="apple-0",
        vendor=GpuVendor.APPLE,
        name=f"{chip or 'Apple Silicon'} GPU",
        memory_total_bytes=limit,
        memory_free_bytes=None if limit is None or free is None else min(limit, free),
        shares_system_memory=True,
        can_serve=True,
    )
    release = _numbers(version)
    if release and release[0] < MINIMUM_MACOS:
        return replace(
            gpu,
            problem=f"macOS {version} is too old for training. Version 15 or later is needed.",
            next_step="Update macOS, then check again.",
        )
    return replace(gpu, can_train=True)


_WINDOWS_QUESTION = (
    "$ErrorActionPreference='SilentlyContinue';"
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    "@{"
    "system=(Get-CimInstance Win32_ComputerSystem|Select-Object Manufacturer,Model);"
    "os=(Get-CimInstance Win32_OperatingSystem|Select-Object Caption,Version);"
    "cards=@(Get-CimInstance Win32_VideoController|"
    "Select-Object Name,PNPDeviceID,DriverVersion)"
    "}|ConvertTo-Json -Depth 4 -Compress"
)


def _windows(system: System) -> _Basics:
    processor = system.windows_registry(
        r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "ProcessorNameString"
    )
    basics = _Basics(
        processor=processor.strip() if processor else None,
        memory=system.windows_memory(),
        is_remote=system.windows_remote(),
    )
    answer = system.run(
        "powershell.exe",
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        _WINDOWS_QUESTION,
        timeout=8,
    )
    try:
        data = json.loads(answer.output) if answer.ok else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        note = "Windows did not list the graphics cards. Only NVIDIA GPUs were checked."
        return replace(basics, notes=(note,))
    maker = data.get("system") or {}
    model = f"{maker.get('Manufacturer') or ''} {maker.get('Model') or ''}".strip()
    release = data.get("os") or {}
    return replace(
        basics,
        os_version=" ".join(filter(None, (release.get("Caption"), release.get("Version")))) or None,
        is_virtual=_is_virtual_model(model) if model else None,
        cards=tuple(_windows_cards(data.get("cards") or [])),
    )


def _windows_cards(entries: list[dict[str, str | None]]) -> list[Gpu]:
    cards = []
    for entry in entries:
        place = entry.get("PNPDeviceID") or ""
        match = re.search(r"VEN_([0-9A-F]{4})", place, re.IGNORECASE)
        vendor = _PCI_VENDORS.get(match.group(1).lower()) if match else None
        if vendor is None:
            continue
        cards.append(
            _other_card(
                place,
                vendor,
                entry.get("Name") or f"{_VENDOR_NAMES[vendor]} GPU",
                driver=entry.get("DriverVersion"),
            )
        )
    return cards


def _is_virtual_model(model: str) -> bool:
    return any(name in model.lower() for name in _VIRTUAL_MODELS)
