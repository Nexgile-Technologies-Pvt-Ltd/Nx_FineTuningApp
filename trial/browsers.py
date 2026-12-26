"""Open the check page of an evidence pack in the browsers of this computer (#160).

A trial for GitHub's computers, on the branch of one developer. It never goes to `main`.

It does what a person without the app would do: open `check_evidence.html` from the disk, choose the
pack, then the pack with one changed byte, then unpack the pack and open the page in it. It talks to
the browser's own driver with the WebDriver protocol, https://www.w3.org/TR/webdriver2/.
"""

from __future__ import annotations

import base64
import functools
import http.server
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent / "evidence-check"
OUT = Path(sys.argv[1]).resolve()
ELEMENT = "element-6066-11e4-a52e-4f735466cecf"
NOBODY = "127.0.0.1:9"  # Nothing listens there, so a page that needs a network fails.
EXE = ".exe" if os.name == "nt" else ""
PORT = 4680
SERVED = 4670


def driver(variable: str, name: str) -> list[str]:
    return [str(Path(os.environ[variable]) / f"{name}{EXE}")] if variable in os.environ else []


BROWSERS: dict[str, tuple[list[str], dict[str, Any]]] = {
    "chrome": (
        driver("CHROMEWEBDRIVER", "chromedriver"),
        {"goog:chromeOptions": {"args": ["--headless=new", f"--proxy-server=http://{NOBODY}"]}},
    ),
    "edge": (
        driver("EDGEWEBDRIVER", "msedgedriver"),
        {
            "browserName": "MicrosoftEdge",
            "ms:edgeOptions": {"args": ["--headless=new", f"--proxy-server=http://{NOBODY}"]},
        },
    ),
    "firefox": (
        driver("GECKOWEBDRIVER", "geckodriver"),
        {
            "moz:firefoxOptions": {"args": ["-headless"]},
            "proxy": {"proxyType": "manual", "httpProxy": NOBODY, "sslProxy": NOBODY},
        },
    ),
    "safari": (
        ["/usr/bin/safaridriver"] if sys.platform == "darwin" else [],
        {"browserName": "safari"},
    ),
}


class Browser:
    def __init__(self, port: int, wants: dict[str, Any]) -> None:
        self.base = f"http://127.0.0.1:{port}"
        self.here = ""
        made = self.ask("POST", "/session", {"capabilities": {"alwaysMatch": wants}})
        self.here = f"/session/{made['sessionId']}"
        self.about = made["capabilities"]
        self.served: Path | None = None

    def ask(self, method: str, path: str, body: Any = None) -> Any:
        data = json.dumps(body if body is not None else {}).encode() if method == "POST" else None
        request = urllib.request.Request(
            self.base + self.here + path,
            data,
            {"Content-Type": "application/json; charset=utf-8"},
            method=method,
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=120) as answer:
                return json.load(answer)["value"]
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"{method} {path}: {error.read().decode()[:900]}") from None

    def open(self, file: Path) -> None:
        address = file.as_uri()
        if self.served:
            address = f"http://localhost:{SERVED}/{file.relative_to(self.served).as_posix()}"
        self.ask("POST", "/url", {"url": address})

    def find(self, css: str) -> str:
        return str(self.ask("POST", "/element", {"using": "css selector", "value": css})[ELEMENT])

    def type(self, css: str, text: str) -> None:
        self.ask("POST", f"/element/{self.find(css)}/value", {"text": text})

    def run(self, script: str) -> Any:
        return self.ask("POST", "/execute/sync", {"script": script, "args": []})

    def picture(self, file: Path) -> None:
        file.write_bytes(base64.b64decode(self.ask("GET", "/screenshot")))


def says(browser: Browser, wanted: str) -> str:
    """Wait until the page gives this answer, and return all of it."""
    text = ""
    for _ in range(100):
        text = browser.run(
            "const box = document.getElementById('result'); return box.hidden ? '' : box.innerText"
        )
        if wanted in text:
            return text
        time.sleep(0.1)
    raise AssertionError(f"The page should say “{wanted}”. It says: “{text}”")


def one(name: str, port: int) -> str:
    command, wants = BROWSERS[name]
    # Safari's driver takes the port in another form than the others.
    ports = ["--port", str(port)] if name in ("firefox", "safari") else [f"--port={port}"]
    log = (OUT / f"{name}-driver.txt").open("wb")
    program = subprocess.Popen([*command, *ports], stdout=log, stderr=log)
    try:
        time.sleep(3)
        browser = Browser(port, wants)
        try:
            return look(browser, name)
        finally:
            browser.ask("DELETE", "")
    finally:
        program.terminate()


CONTENT = """
return {title: document.title, heads: [...document.querySelectorAll('h1,h2')].map(it => it.innerText),
 words: document.body.innerText.split(/\\s+/).length, tables: document.querySelectorAll('table').length,
 charts: [...document.querySelectorAll('svg')].filter(it => it.getBoundingClientRect().height > 20).length,
 wide: document.documentElement.scrollWidth - document.documentElement.clientWidth,
 loaded: performance.getEntriesByType('resource').map(it => it.name)}"""
STATE = """return {url: location.href, title: document.title, ready: document.readyState,
 secure: isSecureContext, subtle: Boolean(globalThis.crypto && crypto.subtle), length: document.documentElement.outerHTML.length}"""


def safari_from_disk() -> None:
    """Open both pages the way a person does, with `open`, and take a picture of the screen."""
    with zipfile.ZipFile(HERE / "sample-evidence-pack.zip") as pack:
        pack.extractall(OUT / "unpacked")
    for number, file in enumerate([HERE / "check_evidence.html", OUT / "unpacked/evidence.html"]):
        subprocess.run(["/usr/bin/open", "-a", "Safari", str(file)], check=False)
        time.sleep(12)
        subprocess.run(["/usr/sbin/screencapture", "-x", str(OUT / f"safari-disk-{number}.png")], check=False)


PARTS = """
const [text, done] = arguments;
const bytes = Uint8Array.from(atob(text), (it) => it.charCodeAt(0));
const said = {};
const go = async (name, step) => {
  try { said[name] = String(await step()); }
  catch (error) { said[name] = `${error?.name}: ${error?.message}`; }
};
(async () => {
  const [file] = document.getElementById("file").files;
  await go("file", () => `${file.name}, ${file.size} bytes`);
  await go("read the chosen file", async () => (await file.arrayBuffer()).byteLength);
  await go("hash", async () => hex(await crypto.subtle.digest("SHA-256", bytes)));
  const [, purpose, key, signature] = PATTERN.exec(String.fromCharCode(...bytes.subarray(-256)));
  let ready;
  await go("import the key", async () => {
    ready = await crypto.subtle.importKey("raw", unhex(key), { name: "Ed25519" }, false, ["verify"]);
    return ready.type;
  });
  await go("verify", () => crypto.subtle.verify({ name: "Ed25519" }, ready, unhex(signature), bytes));
  await go("check", async () => JSON.stringify(await check(bytes)));
  done(said);
})();
"""
CHOOSE = """
const [text, name] = arguments;
const bytes = Uint8Array.from(atob(text), (it) => it.charCodeAt(0));
const given = new DataTransfer();
given.items.add(new File([bytes], name, { type: "application/zip" }));
const input = document.getElementById("file");
input.files = given.files;
input.dispatchEvent(new Event("change", { bubbles: true }));
"""


def parts(browser: Browser, page: Path) -> None:
    """Which part of the check does this browser refuse? And the same pack without the driver's way
    to choose a file, which may hand over one that the page is not allowed to read."""
    browser.open(page)
    pack = HERE / "sample-evidence-pack.zip"
    browser.type("#file", str(pack))
    time.sleep(2)
    text = base64.b64encode(pack.read_bytes()).decode()
    print("   parts:", browser.ask("POST", "/execute/async", {"script": PARTS, "args": [text]}))
    for file in (pack, HERE / "sample-evidence-pack-one-byte-changed.zip"):
        browser.open(page)
        text = base64.b64encode(file.read_bytes()).decode()
        browser.ask("POST", "/execute/sync", {"script": CHOOSE, "args": [text, file.name]})
        time.sleep(2)
        said = browser.run("return document.getElementById('result').innerText")
        print(f"   {file.name}: {said!r}")
        browser.picture(OUT / f"safari-{file.stem}.png")
    browser.open(page.parent.parent / "unpacked/evidence.html")
    print("   evidence.html:", browser.run(CONTENT))
    browser.picture(OUT / "safari-content.png")


def look(browser: Browser, name: str) -> str:
    about = f"{browser.about['browserName']} {browser.about['browserVersion']}"
    page = HERE / "check_evidence.html"
    if name == "safari":
        browser.open(page)
        time.sleep(3)
        state = browser.run(STATE)
        print(f"   safari from the disk: {state}")
        browser.picture(OUT / "safari-0-file.png")
        if "Check" not in state["title"]:
            shutil.copytree(HERE, OUT / "evidence-check", dirs_exist_ok=True)
            page = OUT / "evidence-check/check_evidence.html"
            handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(OUT))
            server = http.server.ThreadingHTTPServer(("localhost", SERVED), handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            browser.served = OUT
            browser.open(page)
            time.sleep(3)
            print(f"   safari from a server on this computer: {browser.run(STATE)}")

    if name == "safari":
        parts(browser, page)
    browser.open(page)
    browser.type("#file", str(HERE / "sample-evidence-pack.zip"))
    good = says(browser, "This evidence pack is exactly as signed")
    browser.picture(OUT / f"{name}-1-good.png")
    key = re.search(r"Key: ([0-9A-F ]{64,})", good)
    assert key, good
    browser.type("#key", key[1].strip())
    says(browser, "The key is the one that you expect")
    browser.type("#key", "0")
    says(browser, "It was signed with another key")

    browser.open(page)
    browser.type("#file", str(HERE / "sample-evidence-pack-one-byte-changed.zip"))
    says(browser, "This is not the file that was signed")
    browser.picture(OUT / f"{name}-2-changed.png")

    # What a person does next: unpack the ZIP file, and open the page in it.
    folder = OUT / "unpacked"
    with zipfile.ZipFile(HERE / "sample-evidence-pack.zip") as pack:
        pack.extractall(folder)
    browser.open(folder / "evidence.html")
    seen = browser.run(CONTENT)
    browser.picture(OUT / f"{name}-3-content.png")
    assert seen["heads"] and seen["words"] > 200 and seen["tables"], seen
    assert seen["loaded"] == [], f"The page asked for more files: {seen['loaded']}"
    return f"{about}: " + json.dumps(seen, ensure_ascii=False)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    print(f"{platform.platform()}, {platform.machine()}")
    failed = 0
    for number, (name, (command, _)) in enumerate(BROWSERS.items()):
        if not command or not Path(command[0]).exists():
            print(f"-- {name}: not on this computer")
            continue
        try:
            print(f"ok {name}: {one(name, PORT + number)}")
        except (AssertionError, RuntimeError, OSError) as error:
            failed += 1
            print(f"FAILED {name}: {error}")
    if sys.platform == "darwin":
        safari_from_disk()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
