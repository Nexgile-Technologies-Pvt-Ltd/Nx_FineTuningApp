"""Updates the installed app on this Windows computer from a file, as a user does (#215).

    uv run python apps/desktop/build/engine.py                      # once
    uv run python tests/acceptance/scenario_12/update_windows.py

It builds two versions of the app, which differ only in their database, and signs their records with a key that it makes
for this run. Then it installs the older one, makes a workspace with a secret, updates the app and looks for both again.
Use a test computer. `apps/desktop/build/check_update.py` does more of this for the AppImage on Linux.
"""

from __future__ import annotations

import importlib
import json
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

DESKTOP = Path(__file__).resolve().parents[3] / "apps" / "desktop"
sys.path.insert(0, str(DESKTOP / "build"))

# The scripts of dev39 import each other by their plain names, and one is called like our folder `engine`.
check_here, check_update, engine, package = (
    importlib.import_module(name) for name in ("check_here", "check_update", "engine", "package")
)

TARGET = "win-x64"
OLD, NEW = "0.1.0", "0.1.1"
WORK = DESKTOP / "dist" / "update-check"


def main() -> None:
    if sys.platform != "win32":
        raise SystemExit("This is for Windows. For Linux there is check_update.py.")
    if "--built" not in sys.argv[1:]:
        build_versions()
    computer = check_here.Windows()
    try:
        update(computer)
    except (Exception, SystemExit):
        show_what_the_app_said(computer)
        raise


def update(computer: Any) -> None:
    check_here.say(f"Installing {OLD} ...")
    check_here.run(str(installer(OLD)), "/S")
    start(computer, OLD)
    # The install step has left a workspace as well, so the new version may have two to check.
    workspace = request("POST", "/api/v1/core/workspaces", {"name": "Claims"})
    request("POST", "/api/v1/hello/greetings", {"name": "Before"})
    # The key goes into the Windows Credential Manager. Nothing uses it, so nothing connects to the service.
    connection = {"name": "Made-up service", "kind": "anthropic", "key": "made-up"}
    request("POST", "/api/v1/llm/connections", connection)

    # The window does not know yet that this script has made a workspace. `in_page` asks again until the folder is there.
    in_page(
        "location.hash = '#/desktop/workspaces'; setTimeout(() => location.reload(), 100); return true;"
    )
    folder = json.dumps(workspace["folder"])
    in_page(f"return document.body.innerText.includes({folder});")

    check_here.say(f"Updating to {NEW} from a file ...")
    state = in_page(
        f"""
        const [file] = await nx.files.fromDrop([await chosen({json.dumps(str(installer(NEW)))})]);
        return await nx.updates.fromFile(file.id);
        """
    )
    check_here.expect(state["step"] == "ready" and state["problem"] is None, str(state))
    in_page("return void nx.updates.install();")
    log = computer.data / "logs" / "desktop.log"
    until(lambda: f"Started version {NEW} " in log.read_text("utf-8"), f"{NEW} did not start.")
    # It opens each workspace once, and goes back to the version before when it cannot.
    until(lambda: has_checked(computer), f"{NEW} did not finish the check of the workspaces.")

    # An app that has started by itself has no port for this check.
    check_here.stop(computer.program)
    check_here.wait_for_the_end(computer)
    start(computer, NEW)
    news = in_page("return await nx.updates.state()")["news"]
    check_here.expect(news == {"kind": "updated", "from": OLD, "to": NEW}, str(news))
    greetings = request("GET", "/api/v1/hello/greetings")["items"]
    names = [one["name"] for one in greetings]
    check_here.expect(names == ["Before"], f"The workspace holds {names}.")
    (secret,) = request("GET", "/api/v1/security/secrets")["secrets"]
    check_here.expect(secret["state"] == "saved", f"The secret is {secret['state']}.")
    request("DELETE", "/api/v1/security/secrets", query={"name": secret["name"]})
    left = request("GET", "/api/v1/security/secrets")["secrets"]
    check_here.expect(left == [], f"These secrets are still there: {left}.")

    check_here.stop(computer.program)
    check_here.wait_for_the_end(computer)
    computer.remove()
    check_here.say("The update from a file works on this computer.")


def has_checked(computer: Any) -> bool:
    memory = json.loads((computer.data / "updates" / "updates.json").read_text("utf-8"))
    return memory["version"] == NEW and not memory["toCheck"]


def show_what_the_app_said(computer: Any) -> None:
    for file in (
        computer.data / "updates" / "updates.json",
        computer.data / "logs" / "desktop.log",
    ):
        lines = (
            file.read_text("utf-8", "replace").splitlines() if file.exists() else ["(no such file)"]
        )
        check_here.say("\n".join([f"--- {file.name}", *lines[-40:]]))


def build_versions() -> None:
    shutil.rmtree(WORK, ignore_errors=True)
    key = check_update.Key()
    package.pnpm("exec", "electron-vite", "build")
    for version in (OLD, NEW):
        check_here.say(f"Building {version} ...")
        changed, out = WORK / "engine", WORK / "out"
        shutil.copytree(DESKTOP / "dist" / "engine" / TARGET, changed)
        if version == NEW:
            migrations = changed / "python" / "Lib" / "site-packages" / "nx_engine" / "modules"
            text = check_update.MIGRATION.format(number=2, before=1, more="")
            (migrations / "hello" / "migrations" / "hello_0002_test.py").write_text(text, "utf-8")
        engine.write_records(TARGET, changed, version)
        package.build(
            *(TARGET, out, f"--config.extraMetadata.version={version}"),
            env={
                "NX_SIGN": "0",
                "NX_ENGINE_FOLDER": str(changed),
                "NX_UPDATE_TEST_KEY": f"{key.id}:{key.public}",
            },
        )
        (WORK / version).mkdir()
        shutil.move(next(out.glob("*.exe")), WORK / version)
        shutil.rmtree(out)
        shutil.rmtree(changed)
        key.sign(WORK / version, version)


def installer(version: str) -> Path:
    return next((WORK / version).glob("*.exe"))


# --- The app from the outside ------------------------------------------------------------------------------------


def start(computer: Any, version: str) -> None:
    subprocess.Popen(
        [str(computer.program), f"--remote-debugging-port={check_here.PORT}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    got = in_page(
        "return (await nx.engine.state()).status === 'ready' && (await nx.app.info()).version"
    )
    check_here.expect(got == version, f"Version {got} runs instead of {version}.")


def in_page(code: str) -> Any:
    script = str(check_here.BUILD / "in_page.mjs")
    # Node.js writes UTF-8, which is not what Windows expects from a program.
    done = subprocess.run(
        ["node", script, check_here.PORT, code],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    check_here.expect(done.returncode == 0, f"The window did not answer: {done.stdout}")
    return json.loads(done.stdout.splitlines()[-1])


def request(
    method: str, path: str, body: object = None, query: dict[str, str] | None = None
) -> Any:
    """Ask the engine the way the screens do."""
    wanted = json.dumps({"method": method, "path": path, "json": body, "query": query or {}})
    code = f"""
        const answer = await nx.api.request({wanted});
        const text = new TextDecoder().decode(answer.body);
        if (!answer.ok) throw new Error(text);
        return {{ value: text ? JSON.parse(text) : null }};
    """
    return in_page(code)["value"]


def until(done: Callable[[], bool], problem: str) -> None:
    end = time.monotonic() + 180  # Defender looks at each of the 9,000 files.
    while not done():
        check_here.expect(time.monotonic() < end, problem)
        time.sleep(1)


if __name__ == "__main__":
    main()
