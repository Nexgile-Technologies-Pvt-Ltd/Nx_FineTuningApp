"""The walls around a custom script (TRN-16). Linux only.

The script runs in a process of its own, which first leaves the world of the worker:

- a user namespace, so that the steps below need no privileges;
- a network namespace with only a loopback interface. No connection leaves it: not to the
  internet, the engine, a database server or a service of this computer. Abstract UNIX sockets
  belong to a network namespace, so those of the desktop are out of reach too;
- a mount namespace with new, empty /tmp, /run, /var/tmp and /dev/shm, so that the UNIX
  sockets of the desktop (the session bus with the keyring, ssh-agent, Docker) are not there;
- a PID namespace, so that it sees only its own processes, and all of them end with it;
- Landlock: it reads only the files that it needs (Python, the libraries of the worker, its
  package, its rows and the base model) and writes only its own work folder. The database, the
  secrets, the other runs and the other projects are outside of these;
- no_new_privs, so that no program that it starts gains rights.

When one of these is not possible, the script does not run (`BoxRefused`).

Landlock: https://docs.kernel.org/userspace-api/landlock.html and
include/uapi/linux/landlock.h. Read on 2026-12-25; see docs/decisions/E14.13.md.
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import os
import platform
import signal
import socket
import stat
import struct
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

# The numbers of the system calls are the same on x86-64 and on arm64: new calls share one
# table since Linux 5.1.
_LANDLOCK_CREATE_RULESET = 444
_LANDLOCK_ADD_RULE = 445
_LANDLOCK_RESTRICT_SELF = 446
_MACHINES = frozenset({"x86_64", "aarch64", "arm64"})
_CREATE_RULESET_VERSION = 1 << 0
_RULE_PATH_BENEATH = 1

EXECUTE = 1 << 0
WRITE_FILE = 1 << 1
READ_FILE = 1 << 2
READ_DIR = 1 << 3
REMOVE_DIR = 1 << 4
REMOVE_FILE = 1 << 5
MAKE_CHAR = 1 << 6
MAKE_DIR = 1 << 7
MAKE_REG = 1 << 8
MAKE_SOCK = 1 << 9
MAKE_FIFO = 1 << 10
MAKE_BLOCK = 1 << 11
MAKE_SYM = 1 << 12
REFER = 1 << 13  # ABI 2
TRUNCATE = 1 << 14  # ABI 3
IOCTL_DEV = 1 << 15  # ABI 5
SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0  # ABI 6
SCOPE_SIGNAL = 1 << 1  # ABI 6

READ = EXECUTE | READ_FILE | READ_DIR
WRITE = (
    READ
    | WRITE_FILE
    | REMOVE_DIR
    | REMOVE_FILE
    | MAKE_DIR
    | MAKE_REG
    | MAKE_SYM
    | MAKE_FIFO
    | MAKE_SOCK
    | REFER
    | TRUNCATE
)
DEVICE = READ_FILE | WRITE_FILE | TRUNCATE | IOCTL_DEV
_FOR_FILES = EXECUTE | WRITE_FILE | READ_FILE | TRUNCATE | IOCTL_DEV
"""A rule for a file, not a folder, may give only these."""

_PR_SET_PDEATHSIG = 1
_PR_SET_NO_NEW_PRIVS = 38
_MS_NOSUID, _MS_NODEV, _MS_NOEXEC, _MS_BIND, _MS_REC, _MS_PRIVATE = (
    2,
    4,
    8,
    1 << 12,
    1 << 14,
    1 << 18,
)
_SIOCGIFFLAGS, _SIOCSIFFLAGS, _IFF_UP = 0x8913, 0x8914, 0x1

SYSTEM_READ = (
    "/usr",
    "/lib",
    "/lib64",
    "/lib32",
    "/bin",
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/localtime",
    "/etc/passwd",
    "/etc/group",
    "/etc/nsswitch.conf",
    "/proc",
    "/sys",
)
"""Programs and libraries of the system, and what the kernel tells about this process. /proc is
the new one of the PID namespace."""
SYSTEM_DEVICES = ("/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom")
EMPTY = ("/tmp", "/run", "/var/tmp", "/dev/shm")  # noqa: S108 - they are emptied, not used
"""Each gets a new, empty file system of its own, which the script may write."""


class BoxRefused(Exception):
    """This computer cannot lock the script in, so it does not run."""


@dataclass(frozen=True, slots=True)
class Walls:
    read: Sequence[str]
    """Folders and files that the script may read and run."""
    write: Sequence[str]
    """Folders that it may also change."""
    devices: Sequence[str] = field(default_factory=tuple)
    """Device files that it may use, such as its GPUs."""


def _libc() -> ctypes.CDLL:
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    return libc


def landlock_abi() -> int:
    """The version of Landlock that this kernel offers, or 0 when it has none."""
    if sys.platform != "linux" or platform.machine() not in _MACHINES:
        return 0
    version = _libc().syscall(
        ctypes.c_long(_LANDLOCK_CREATE_RULESET),
        None,
        ctypes.c_size_t(0),
        ctypes.c_uint32(_CREATE_RULESET_VERSION),
    )
    return max(0, int(version))


def handled_rights(abi: int) -> int:
    """Every file right that this version of Landlock knows. What is handled and not given is
    refused."""
    top = {1: MAKE_SYM, 2: REFER, 3: TRUNCATE, 4: TRUNCATE}.get(abi, IOCTL_DEV)
    return (top << 1) - 1


def why_not() -> str | None:
    """Why custom scripts cannot run on this computer, or None when they can. It tries the
    namespaces in a short-lived process."""
    if sys.platform != "linux":
        return (
            "Custom scripts run only on Linux, because this version of the app can lock them in "
            "only there."
        )
    if landlock_abi() < 1:
        return "The Linux kernel of this computer has no Landlock (it needs Linux 5.13 or later)."
    # In a new process, because a process with threads cannot make a user namespace.
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-c", bootstrap("nx_trainer.script.box", "probe")],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "This computer could not start the check for custom scripts."
    if done.returncode != 0:
        return (
            "This computer does not let programs make user namespaces with their own mounts, so "
            "a script cannot be locked in. Allow them (on Ubuntu, an AppArmor profile for the "
            "worker; in Docker, a seccomp profile that permits unshare)."
        )
    return None


def probe() -> None:
    """The first steps of `enter`, in a process that ends right after. Some systems allow a user
    namespace but no mounts in it, such as Ubuntu with its AppArmor rule for them."""
    libc = _libc()
    uid, gid = os.getuid(), os.getgid()
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET | os.CLONE_NEWNS)
    Path("/proc/self/setgroups").write_text("deny")
    Path("/proc/self/uid_map").write_text(f"0 {uid} 1")
    Path("/proc/self/gid_map").write_text(f"0 {gid} 1")
    _mount(libc, b"none", b"/", None, _MS_REC | _MS_PRIVATE)
    _mount(libc, b"tmpfs", b"/tmp", b"tmpfs", _MS_NOSUID | _MS_NODEV)
    _loopback_up()


def enter(walls: Walls, *, parent: int | None = None) -> None:
    """Locks this process in. It returns in a new process, inside all the walls; the process
    that called it waits for that one and ends with its exit code.

    Call it first, while this process has a single thread. `parent` is the process that started
    this one: when it ends, everything here ends too."""
    if sys.platform != "linux":
        raise BoxRefused(why_not() or "Custom scripts run only on Linux.")
    libc = _libc()
    if parent is not None:
        _die_with(libc, lambda: os.getppid() == parent)
    abi = landlock_abi()
    if abi < 1:
        raise BoxRefused(
            "The Linux kernel of this computer has no Landlock (it needs Linux 5.13 or later)."
        )
    uid, gid = os.getuid(), os.getgid()
    try:
        os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET | os.CLONE_NEWNS)
        Path("/proc/self/setgroups").write_text("deny")
        Path("/proc/self/uid_map").write_text(f"0 {uid} 1")
        Path("/proc/self/gid_map").write_text(f"0 {gid} 1")
    except OSError as error:
        raise BoxRefused(
            "This computer does not let programs make user namespaces "
            f"({errno.errorcode.get(error.errno or 0, 'unknown')}), so a script cannot be "
            "locked in."
        ) from None
    _mount(libc, b"none", b"/", None, _MS_REC | _MS_PRIVATE)
    for place in EMPTY:
        if os.path.isdir(place) and not os.path.islink(place):
            _empty(libc, place, walls)
    _loopback_up()
    os.unshare(os.CLONE_NEWPID)
    alive_read, alive_write = os.pipe()
    child = os.fork()
    if child:
        os.close(alive_read)
        _, status = os.waitpid(child, 0)
        code = os.waitstatus_to_exitcode(status)
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code if code >= 0 else 128 - code)
    # The first process of the new PID namespace: when it ends, the kernel ends every process
    # that the script started.
    os.close(alive_write)

    def parent_alive() -> bool:
        os.set_blocking(alive_read, False)
        try:
            return os.read(alive_read, 1) != b""
        except BlockingIOError:
            return True

    _die_with(libc, parent_alive)
    _mount(libc, b"proc", b"/proc", b"proc", _MS_NOSUID | _MS_NODEV | _MS_NOEXEC)
    _lock_files(libc, abi, walls)
    _no_core_files()


def _die_with(libc: ctypes.CDLL, parent_alive: object) -> None:
    if libc.prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0:
        raise BoxRefused("The script could not be tied to the worker.")
    # The parent could have ended just before the call above.
    if not parent_alive():  # type: ignore[operator]
        os._exit(1)


def _mount(
    libc: ctypes.CDLL,
    source: bytes,
    target: bytes,
    kind: bytes | None,
    flags: int,
    options: bytes | None = None,
) -> None:
    if libc.mount(source, target, kind, ctypes.c_ulong(flags), options) != 0:
        number = ctypes.get_errno()
        raise BoxRefused(
            f"{target.decode()} could not be replaced for the script "
            f"({errno.errorcode.get(number, number)})."
        )


def _empty(libc: ctypes.CDLL, place: str, walls: Walls) -> None:
    """A new, empty file system over `place`. What the walls name below it, such as a run
    folder in /tmp, is put back at the same path, and nothing else."""
    inside = sorted(
        {
            path
            for path in (*walls.read, *walls.write, *walls.devices)
            if path != place and Path(path).is_relative_to(place) and os.path.exists(path)
        }
    )
    kept = [(path, os.open(path, os.O_PATH | os.O_CLOEXEC)) for path in inside]
    try:
        _mount(libc, b"tmpfs", place.encode(), b"tmpfs", _MS_NOSUID | _MS_NODEV, b"mode=1777")
        for path, opened in kept:
            if stat.S_ISDIR(os.fstat(opened).st_mode):
                os.makedirs(path, exist_ok=True)
            else:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                Path(path).touch()
            _mount(
                libc, f"/proc/self/fd/{opened}".encode(), path.encode(), None, _MS_BIND | _MS_REC
            )
    finally:
        for _, opened in kept:
            os.close(opened)


def _loopback_up() -> None:
    """Only loopback exists in the new network namespace, and it starts down. Up, programs of
    the script can talk to each other, as for training on several GPUs, and to nothing else."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        request = struct.pack("16sH14x", b"lo", 0)
        flags = struct.unpack("16sH14x", fcntl.ioctl(sock, _SIOCGIFFLAGS, request))[1]
        fcntl.ioctl(sock, _SIOCSIFFLAGS, struct.pack("16sH14x", b"lo", flags | _IFF_UP))


def _rules(walls: Walls) -> Iterable[tuple[str, int]]:
    for path in walls.read:
        yield path, READ
    for path in walls.write:
        yield path, WRITE
    for path in walls.devices:
        yield path, DEVICE


def _lock_files(libc: ctypes.CDLL, abi: int, walls: Walls) -> None:
    handled = handled_rights(abi)
    scoped = SCOPE_ABSTRACT_UNIX_SOCKET | SCOPE_SIGNAL if abi >= 6 else 0
    attr = (ctypes.c_uint64 * 3)(handled, 0, scoped)
    size = 24 if abi >= 6 else 16 if abi >= 4 else 8
    ruleset = libc.syscall(
        ctypes.c_long(_LANDLOCK_CREATE_RULESET),
        ctypes.byref(attr),
        ctypes.c_size_t(size),
        ctypes.c_uint32(0),
    )
    if ruleset < 0:
        raise BoxRefused(f"Landlock refused the rules ({errno.errorcode.get(ctypes.get_errno())}).")
    try:
        for path, rights in _rules(walls):
            try:
                opened = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except OSError:
                continue  # what is not there needs no rule
            try:
                if not os.path.isdir(path):
                    rights &= _FOR_FILES
                rule = ctypes.create_string_buffer(struct.pack("=Qi", rights & handled, opened), 12)
                done = libc.syscall(
                    ctypes.c_long(_LANDLOCK_ADD_RULE),
                    ctypes.c_int(ruleset),
                    ctypes.c_int(_RULE_PATH_BENEATH),
                    rule,
                    ctypes.c_uint32(0),
                )
                if done != 0:
                    number = ctypes.get_errno()
                    raise BoxRefused(
                        f"Landlock refused the rule for {path} ({errno.errorcode.get(number)})."
                    )
            finally:
                os.close(opened)
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            raise BoxRefused("The script could not be kept from gaining rights.")
        restricted = libc.syscall(
            ctypes.c_long(_LANDLOCK_RESTRICT_SELF), ctypes.c_int(ruleset), ctypes.c_uint32(0)
        )
        if restricted != 0:
            raise BoxRefused(
                f"Landlock could not lock the script in ({errno.errorcode.get(ctypes.get_errno())})."
            )
    finally:
        os.close(ruleset)


def _no_core_files() -> None:
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def code_root() -> str:
    """The folder that holds the package `nx_trainer`."""
    return str(Path(__file__).resolve().parent.parent.parent)


def bootstrap(module: str, function: str) -> str:
    """Python code for `python -I -c` that calls `module.function()`. `-I` leaves out every
    folder that the environment names, so the one of `nx_trainer` is given here."""
    return (
        f"import sys; sys.path.insert(0, {code_root()!r}); "
        f"from {module} import {function}; {function}()"
    )


def python_paths() -> list[str]:
    """What the Python of the worker needs to start, with its libraries."""
    found = {
        sys.prefix,
        sys.base_prefix,
        sys.exec_prefix,
        sys.base_exec_prefix,
        str(Path(sys.executable).resolve().parent.parent),
        code_root(),
    }
    found.update(entry for entry in sys.path if entry and os.path.isdir(entry))
    return sorted(found)
