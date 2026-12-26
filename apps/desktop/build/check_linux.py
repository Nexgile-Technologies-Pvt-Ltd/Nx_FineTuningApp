"""Installs a finished package on a clean Linux without a network, uses it, and removes it.

    uv run python apps/desktop/build/check_linux.py apps/desktop/dist/installers/*.deb
    uv run python apps/desktop/build/check_linux.py ...AppImage --on ubuntu:22.04
    uv run python apps/desktop/build/check_linux.py ...deb --managed --newer ...deb --own ...AppImage

`--managed` looks at what an organisation does (`organisation/README.md`): a policy, an upgrade while somebody
uses the app, and an AppImage that a user had before.

It needs Docker and root, because it looks into the network of the container. The container has
the libraries of an ordinary desktop, a screen without a monitor, and nothing else: no Python, no
Node.js and no compiler. The user's name and folder have spaces and letters outside of ASCII.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

BUILD = Path(__file__).resolve().parent
USER_HOME = "/home/Zoë Müller 李"
DATA = f"{USER_HOME}/.local/share/Nx FineTuningApp"
PORT = "9222"

RPM_SYSTEMS = ("rocky", "alma", "fedora")
DEB_IMAGE = """
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
 xvfb xauth dbus gnome-keyring procps fuse3 libgtk-3-0 libnotify4 libnss3 libxss1 libxtst6 xdg-utils \
 desktop-file-utils libglib2.0-bin libatspi2.0-0 libuuid1 libsecret-1-0 libgbm1 libasound2* >/dev/null
"""
RPM_IMAGE = """
RUN dnf install -y -q xorg-x11-server-Xvfb xorg-x11-xauth dbus-daemon gnome-keyring procps-ng fuse3 gtk3 \
 desktop-file-utils libnotify nss libXScrnSaver libXtst xdg-utils at-spi2-core libuuid mesa-libgbm alsa-lib
"""
USER = f"""
RUN echo 'zoe:x:1234:1234:Zoë Müller:{USER_HOME}:/bin/bash' >> /etc/passwd \
 && echo 'zoe:x:1234:' >> /etc/group && mkdir -p '{USER_HOME}' && chown 1234:1234 '{USER_HOME}'
"""


SESSION = (
    *("--env", "DISPLAY=:5", "--env", "XDG_RUNTIME_DIR=/tmp"),
    *("--env", "DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/nx-bus"),
)


class Computer:
    """A clean Linux in a container."""

    def __init__(self, system: str, libraries: bool = True, sandbox: bool = True) -> None:
        tag = "nx-clean-" + system.replace(":", "-").replace("/", "-")
        steps = RPM_IMAGE if any(name in system for name in RPM_SYSTEMS) else DEB_IMAGE
        if not libraries:
            tag, steps = f"{tag}-bare", ""
        run("docker", "build", "--quiet", "--tag", tag, "-", text=f"FROM {system}\n{steps}\n{USER}")
        # What a real computer has and a container hides: user namespaces, and mounts by a user. On a computer with
        # AppArmor, the profile of Docker forbids each mount (https://docs.docker.com/engine/security/apparmor/).
        rights = (
            *("--security-opt", "seccomp=unconfined", "--security-opt", "apparmor=unconfined"),
            *("--cap-add", "SYS_ADMIN"),
        )
        self.id = run(
            *("docker", "run", "--detach", "--rm", "--network", "none", "--shm-size", "1g"),
            *(rights if sandbox else ()),
            # Red Hat gives the secret store the right to keep passwords out of the swap file.
            *("--cap-add", "IPC_LOCK"),
            *("--device", "/dev/fuse", tag, "sleep", "infinity"),
        ).strip()
        self.root("chmod 666 /dev/fuse")

    def root(self, command: str, check: bool = True) -> str:
        return run("docker", "exec", self.id, "bash", "-c", command, check=check)

    def user(self, command: str, check: bool = True) -> str:
        return run(
            *("docker", "exec", "--user", "1234:1234", "--workdir", USER_HOME),
            *("--env", f"HOME={USER_HOME}", "--env", "LANG=C.UTF-8", *SESSION),
            *(self.id, "bash", "-c", command),
            check=check,
        )

    def sign_in(self) -> None:
        """What a desktop has started when its user sees it: a screen, a message bus, a secret store."""
        self.root("rm -rf /tmp/.X5-lock /tmp/.X11-unix/X5 /tmp/nx-bus")
        self.user("nohup Xvfb :5 -screen 0 1400x900x24 >/dev/null 2>&1 &")
        self.user("dbus-daemon --session --fork --address=unix:path=/tmp/nx-bus")
        self.user(
            "mkdir -p .local/share/keyrings;"
            " echo 'made up' | gnome-keyring-daemon --unlock --components=secrets >/dev/null"
        )

    def in_page(self, code: str) -> Any:
        """Run this in the window until it gives something else than `false`."""
        answer = self.inside_its_network("node", str(BUILD / "in_page.mjs"), PORT, code)
        return json.loads(answer.splitlines()[-1])

    def request(self, method: str, path: str, body: object = None) -> Any:
        """Ask the engine the way the screens do."""
        wanted = json.dumps({"method": method, "path": path, "json": body})
        code = f"""
            const answer = await nx.api.request({wanted});
            const text = new TextDecoder().decode(answer.body);
            if (!answer.ok) throw new Error(text);
            return {{ value: text ? JSON.parse(text) : null }};
        """
        return self.in_page(code)["value"]

    def inside_its_network(self, *command: str) -> str:
        pid = run("docker", "inspect", "--format", "{{.State.Pid}}", self.id).strip()
        return run("nsenter", "--target", pid, "--net", *command)

    def remove(self) -> None:
        run("docker", "rm", "--force", self.id, check=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("package", type=Path)
    parser.add_argument("--on", help="default: ubuntu:24.04, or rockylinux:9 for an RPM")
    parser.add_argument("--picture", type=Path, help="Save what the window shows")
    parser.add_argument("--managed", action="store_true", help="Try it as an organisation")
    parser.add_argument("--newer", type=Path, help="The package of a later version")
    parser.add_argument("--own", type=Path, help="The AppImage of a user, of the first version")
    options = parser.parse_args()
    package: Path = options.package.resolve()
    system: str = options.on or ("rockylinux:9" if package.suffix == ".rpm" else "ubuntu:24.04")

    computer = Computer(system)
    try:
        if options.managed:
            manage(computer, package, options.newer.resolve(), options.own.resolve())
        else:
            try_out(computer, package, options.picture)
    finally:
        computer.remove()
    if package.suffix == ".AppImage":
        check_refusals(package, system)
    say(f"{package.name} works on {system}.")


def check_refusals(package: Path, system: str) -> None:
    """The file brings no packages along, so it has to say what the system lacks."""
    for libraries, sandbox, expected in (
        (False, True, "because this computer lacks: "),
        (True, False, "the system does not allow a sandbox"),
    ):
        computer = Computer(system, libraries=libraries, sandbox=sandbox)
        try:
            run("docker", "cp", str(package), f"{computer.id}:/tmp/app.AppImage")
            start = "xvfb-run -a " if libraries else ""
            # Without the mount, because a bare container has no FUSE.
            command = f"cd /tmp; timeout 12 {start}./app.AppImage --appimage-extract-and-run"
            text = computer.user(f"({command}) 2>&1; cat '{DATA}/logs/desktop.log'", check=False)
            expect(expected in text, f"It does not say {expected!r}:\n{text[-3000:]}")
            if sandbox:
                say(text.splitlines()[0][:200])
        finally:
            computer.remove()


def try_out(computer: Computer, package: Path, picture: Path | None) -> None:
    for tool in ("python3", "node", "gcc", "docker"):
        if computer.root(f"command -v {tool}", check=False).strip():
            say(f"Note: this system comes with {tool}.")

    run("docker", "cp", str(package), f"{computer.id}:/tmp/{package.name}")
    program = "nx-finetuningapp"
    if package.suffix == ".deb":
        computer.root(f"dpkg -i '/tmp/{package.name}'")
    elif package.suffix == ".rpm":
        computer.root(f"rpm -i '/tmp/{package.name}'")
    else:
        # What a user does with a download, without any rights.
        computer.user(f"cp '/tmp/{package.name}' ./app.AppImage && chmod +x app.AppImage")
        program = "./app.AppImage"

    computer.sign_in()
    computer.user(f"nohup {program} --remote-debugging-port={PORT} >start.log 2>&1 &")
    check = [str(BUILD / "check_installed.mjs"), PORT, *([str(picture)] if picture else [])]
    try:
        say(computer.inside_its_network("node", *check).strip())
    except SystemExit:
        say(computer.user("cat start.log; tail -20 .local/share/Nx*/logs/desktop.log", check=False))
        raise

    computer.request("POST", "/api/v1/core/workspaces", {"name": "Claims"})

    # A link in a message, which the system gives to the app. An AppImage tells the system nothing.
    if package.suffix != ".AppImage":
        # The window still welcomes a new user, because it did not see that there is a workspace now.
        computer.in_page("setTimeout(() => location.reload(), 100); return true;")
        computer.in_page("return document.querySelector('nav') !== null;")
        # GNOME and most others open a link this way. `xdg-open` alone cannot read a path with a space.
        computer.user("gio open 'nx-finetuningapp://open?path=%2Fsettings%3Flook%3D1'")
        computer.in_page("return location.hash === '#/settings?look=1';")

    # Each screen process has to be locked in: "2" is a filter for calls to the system.
    states = computer.user(
        "for p in $(pgrep -f '[t]ype=renderer'); do grep -h '^Seccomp:' /proc/$p/status; done"
    )
    expect(set(states.split()) == {"Seccomp:", "2"}, f"The window has no sandbox: {states}")

    # A finished app must not be usable as a plain Node.js, or be open to a debugger.
    trick = f"ELECTRON_RUN_AS_NODE=1 timeout 5 {program} -e 'console.log(`nx-${{6 * 7}}-node`)'"
    expect("nx-42-node" not in computer.user(trick, check=False), "It runs as Node.js.")

    computer.user(f"{program} --quit", check=False)
    left = computer.user(
        "for i in $(seq 40); do pgrep -f '[n]x_engine' >/dev/null || pgrep -f '[t]ype=renderer' >/dev/null"
        " || exit 0; sleep 0.5; done; ps -ef",
        check=False,
    )
    expect(left == "", f"Something still runs after the app was asked to quit:\n{left}")
    expect(
        "Stopped." in computer.user(f"cat '{DATA}/logs/desktop.log'"), "It did not stop cleanly."
    )

    workspace = f"test -s '{DATA}'/workspaces/*/workspace.db"
    computer.user(workspace)
    if package.suffix == ".deb":
        text = computer.root("dpkg -r nx-finetuningapp")
    elif package.suffix == ".rpm":
        text = computer.root("rpm -e nx-finetuningapp")
    else:
        computer.user("rm app.AppImage")
        text = "workspaces"  # The user deletes one file, so nothing can speak.
    computer.user(workspace)
    expect("workspaces" in text, f"The removal does not say what stays: {text}")
    if package.suffix != ".AppImage":
        gone = computer.root("ls -d '/opt/Nx FineTuningApp' /usr/bin/nx-finetuningapp 2>&1", False)
        expect(gone.count("No such file") == 2, f"Files are left: {gone}")


def install(computer: Computer, package: Path) -> None:
    """The command of the guide, only without what the package recommends: the container has no network."""
    run("docker", "cp", str(package), f"{computer.id}:/tmp/{package.name}")
    if package.suffix == ".deb":
        more = "--no-install-recommends"
        computer.root(f"cd /tmp && apt-get install -y {more} './{package.name}' </dev/null")
    else:
        computer.root(f"cd /tmp && dnf install -y --disablerepo='*' './{package.name}' </dev/null")


def manage(computer: Computer, package: Path, newer: Path, own: Path) -> None:
    folder = "/opt/Nx FineTuningApp"
    log = f"cat '{DATA}/logs/desktop.log'"
    computer.sign_in()

    # A user has the app already, and works with it.
    run("docker", "cp", str(own), f"{computer.id}:/tmp/own.AppImage")
    computer.user("cp /tmp/own.AppImage ./own.AppImage && chmod +x own.AppImage")
    first = start(computer, "./own.AppImage")
    expect(folder not in first, f"The AppImage did not run from its own place: {first}")
    computer.request("POST", "/api/v1/core/workspaces", {"name": "Claims"})
    quit_app(computer, "./own.AppImage")

    # The organisation installs it for everybody, and sets something.
    install(computer, package)
    policy = {"UpdateMode": "off", "UpdateDelayDays": "soon", "BackupFolder": "/mnt/{user}"}
    computer.root("mkdir -p /etc/nx-finetuningapp")
    computer.root(f"echo '{json.dumps(policy)}' > /etc/nx-finetuningapp/policy.json")
    second = start(computer, "./own.AppImage", look=False)
    expect(folder in second, f"The AppImage did not open the copy for all users: {second}")
    quit_app(computer, "nx-finetuningapp")
    start(computer, "nx-finetuningapp")
    names = [one["name"] for one in computer.request("GET", "/api/v1/core/workspaces")]
    expect(names == ["Claims"], f"The workspace is not there any more: {names}")
    state = computer.in_page("return { value: await nx.organisation.state() };")["value"]
    said = {one["name"]: (one["value"], one["isValid"]) for one in state["settings"]}
    wanted = {
        "UpdateMode": ("off", True),
        "UpdateDelayDays": (30, False),
        "BackupFolder": ("/mnt/{user}", True),
    }
    expect(said == wanted, f"The policy is not what the app shows: {said}")
    expect("UpdateDelayDays, but it has to be" in computer.user(log), "The log has no line.")
    say("The policy counts, and the workspace of the AppImage is there.")

    # An upgrade while somebody uses the app.
    install(computer, newer)
    computer.in_page("return (await nx.organisation.state()).isReplaced;")
    say("The app that still runs says that a new version was installed.")
    quit_app(computer, "nx-finetuningapp")
    computer.root("rm /etc/nx-finetuningapp/policy.json")
    start(computer, "nx-finetuningapp")
    after = computer.in_page(
        "return { version: (await nx.app.info()).version, ...await nx.organisation.state() };"
    )
    expect(after["version"] in newer.name, f"The old version runs: {after}")
    expect(after["settings"] == [], f"The policy is gone and still counts: {after}")
    names = [one["name"] for one in computer.request("GET", "/api/v1/core/workspaces")]
    expect(names == ["Claims"], f"The workspace is not there after the upgrade: {names}")
    quit_app(computer, "nx-finetuningapp")

    remove = "apt-get remove -y" if package.suffix == ".deb" else "dnf remove -y"
    computer.root(f"{remove} nx-finetuningapp </dev/null")
    computer.user(f"test -s '{DATA}'/workspaces/*/workspace.db")
    gone = computer.root(f"ls -d '{folder}' /usr/bin/nx-finetuningapp 2>&1", False)
    expect(gone.count("No such file") == 2, f"Files are left: {gone}")
    say("The upgrade and the removal asked nothing, and the workspace is still there.")


def start(computer: Computer, program: str, look: bool = True) -> str:
    """Starts the app, and waits for its screens. Returns the program of its engine."""
    computer.user(f"nohup {program} --remote-debugging-port={PORT} >start.log 2>&1 &")
    # An AppImage hands over only the switches of the app itself, so nobody can look into the other window.
    if look:
        computer.in_page("return document.querySelector('h1') !== null;")
    engine = "pgrep -o -f '[n]x_engine --mode'"
    computer.user(f"for i in $(seq 60); do {engine} >/dev/null && exit 0; sleep 0.5; done; exit 1")
    return computer.user(f"readlink /proc/$({engine})/exe").strip()


def quit_app(computer: Computer, program: str) -> None:
    computer.user(f"{program} --quit", check=False)
    computer.user(
        "for i in $(seq 60); do pgrep -f '[n]x_engine' >/dev/null || exit 0; sleep 0.5; done; exit 1"
    )


def expect(good: bool, problem: str) -> None:
    if not good:
        raise SystemExit(problem)


def run(*command: str, text: str | None = None, check: bool = True) -> str:
    done = subprocess.run(
        command,
        input=text,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    if check and done.returncode != 0:
        raise SystemExit(f"`{' '.join(command)}` ended with code {done.returncode}:\n{done.stdout}")
    return done.stdout


def say(text: str) -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
