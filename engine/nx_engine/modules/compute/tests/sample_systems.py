"""Stand-ins for different computers.

Made up. The texts are written by hand in the format that nvidia-smi, sysctl,
vm_stat, lspci, PowerShell and /proc print. They were not recorded on real
computers, and the names of products are only there to make them easy to read.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from pathlib import Path

from nx_engine.contracts.compute import OperatingSystem
from nx_engine.modules.compute.system import Answer, Failure, System

GIB = 1024**3


class SampleSystem(System):
    def __init__(
        self,
        os: OperatingSystem,
        *,
        programs: Mapping[str, Answer | str] | None = None,
        files: Mapping[str, str] | None = None,
        variables: Mapping[str, str] | None = None,
        version: str | None = "1.0",
        architecture: str | None = "x86_64",
        disk: tuple[int, int] | None = (1000 * GIB, 400 * GIB),
        windows_memory: tuple[int, int] | None = None,
        remote: bool = False,
        slow: float = 0.0,
    ) -> None:
        super().__init__()
        self.sample_os = os
        self.programs = dict(programs or {})
        self.files = dict(files or {})
        self.variables = dict(variables or {})
        self.sample_version = version
        self.sample_architecture = architecture
        self.sample_disk = disk
        self.sample_memory = windows_memory
        self.sample_remote = remote
        self.slow = slow
        self.asked: list[tuple[str, ...]] = []

    @property
    def os(self) -> OperatingSystem:
        return self.sample_os

    def run(self, program: str, *arguments: str, timeout: float = 5.0) -> Answer:
        self.asked.append((program, *arguments))
        time.sleep(self.slow)
        name = program.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".exe")
        line = " ".join((name, *arguments))
        for start, answer in self.programs.items():
            if line.startswith(start):
                return answer if isinstance(answer, Answer) else Answer(answer.strip())
        return Answer(failure=Failure.MISSING)

    def find(self, program: str) -> str | None:
        known = any(name.split()[0] == program for name in self.programs)
        return f"/usr/bin/{program}" if known else None

    def exists(self, path: str) -> bool:
        return False

    def read(self, path: str) -> str | None:
        found = self.files.get(path)
        return None if found is None else found.strip()

    def glob(self, pattern: str) -> list[str]:
        start = pattern.rstrip("*")
        inside = [path.removeprefix(start) for path in self.files if path.startswith(start)]
        return sorted({start + path.split("/")[0] for path in inside})

    def variable(self, name: str) -> str | None:
        return self.variables.get(name)

    def version(self) -> str | None:
        return self.sample_version

    def architecture(self) -> str | None:
        return self.sample_architecture

    def cores(self) -> int | None:
        return 8

    def disk(self, folder: Path) -> tuple[int, int] | None:
        return self.sample_disk

    def windows_memory(self) -> tuple[int, int] | None:
        return self.sample_memory

    def windows_remote(self) -> bool | None:
        return self.sample_remote

    def windows_registry(self, key: str, value: str) -> str | None:
        return "Sample Processor 9000   " if self.sample_os is OperatingSystem.WINDOWS else None


def _pci(address: str, vendor: str, device: str, kind: str = "0x030000") -> dict[str, str]:
    place = f"/sys/bus/pci/devices/{address}"
    return {
        f"{place}/class": kind,
        f"{place}/vendor": f"0x{vendor}",
        f"{place}/device": f"0x{device}",
    }


def linux_files(*, total: int = 64, free: int = 48, flags: str = "fpu sse avx2") -> dict[str, str]:
    return {
        "/proc/cpuinfo": f"processor : 0\nmodel name : Sample Processor\nflags : {flags}\n",
        "/proc/meminfo": (
            f"MemTotal:       {total * 1024**2} kB\n"
            "MemFree:         1000000 kB\n"
            f"MemAvailable:   {free * 1024**2} kB\n"
        ),
        "/sys/class/dmi/id/sys_vendor": "Sample Maker",
        "/sys/class/dmi/id/product_name": "Sample Workstation",
    }


SMI = "nvidia-smi --query-gpu"


def linux_nvidia(
    rows: str = "GPU-aaaa, NVIDIA GeForce RTX 4090, 24564, 23500, 590.48.01, 8.9",
) -> SampleSystem:
    return SampleSystem(
        OperatingSystem.LINUX,
        version="Sample Linux 24.04",
        programs={SMI: rows},
        files=linux_files() | _pci("0000:01:00.0", "10de", "2684"),
    )


def two_gpus() -> SampleSystem:
    return linux_nvidia(
        "GPU-weak, NVIDIA T400 4GB, 4096, 3900, 590.48.01, 7.5\n"
        "GPU-strong, NVIDIA RTX A6000, 49140, 48000, 590.48.01, 8.6"
    )


def driver_missing() -> SampleSystem:
    """The card is on the bus, but nvidia-smi is not installed."""
    return SampleSystem(
        OperatingSystem.LINUX,
        programs={
            "lspci": '01:00.0 "VGA compatible controller" "NVIDIA Corporation" '
            '"AD102 [GeForce RTX 4090]" -ra1 "Sample" "Device 0000"'
        },
        files=linux_files() | _pci("0000:01:00.0", "10de", "2684"),
    )


def driver_not_running(message: str) -> SampleSystem:
    return SampleSystem(
        OperatingSystem.LINUX,
        programs={SMI: Answer(message, Failure.FAILED)},
        files=linux_files() | _pci("0000:01:00.0", "10de", "2684"),
    )


def driver_old() -> SampleSystem:
    """An old driver that does not know the field compute_cap either."""
    query = "nvidia-smi --query-gpu=uuid,name,memory.total,memory.free,driver_version"
    return SampleSystem(
        OperatingSystem.LINUX,
        programs={
            f"{query},compute_cap": Answer(
                'Field "compute_cap" is not a valid field to query.', Failure.FAILED
            ),
            query: "GPU-aaaa, NVIDIA GeForce RTX 3090, 24576, 24000, 470.82.01",
        },
        files=linux_files() | _pci("0000:01:00.0", "10de", "2204"),
    )


def linux_amd() -> SampleSystem:
    place = "/sys/bus/pci/devices/0000:03:00.0"
    return SampleSystem(
        OperatingSystem.LINUX,
        programs={
            "lspci -mm -s 0000:03:00.0": '03:00.0 "VGA compatible controller" '
            '"Advanced Micro Devices, Inc. [AMD/ATI]" "Navi 31 [Radeon RX 7900 XTX]"'
        },
        files=linux_files()
        | _pci("0000:03:00.0", "1002", "744c")
        | {f"{place}/mem_info_vram_total": str(24 * GIB), f"{place}/mem_info_vram_used": str(GIB)},
    )


def _windows_answer(model: str, cards: list[dict[str, str]]) -> str:
    return json.dumps(
        {
            "system": {"Manufacturer": "Sample Maker", "Model": model},
            "os": {"Caption": "Microsoft Windows 11 Enterprise", "Version": "10.0.26100"},
            "cards": cards,
        }
    )


INTEL_CARD = {
    "Name": "Intel(R) Iris(R) Xe Graphics",
    "PNPDeviceID": "PCI\\VEN_8086&DEV_9A49&SUBSYS_00000000&REV_01\\3&11583659&0&10",
    "DriverVersion": "31.0.101.5186",
}
NVIDIA_CARD = {
    "Name": "NVIDIA GeForce RTX 4070 Laptop GPU",
    "PNPDeviceID": "PCI\\VEN_10DE&DEV_2820&SUBSYS_00000000&REV_A1\\4&1234&0&0008",
    "DriverVersion": "32.0.15.9144",
}
REMOTE_CARD = {
    "Name": "Microsoft Remote Display Adapter",
    "PNPDeviceID": "SWD\\REMOTEDISPLAYENUM\\RDPIDD_INDIRECTDISPLAY",
    "DriverVersion": "10.0.26100.1",
}


def windows_laptop() -> SampleSystem:
    return SampleSystem(
        OperatingSystem.WINDOWS,
        version="10.0.26100",
        architecture="AMD64",
        programs={"powershell": _windows_answer("Sample Laptop", [INTEL_CARD])},
        windows_memory=(16 * GIB, 7 * GIB),
        disk=(476 * GIB, 90 * GIB),
    )


def windows_nvidia() -> SampleSystem:
    return SampleSystem(
        OperatingSystem.WINDOWS,
        version="10.0.26100",
        architecture="AMD64",
        programs={
            SMI: "GPU-bbbb, NVIDIA GeForce RTX 4070 Laptop GPU, 8188, 7900, 591.44, 8.9",
            "powershell": _windows_answer("Sample Laptop", [INTEL_CARD, NVIDIA_CARD]),
        },
        windows_memory=(32 * GIB, 20 * GIB),
    )


def windows_remote_vm() -> SampleSystem:
    """A virtual desktop: the vGPU does not say how much memory it has."""
    return SampleSystem(
        OperatingSystem.WINDOWS,
        architecture="AMD64",
        programs={
            SMI: "GPU-cccc, NVIDIA A40-12Q, [N/A], [N/A], 591.44, 8.6",
            "powershell": _windows_answer("VMware20,1", [REMOTE_CARD]),
        },
        windows_memory=None,
        remote=True,
    )


VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                              200000.
Pages active:                            900000.
Pages inactive:                          800000.
Pages speculative:                        50000.
Pages wired down:                        150000.
"""


def mac(version: str = "26.1", memory: int = 36) -> SampleSystem:
    return SampleSystem(
        OperatingSystem.MACOS,
        version=version,
        architecture="arm64",
        programs={
            "sysctl -n hw.memsize": str(memory * GIB),
            "sysctl -n machdep.cpu.brand_string": "Apple M3 Pro",
            "sysctl -n kern.hv_vmm_present": "0",
            "vm_stat": VM_STAT,
        },
    )


def intel_mac() -> SampleSystem:
    return SampleSystem(
        OperatingSystem.MACOS,
        version="15.7",
        programs={
            "sysctl -n hw.memsize": str(16 * GIB),
            "sysctl -n machdep.cpu.brand_string": "Intel(R) Core(TM) i7",
            "vm_stat": VM_STAT,
        },
    )


ALL = {
    "linux_nvidia": linux_nvidia,
    "two_gpus": two_gpus,
    "driver_missing": driver_missing,
    "driver_old": driver_old,
    "linux_amd": linux_amd,
    "windows_laptop": windows_laptop,
    "windows_nvidia": windows_nvidia,
    "windows_remote_vm": windows_remote_vm,
    "mac": mac,
    "intel_mac": intel_mac,
}
