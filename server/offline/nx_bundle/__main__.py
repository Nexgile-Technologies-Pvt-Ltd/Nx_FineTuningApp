"""The commands of the tool: `python3 nx-bundle.pyz --help`."""

from __future__ import annotations

import argparse
import getpass
import io
import json
import re
import sys
import time
from collections.abc import Mapping, Sequence
from importlib import resources
from pathlib import Path

from .bundle import Bundle, BundleError, open_bundle, verify
from .parts import join, split
from .registry import Registry, images

VALUES = "offline-values.yaml"
_UNITS = {"MB": 10**6, "GB": 10**9, "TB": 10**12}


class Bar:
    """Says how far a step is: at most once a second, and at its end."""

    def __init__(self) -> None:
        self._last, self._what = 0.0, ""

    def __call__(self, what: str, done: int, total: int) -> None:
        now = time.monotonic()
        if what == self._what and now - self._last < 1 and done < total:
            return
        self._last, self._what = now, what
        percent = 100 * done // total if total else 100
        end = "" if sys.stderr.isatty() else "\n"
        start = "\r" if sys.stderr.isatty() else ""
        print(
            f"{start}{what}: {percent} % of {total / 1e9:.1f} GB  ",
            end=end,
            file=sys.stderr,
            flush=True,
        )


def trusted_keys() -> Mapping[str, str]:
    """The keys that sign our releases. The build puts them into the tool."""
    try:
        text = resources.files(__package__).joinpath("keys.json").read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    return {it["id"]: it["ed25519"] for it in json.loads(text)["keys"] if it["role"] != "withdrawn"}


def size_of(text: str) -> int:
    """Read `4GB`, `700 MB` and the like."""
    found = re.fullmatch(r"(\d+(?:\.\d+)?) ?(MB|GB|TB)", text.strip(), re.IGNORECASE)
    if not found:
        raise argparse.ArgumentTypeError("write a size such as 4GB or 700MB")
    return int(float(found[1]) * _UNITS[found[2].upper()])


def main(arguments: Sequence[str] | None = None) -> int:
    """Run a command. Returns 0 when it worked."""
    for stream in (sys.stdout, sys.stderr):
        # Windows writes to a file or a pipe in an old code page, which lacks many letters.
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    given = _parser().parse_args(arguments)
    try:
        given.run(given)
    except BundleError as error:
        print(f"\n{error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped. Nothing is broken: start the same command again.", file=sys.stderr)
        return 130
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nx-bundle", description="Brings the team server into a network without internet."
    )
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    def command(name: str, run: object, text: str) -> argparse.ArgumentParser:
        one = commands.add_parser(name, help=text, description=text)
        one.set_defaults(run=run)
        return one

    test = argparse.ArgumentParser(add_help=False)
    test.add_argument(
        "--allow-test-build", action="store_true", help="accept a bundle that nobody signed"
    )

    one = command("join", _join, "Check the parts, and put them together.")
    one.add_argument("parts", type=Path, nargs="+", help="the folders with the parts")
    one.add_argument("--to", type=Path, required=True, help="a new folder for the bundle")

    for name, run, text in (
        ("verify", _verify, "Check the signature and every file."),
        ("split", _split, "Cut a bundle into parts for smaller disks."),
        ("load", _load, "Check the bundle, then put its images into your registry."),
    ):
        one = commands.add_parser(name, help=text, description=text, parents=[test])
        one.set_defaults(run=run)
        one.add_argument("bundle", type=Path, help="the folder of the bundle")
        if name == "split":
            one.add_argument(
                "--size", type=size_of, required=True, help="the size of a part, such as 4GB"
            )
            one.add_argument("--to", type=Path, required=True, help="a new folder for the parts")
        if name == "load":
            one.add_argument("--registry", required=True, help="such as registry.example.com/ai")
            one.add_argument("--user", default="", help="the name for the sign-in")
            one.add_argument(
                "--password-file",
                type=Path,
                help="a file with the password. Without it, you are asked",
            )
            one.add_argument(
                "--ca", type=Path, help="the certificate authority of your company, in PEM"
            )
            one.add_argument(
                "--plain-http", action="store_true", help="the registry has no encryption"
            )
    return parser


def _open(given: argparse.Namespace) -> Bundle:
    bundle = open_bundle(given.bundle, trusted_keys(), allow_test=given.allow_test_build)
    signed = f"signed with {bundle.key}" if bundle.key else "a TEST BUILD, not signed"
    print(
        f"Bundle {bundle.version}, {len(bundle.files)} files, {bundle.size / 1e9:.1f} GB, {signed}."
    )
    return bundle


def _verify(given: argparse.Namespace) -> None:
    verify(_open(given), Bar())
    print("\nEvery file is the one that was packed.")


def _split(given: argparse.Namespace) -> None:
    bundle = _open(given)
    verify(bundle, Bar())
    parts = split(bundle, given.to, given.size, Bar())
    print(
        f"\n{len(parts)} parts are in {given.to}. Copy all of them, with parts.json and this tool."
    )


def _join(given: argparse.Namespace) -> None:
    join(given.parts, given.to, Bar())
    print(f"\nThe bundle is in {given.to}. Next: nx-bundle verify {given.to}")


def _load(given: argparse.Namespace) -> None:
    password = ""
    if given.password_file:
        password = given.password_file.read_text(encoding="utf-8").strip("\r\n")
    elif given.user:
        password = getpass.getpass(f"Password of {given.user}: ")
    registry = Registry(
        given.registry,
        user=given.user,
        password=password,
        ca_file=given.ca,
        plain_http=given.plain_http,
    )
    registry.check()
    bundle = _open(given)
    verify(bundle, Bar())
    for image in images(bundle.folder):
        print(f"\n{registry.push(bundle.folder, image, Bar())}")
    lines = [
        f"# For `helm install`: the images of the bundle {bundle.version} in {given.registry}.",
        "image:",
        f"  repository: {given.registry.strip('/')}/nx-server",
        f"  tag: {json.dumps(bundle.data['images']['server']['tag'])}",
        f"  digest: {bundle.data['images']['server']['digest']}",
    ]
    if more := bundle.data["images"].get("models"):
        name = f"{given.registry.strip('/')}/{more['repository']}:{more['tag']}@{more['digest']}"
        lines += ["offline:", f"  image: {name}"]
    Path(VALUES).write_text("\n".join(lines) + "\n", encoding="utf-8")
    chart = bundle.folder / bundle.data["chart"]
    print(f"\nAll images are in {given.registry}. Next, with your own values:")
    print(f"  helm upgrade --install nx {chart} -f {VALUES} -f my-values.yaml")


if __name__ == "__main__":
    sys.exit(main())
