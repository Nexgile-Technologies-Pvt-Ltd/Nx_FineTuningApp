"""Runs on the GPU server, at the other end of the SSH connection. In a pod of the cluster,
`cluster/agent.py` runs it in the same way.

The app sends this file at each connection and installs nothing: Python reads it from its
standard input. It answers one request after the other until the connection ends. A worker
that it has started goes on.

The server may be old, so this file needs only Python 3.6 and its standard library. The app
sends `packs/archives.py` in front of it.

A request is one line of JSON, then `bytes` bytes of data. The answer has the same form.
"""

# ruff: noqa: SIM105, UP006, UP022, UP031, UP035, UP045

import glob
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

if sys.platform != "linux":
    sys.exit("nx-helper: this is " + sys.platform)

import pwd

if "unpack_all" not in globals():  # Only for the checks of this file. The app sends both.
    from nx_engine.modules.compute.packs.archives import unpack_all

Answer = Tuple[Dict[str, Any], bytes]

READY = "nx-helper-ready"
SESSION, EXIT = "session.json", "exit.json"
LEAVING = "leaving"
"""Only in a pod: a file that is there when Kubernetes wants the pod to end."""


class Refused(Exception):
    """Said to the app in words that it knows."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


class Helper:
    def __init__(self) -> None:
        self.root = ""
        self.growing: Dict[str, Tuple[Any, int]] = {}
        """The digest of each file that arrives, and how far it has come."""

    def answer(self, request: Dict[str, Any], data: bytes) -> Answer:
        operations = {name[3:]: getattr(self, name) for name in dir(self) if name.startswith("do_")}  # type: Dict[str, Callable[..., Any]]
        name = request.pop("do")
        if data or name in ("put", "write"):
            request["data"] = data
        found = operations[name](**request)
        return found if isinstance(found, tuple) else (found or {}, b"")

    def place(self, path: str) -> str:
        """A path below the folder of the app. The app never asks for another one."""
        whole = os.path.normpath(os.path.join(self.root, path))
        if whole != self.root and not whole.startswith(self.root + os.sep):
            raise Refused("outside", path)
        return whole

    # --- the server itself ---

    def do_hello(self, folder: str) -> Dict[str, Any]:
        """Also makes the folder of the app. Nobody else on the server can read it."""
        os.umask(0o077)
        self.root = os.path.normpath(os.path.expanduser(folder))
        if not os.path.isabs(self.root):
            raise Refused("folder", folder)
        os.makedirs(self.root, exist_ok=True)
        system = os.uname()
        return {
            "root": self.root,
            "boot": boot(),
            "user": user(),
            "system": system.sysname,
            "architecture": system.machine,
            "python": "%d.%d" % sys.version_info[:2],
            "cores": os.cpu_count(),
        }

    def do_run(self, command: List[str], seconds: float) -> Dict[str, Any]:
        """For a check of the server: a small program that only looks."""
        try:
            done = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=seconds,
                env=dict(os.environ, LC_ALL="C"),
            )
        except subprocess.TimeoutExpired:
            return {"failure": "timeout"}
        except FileNotFoundError:
            return {"failure": "missing"}
        except OSError:
            return {"failure": "failed"}
        text = done.stdout.decode("utf-8", "replace")
        if done.returncode:
            text += done.stderr.decode("utf-8", "replace")
            return {"failure": "failed", "output": text.strip()}
        return {"output": text.strip()}

    def do_find(self, program: str) -> Dict[str, Any]:
        return {"path": shutil.which(program)}

    def do_exists(self, path: str) -> Dict[str, Any]:
        return {"exists": os.path.exists(path)}

    def do_read(self, path: str) -> Answer:
        """A small file of the system, such as /proc/meminfo."""
        try:
            with open(path, "rb") as file:
                return {"found": True}, file.read(1024 * 1024)
        except OSError:
            return {"found": False}, b""

    def do_glob(self, pattern: str) -> Dict[str, Any]:
        return {"paths": sorted(glob.glob(pattern))}

    def do_disk(self) -> Dict[str, Any]:
        usage = shutil.disk_usage(self.root)
        return {"total": usage.total, "free": usage.free}

    def do_owners(self, processes: List[int]) -> Dict[str, Any]:
        """Who started these programs."""
        found = {}
        for number in processes:
            try:
                found[str(number)] = pwd.getpwuid(os.stat("/proc/%d" % number).st_uid).pw_name
            except (OSError, KeyError):
                pass
        return {"owners": found}

    # --- files ---

    def do_list(self, path: str) -> Dict[str, Any]:
        """Every file below a folder, with its size. This is also the proof that nothing
        is left after a run."""
        top = self.place(path)
        files = []
        for folder, _, names in os.walk(top):
            for name in names:
                whole = os.path.join(folder, name)
                try:
                    size = os.lstat(whole).st_size
                except OSError:
                    continue
                files.append([os.path.relpath(whole, top), size])
        return {"exists": os.path.lexists(top), "files": sorted(files)}

    def do_part(self, path: str) -> Dict[str, Any]:
        """How much of a file has arrived before the connection was lost."""
        part = self.place(path) + ".part"
        digest = hashlib.sha256()
        size = 0
        if os.path.isfile(part):
            with open(part, "rb") as file:
                for block in blocks(file):
                    digest.update(block)
                    size += len(block)
        self.growing[path] = (digest, size)
        return {"size": size, "sha256": digest.hexdigest()}

    def do_put(self, path: str, at: int, data: bytes) -> None:
        part = self.place(path) + ".part"
        if at == 0:
            os.makedirs(os.path.dirname(part), exist_ok=True)
            self.growing[path] = (hashlib.sha256(), 0)
        digest, size = self.growing.get(path, (None, -1))
        if at != size:
            raise Refused("order", path)
        with open(part, "r+b" if at else "wb") as file:
            file.seek(at)
            file.truncate()
            file.write(data)
        digest.update(data)
        self.growing[path] = (digest, size + len(data))

    def do_finish(self, path: str, size: int, sha256: str, executable: bool = False) -> None:
        """The file gets its real name only when every byte is right."""
        whole = self.place(path)
        digest, arrived = self.growing.pop(path, (hashlib.sha256(), 0))
        if size == 0:
            os.makedirs(os.path.dirname(whole), exist_ok=True)
            open(whole + ".part", "wb").close()
        if arrived != size or digest.hexdigest() != sha256:
            if os.path.exists(whole + ".part"):
                os.remove(whole + ".part")
            raise Refused("changed", path)
        os.chmod(whole + ".part", 0o700 if executable else 0o600)
        os.replace(whole + ".part", whole)

    def do_write(self, path: str, data: bytes) -> None:
        """A small file, in one step."""
        write(self.place(path), data)

    def do_digest(self, path: str) -> Dict[str, Any]:
        digest = hashlib.sha256()
        with open(self.place(path), "rb") as file:
            for block in blocks(file):
                digest.update(block)
        return {"sha256": digest.hexdigest()}

    def do_get(self, path: str, at: int, count: int) -> Answer:
        with open(self.place(path), "rb") as file:
            file.seek(at)
            return {}, file.read(count)

    def do_remove(self, path: str) -> Dict[str, Any]:
        """Removes a file or a folder, and says what is left of it."""
        whole = self.place(path)
        if whole == self.root:
            raise Refused("outside", path)
        for _ in range(3):
            if os.path.isdir(whole) and not os.path.islink(whole):
                # Packs hold folders without the right to write.
                for folder, _, _ in os.walk(whole):
                    os.chmod(folder, 0o700)
                shutil.rmtree(whole, ignore_errors=True)
            elif os.path.lexists(whole):
                os.remove(whole)
            if not os.path.lexists(whole):
                break
            time.sleep(0.2)
        return self.do_list(path)

    def do_rename(self, path: str, to: str) -> None:
        os.replace(self.place(path), self.place(to))

    # --- the training software ---

    def do_folders(self, path: str) -> Dict[str, Any]:
        place = self.place(path)
        names = os.listdir(place) if os.path.isdir(place) else []
        return {"names": sorted(n for n in names if os.path.isdir(os.path.join(place, n)))}

    def do_unpack(self, path: str, sha256: str, to: str, rules: Dict[str, Any]) -> Dict[str, Any]:
        """One part of a pack. Its digest is in the signed list, which the app has checked."""
        if self.do_digest(path)["sha256"] != sha256:
            os.remove(self.place(path))
            raise Refused("changed", path)
        return {"files": unpack_all(rules, self.place(path), self.place(to))}

    def do_installed(self, path: str, list_name: str) -> Dict[str, Any]:
        """A version with the number of its files that are missing or have another size."""
        place = self.place(path)
        known = read(os.path.join(place, list_name))
        if not known:
            return {"found": False}
        damaged = 0
        for name, size in known["files"].items():
            try:
                damaged += os.stat(os.path.join(place, name)).st_size != size
            except OSError:
                damaged += 1
        return {
            "found": True,
            "programs": known["programs"],
            "size": sum(known["files"].values()),
            "files": len(known["files"]),
            "damaged": damaged,
        }

    # --- programs that go on without the connection ---

    def do_start(
        self, folder: str, key: str, command: List[str], environment: Dict[str, str], log: str
    ) -> Dict[str, Any]:
        """Start a program once. The same key twice gives the first program, so a connection
        that was lost during the start does no harm."""
        place = self.place(folder)
        session = read(os.path.join(place, SESSION))
        if os.path.exists(os.path.join(self.root, LEAVING)):
            raise Refused("leaving")
        if session.get("key") != key:
            if os.path.exists(os.path.join(place, EXIT)):
                os.remove(os.path.join(place, EXIT))
            write(os.path.join(place, SESSION), json.dumps({"key": key, "boot": boot()}).encode())
            detach(lambda: watch(place, key, command, environment, os.path.join(place, log)))
            until = time.monotonic() + 20
            while time.monotonic() < until:
                begun = read(os.path.join(place, SESSION)).get("process")
                if begun or read(os.path.join(place, EXIT)):
                    break
                time.sleep(0.05)
        return self.do_look(folder, key, {})[0]

    def do_look(self, folder: str, key: str, files: Dict[str, int], limit: int = 1 << 20) -> Answer:
        """How the program is, and what its files hold after the given places."""
        place = self.place(folder)
        # The state first. What a program writes before its end is then in the files.
        until = time.monotonic() + 3
        while True:
            session, ending = read(os.path.join(place, SESSION)), read(os.path.join(place, EXIT))
            number = session.get("process")
            same = session.get("key") == key
            running = bool(same and number and alive(number, session["started"], session["boot"]))
            ended = ending.get("key") == key
            # The program has just ended, and `watch` writes down in a moment how.
            just_now = same and number and not running and not ended and session["boot"] == boot()
            if not just_now or time.monotonic() > until:
                break
            time.sleep(0.05)
        news = []
        data = b""
        for name in sorted(files):
            try:
                with open(os.path.join(place, name), "rb") as file:
                    file.seek(files[name])
                    piece = file.read(limit)
            except OSError:
                piece = b""
            news.append([name, len(piece)])
            data += piece
        answer = {
            "known": same,
            "running": running,
            "ended": same and ended,
            "exit_code": ending.get("code") if ended else None,
            "problem": ending.get("problem"),
            "restarted": bool(same and session.get("boot") != boot()),
            "leaving": os.path.exists(os.path.join(self.root, LEAVING)),
            "memory": memory(number) if running and number else None,
            "news": news,
        }
        return answer, data

    def do_end(self, folder: str) -> Dict[str, Any]:
        """End a program with everything that it has started."""
        session = read(os.path.join(self.place(folder), SESSION))
        number = session.get("process")
        if not number or session.get("boot") != boot():
            return {"gone": True}
        until = time.monotonic() + 10
        while True:
            family = [p for p in processes() if p[1] == number or p[0] == number]
            family = [p for p in family if p[0] != number or p[2] == session["started"]]
            if not family:
                return {"gone": True}
            if time.monotonic() > until:
                return {"gone": False}
            for process, _, _ in family:
                try:
                    os.kill(process, signal.SIGKILL)
                except OSError:
                    pass
            time.sleep(0.1)

    def do_quit(self) -> None:
        """Only in a pod: end its first program, and with it the pod."""
        sys.exit(3)


def watch(place: str, key: str, command: List[str], environment: Dict[str, str], log: str) -> None:
    """Start the program, wait for its end, and write down how it ended."""
    session = {"key": key, "boot": boot()}  # type: Dict[str, Any]
    ending = {"key": key, "code": None}  # type: Dict[str, Any]
    kept = ("HOME", "USER", "LOGNAME", "LANG", "TZ")
    clean = {name: os.environ[name] for name in kept if name in os.environ}
    try:
        with open(log, "ab") as output:
            child = subprocess.Popen(
                command,
                cwd=place,
                env=dict(clean, **environment),
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as error:
        ending["problem"] = error.strerror
        write(os.path.join(place, EXIT), json.dumps(ending).encode())
        return
    known = [p for p in processes() if p[0] == child.pid]
    session.update(process=child.pid, started=known[0][2] if known else 0)
    write(os.path.join(place, SESSION), json.dumps(session).encode())
    ending["code"] = child.wait()
    # The folder can be gone, when the app has ended and removed the run.
    if os.path.isdir(place):
        write(os.path.join(place, EXIT), json.dumps(ending).encode())


def detach(work: Callable[[], None]) -> None:
    """Do it in a process of its own, which the end of the connection does not reach."""
    first = os.fork()
    if first:
        os.waitpid(first, 0)
        return
    try:
        os.setsid()
        if os.fork() == 0:
            nothing = os.open(os.devnull, os.O_RDWR)
            for number in (0, 1, 2):
                os.dup2(nothing, number)
            os.closerange(3, 1024)  # Otherwise the connection stays open as long as the worker.
            work()
    finally:
        os._exit(0)


def user() -> str:
    """A container can run as a user without a name."""
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return str(os.getuid())


def processes() -> List[Tuple[int, int, int]]:
    """Number, session and start time of every running program."""
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % name) as file:
                # The name of the program is in brackets and can hold anything.
                values = file.read().rpartition(")")[2].split()
        except OSError:
            continue
        if values and values[0] not in ("Z", "X"):
            found.append((int(name), int(values[3]), int(values[19])))
    return found


def alive(number: int, started: int, booted: str) -> bool:
    if booted != boot():
        return False
    return any(p[0] == number and p[2] == started for p in processes())


def memory(number: int) -> Optional[int]:
    try:
        with open("/proc/%d/status" % number) as file:
            for line in file:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return None


def boot() -> str:
    """Another text after each start of the server."""
    try:
        with open("/proc/sys/kernel/random/boot_id") as file:
            return file.read().strip()
    except OSError:
        return ""


def read(path: str) -> Dict[str, Any]:
    try:
        with open(path, "rb") as file:
            found = json.loads(file.read().decode("utf-8"))
            return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".new", "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    os.replace(path + ".new", path)


def blocks(file: Any) -> Any:
    return iter(lambda: file.read(1 << 20), b"")


def serve(requests: Any, answers: Any) -> None:
    """Answer until the other side closes the connection."""
    helper = Helper()
    # A greeting of the server can stand before this line.
    answers.write(("\n%s\n" % READY).encode())
    answers.flush()
    while True:
        line = requests.readline()
        if not line:
            return
        request = json.loads(line.decode("utf-8"))
        data = requests.read(request.pop("bytes", 0))
        try:
            answer, more = helper.answer(request, data)
        except Refused as refusal:
            answer, more = {"refused": refusal.code, "detail": refusal.detail}, b""
        except OSError as error:
            answer, more = {"refused": "system", "errno": error.errno, "detail": str(error)}, b""
        except Exception as error:
            answer, more = {"refused": "error", "detail": type(error).__name__}, b""
        answer["bytes"] = len(more)
        answers.write(json.dumps(answer).encode("utf-8") + b"\n" + more)
        answers.flush()


if __name__ == "__main__":
    serve(sys.stdin.buffer, sys.stdout.buffer)
