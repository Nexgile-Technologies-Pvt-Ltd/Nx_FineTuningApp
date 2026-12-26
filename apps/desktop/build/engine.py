"""Builds the folder `engine/` that travels inside the desktop app.

    uv run python apps/desktop/build/engine.py                    # for this computer
    uv run python apps/desktop/build/engine.py --target win-x64   # for another system

The folder holds a Python of its own and the locked packages of the engine, so the user needs
neither Python nor a network. Any system can build it for any other one, because it only
downloads finished packages and never compiles.

Python comes from python-build-standalone, which uv downloads and checks against the digests
that are built into uv: https://docs.astral.sh/uv/concepts/python-versions/
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DESKTOP = ROOT / "apps" / "desktop"
PYTHON = "3.12.16"
"""The exact version, so that the same commit always gives the same folder."""

PYTHONS = Path(__file__).with_name("pythons.json")
"""Where it comes from, with digests. uv knows new versions of Python only after an update of its own.
The form is that of uv's `download-metadata.json`. The digests are in `SHA256SUMS` of the release:
https://github.com/astral-sh/python-build-standalone/releases/tag/20261215"""

PACKAGES = ("nx-engine", "nx-gateway")
"""Our own packages. PyTorch and the rest of a training environment come with a pack (DSK-6)."""


@dataclass(frozen=True)
class Target:
    """One system that the app runs on."""

    python: str
    """The name uv gives to the Python build."""
    platform: str
    """The oldest system whose packages may be used, as uv names it."""
    library: str
    """The standard library, inside `python/`."""

    program: str = "bin/python3.12"
    """The Python itself, inside `python/`."""

    @property
    def packages(self) -> str:
        return f"{self.library}/site-packages"


TARGETS = {
    "win-x64": Target("windows-x86_64-none", "x86_64-pc-windows-msvc", "Lib", "python.exe"),
    # PyTorch and MLX need macOS 14 too, so an older macOS could not train anyway.
    "mac-arm64": Target("macos-aarch64-none", "aarch64-apple-darwin", "lib/python3.12"),
    # RHEL 9 has glibc 2.34. Newer systems run the same files.
    "linux-x64": Target("linux-x86_64-gnu", "x86_64-manylinux_2_34", "lib/python3.12"),
}

WORKERS = {"trainer": "nx_trainer", "mlx": "nx_mlx"}
"""Our training code. It runs in the Python of a training pack, but has to be of the same version as
the engine, so the engine carries it and copies it into each run (docs/decisions of #134)."""

UNUSED = (
    "BUILD",
    "python",  # on Windows, a link that uv adds
    "include",
    "share",
    "tcl",
    "libs",
    "Scripts",
    "DLLs/_tkinter.pyd",
    "DLLs/tcl86t.dll",
    "DLLs/tk86t.dll",
    "lib/pkgconfig",
    "lib/itcl*",
    "lib/tcl*",
    "lib/tk*",
    "lib/thread[0-9]*",  # a part of Tcl. On Windows, `lib/thread*` is also Python's own `Lib/threading.py`
    "lib/libpython3.12.*",
    "lib/libpython3.so",
    "lib/libtcl*",
    "lib/libtk*",
)
"""Parts of the Python build that a program inside an app never needs, inside `python/`."""

UNUSED_LIBRARY = (
    "test",
    "idlelib",
    "tkinter",
    "turtledemo",
    "turtle.py",
    "ensurepip",
    "lib2to3",
    "pydoc_data",
    "config-3.12-*",
    "lib-dynload/_tkinter*",
    "lib-dynload/_test*",
    "lib-dynload/_dbm*",  # Berkeley DB, under a licence that we do not ship
    "EXTERNALLY-MANAGED",
)
"""The same, inside the standard library."""

UNUSED_PACKAGES = (
    "bin",
    "**/.gitkeep",  # electron-builder leaves files with such names out
    "numpy/**/tests",
    "pyarrow/tests",
    "pyarrow/include",
    "pyarrow/src",
    "pyarrow/includes",
)
"""The same, inside the installed packages. Tests and C headers only."""


def main(argv: Sequence[str] | None = None) -> int:
    """Build the folder and return the exit code."""
    parser = argparse.ArgumentParser(description="Build the engine folder of the desktop app")
    parser.add_argument("--target", choices=sorted(TARGETS), default=this_computer())
    parser.add_argument("--out", type=Path, help="default: apps/desktop/dist/engine/<target>")
    args = parser.parse_args(argv)
    if args.target is None:
        parser.error(f"the app does not run on this system. Choose one of {', '.join(TARGETS)}")
    out: Path = args.out or DESKTOP / "dist" / "engine" / args.target
    build(TARGETS[args.target], args.target, out.resolve())
    size = sum(file.stat().st_size for file in out.rglob("*") if file.is_file())
    say(f"The engine for {args.target} is in {out} ({size / 1_000_000:.0f} MB).")
    return 0


def this_computer() -> str | None:
    """The target of the computer that runs this script."""
    names = {"win32": "win-x64", "darwin": "mac-arm64", "linux": "linux-x64"}
    return names.get(sys.platform)


def build(target: Target, name: str, out: Path) -> None:
    """Put everything together beside `out`, then swap, so that a failed build changes nothing."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".engine-") as folder:
        work = Path(folder)
        new = work / "engine"
        python = new / "python"
        copy_python(target, work, python)
        remove(python, UNUSED)
        keep_only_python(python / "bin")
        remove(python / target.library, UNUSED_LIBRARY)
        packages = python / target.packages
        shutil.rmtree(packages, ignore_errors=True)
        install_packages(target, work, packages)
        remove(packages, UNUSED_PACKAGES)
        copy_workers(packages / "nx_engine" / "workers")
        write_licences(packages)
        compile_all(work, python / target.library)
        if name == this_computer():
            say("Starting it once ...")
            run(str(python / target.program), "-I", "-B", "-c", "import nx_engine.__main__")
        write_records(name, new, app_version())
        if out.exists():
            shutil.rmtree(out)
        new.rename(out)


def copy_python(target: Target, work: Path, to: Path) -> None:
    """Download the Python build for the target, or take it from uv's cache."""
    say(f"Getting Python {PYTHON} for {target.python} ...")
    folder = work / "pythons"
    wanted = f"cpython-{PYTHON}-{target.python}"
    install_python(folder, wanted)
    shutil.move(folder / wanted, to)


def install_python(folder: Path, version: str) -> None:
    into = ("--no-bin", "--install-dir", str(folder), "--python-downloads-json-url", str(PYTHONS))
    uv("python", "install", "--quiet", *into, version)


def keep_only_python(programs: Path) -> None:
    """Leave one program without links, because not every installer keeps links. Windows has no `bin`."""
    for path in list(programs.glob("*")):
        if path.name != "python3.12":
            path.unlink()


def install_packages(target: Target, work: Path, to: Path) -> None:
    """Install exactly what `uv.lock` names, with a check of every digest."""
    say("Installing the locked packages ...")
    chosen = [part for name in PACKAGES for part in ("--package", name)]
    locked = work / "locked.txt"
    uv(
        *("export", "--quiet", "--frozen", "--no-default-groups", "--no-emit-workspace"),
        *(*chosen, "--output-file", str(locked)),
    )
    into = ("--target", str(to), "--python-version", "3.12", "--python-platform", target.platform)
    uv(
        *("pip", "install", "--quiet", *into, "--link-mode", "copy"),
        *("--only-binary", ":all:", "--require-hashes", "--requirements", str(locked)),
    )
    wheels = work / "wheels"
    for name in PACKAGES:
        uv("build", "--quiet", "--wheel", "--package", name, "--out-dir", str(wheels))
    ours = [str(wheel) for wheel in sorted(wheels.glob("*.whl"))]
    uv("pip", "install", "--quiet", *into, "--link-mode", "copy", "--no-deps", *ours)


def copy_workers(to: Path) -> None:
    for worker, package in WORKERS.items():
        shutil.copytree(
            ROOT / "workers" / worker / package,
            to / worker / package,
            ignore=shutil.ignore_patterns("__pycache__", ".*"),
        )


def write_licences(packages: Path) -> None:
    """The texts that the screen "About" shows, for exactly the packages in this folder."""
    say("Collecting the licences ...")
    run(sys.executable, "-m", "nx_engine.modules.security.supply", "licences", str(packages))


def remove(folder: Path, patterns: Iterable[str]) -> None:
    for pattern in patterns:
        for path in list(folder.glob(pattern)):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)


def compile_all(work: Path, library: Path) -> None:
    """Compile every module now, because the app never writes into its own folder.

    The compiled files are the same on every system. They are marked as "unchecked": Python
    uses them without a look at the time of the source file, which an installer may change.
    """
    say("Compiling ...")
    for cache in list(library.rglob("__pycache__")):
        shutil.rmtree(cache)
    install_python(work / "own", PYTHON)
    found = sorted((work / "own").glob(f"cpython-{PYTHON}-*/bin/python3.12"))
    found += sorted((work / "own").glob(f"cpython-{PYTHON}-*/python.exe"))
    run(
        *(str(found[0]), "-I", "-m", "compileall", "-q", "-j", "0"),
        *("--invalidation-mode", "unchecked-hash"),
        # The path in an error message starts at the package, not at the folder of this build.
        *("-s", str(library), str(library)),
        # Some packages carry templates that are no valid Python on purpose.
        passing=(0, 1),
    )


def app_version() -> str:
    version: str = json.loads((DESKTOP / "package.json").read_text("utf-8"))["version"]
    return version


def write_records(name: str, engine: Path, version: str) -> None:
    """Say what this folder is, and which files belong to it."""
    (engine / "files.json").unlink(missing_ok=True)
    lock = hashlib.sha256((ROOT / "uv.lock").read_bytes()).hexdigest()
    record = {"app_version": version, "python": PYTHON, "target": name, "lock": lock}
    (engine / "build.json").write_text(json.dumps(record, indent=2) + "\n", "utf-8")
    files = {
        path.relative_to(engine).as_posix(): [path.stat().st_size, digest(path)]
        for path in sorted(engine.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }
    (engine / "files.json").write_text(json.dumps(files, indent=0) + "\n", "utf-8")


def digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def uv(*arguments: str) -> None:
    run("uv", *arguments)


def run(*command: str, passing: tuple[int, ...] = (0,)) -> None:
    done = subprocess.run(
        command, cwd=ROOT, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    if done.returncode not in passing:
        raise SystemExit(f"`{' '.join(command)}` ended with code {done.returncode}:\n{done.stdout}")


def say(text: str) -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    raise SystemExit(main())
