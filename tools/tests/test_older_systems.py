"""Packages have to run on the oldest systems that we promise."""

from pathlib import Path

import pytest
from nx_tasks import older_systems

LOCK = """
[[package]]
name = "nx-engine"
version = "0.1.0"
source = { editable = "engine" }
dependencies = [
    { name = "parser", extra = ["fast"] },
    { name = "keys", marker = "sys_platform == 'linux'" },
]

[[package]]
name = "parser"
version = "2.0"
source = { registry = "https://pypi.org/simple" }
wheels = [{ url = "https://files.example/parser-2.0-py3-none-any.whl" }]

[package.optional-dependencies]
fast = [{ name = "speedups" }]

[[package]]
name = "speedups"
version = "1.5"
source = { registry = "https://pypi.org/simple" }
wheels = [%s]

[[package]]
name = "keys"
version = "3.0"
source = { registry = "https://pypi.org/simple" }
sdist = { url = "https://files.example/keys-3.0.tar.gz" }

[[package]]
name = "only-for-tests"
version = "1.0"
source = { registry = "https://pypi.org/simple" }
"""
WINDOWS = "speedups-1.5-cp312-cp312-win_amd64.whl"
LINUX = "speedups-1.5-cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl"
MACOS = "speedups-1.5-cp310-abi3-macosx_11_0_arm64.whl"


def found(folder: Path, *files: str) -> list[str]:
    lock = folder / "uv.lock"
    wheels = ", ".join(f'{{ url = "https://files.example/{file}" }}' for file in files)
    lock.write_text(LOCK % wheels, encoding="utf-8")
    return older_systems.check(lock).splitlines()


def test_every_package_of_the_app_runs_on_the_oldest_systems() -> None:
    assert older_systems.check() == ""


@pytest.mark.parametrize(
    ("files", "system"),
    [
        ((WINDOWS, LINUX, MACOS.replace("11_0", "15_0")), "macOS 14"),
        ((WINDOWS, LINUX, MACOS.replace("arm64", "x86_64")), "macOS 14"),
        ((WINDOWS, LINUX.replace("_27", "_39").replace("_28", "_39"), MACOS), "RHEL 9"),
        ((LINUX, MACOS), "Windows"),
    ],
)
def test_a_package_for_newer_systems_only_is_named(
    tmp_path: Path, files: tuple[str, ...], system: str
) -> None:
    [_, line] = sorted(found(tmp_path, *files))
    assert line.startswith(f"speedups 1.5 does not run on {system}.")


def test_a_package_without_a_built_file_is_named_only_where_it_is_needed(tmp_path: Path) -> None:
    [line] = found(tmp_path, WINDOWS, LINUX, MACOS)
    assert line.startswith("keys 3.0 does not run on RHEL 9.")
