"""Prints what the organisation has set on this computer, as JSON. The app runs it as a program of its own:

    python -I -B -m nx_engine.modules.desktop.policy

Node and Electron can read neither the registry of Windows nor a property list, and companies often block
`reg.exe`. The app does this at every start, before the engine, so nothing here may import the rest of the engine.
The app checks the values. On Linux it reads its file by itself.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

REGISTRY = r"Software\Policies\Nexgile\Nx FineTuningApp"
"""In HKEY_LOCAL_MACHINE, where only an administrator can write."""
HOSTS = "AllowedHosts"
"""A list of a policy template becomes a key with one value for each line."""
PREFERENCES = Path("/Library/Managed Preferences/com.nexgile.nxfinetuning.plist")
"""macOS writes it from a configuration profile for the computer. Only root can change it."""


def from_registry() -> dict[str, Any]:
    if sys.platform != "win32":
        raise NotImplementedError
    import winreg

    def values_of(path: str) -> list[tuple[str, Any]]:
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path)
        except FileNotFoundError:
            return []
        with key:
            _, count, _ = winreg.QueryInfoKey(key)
            return [winreg.EnumValue(key, index)[:2] for index in range(count)]

    found = dict(values_of(REGISTRY))
    # An empty key is what stays when the organisation takes the list back.
    if hosts := values_of(rf"{REGISTRY}\{HOSTS}"):
        found[HOSTS] = [value for _, value in hosts]
    return found


def from_property_list(file: Path = PREFERENCES) -> dict[str, Any]:
    import plistlib

    try:
        with file.open("rb") as opened:
            found = plistlib.load(opened)
    except FileNotFoundError:
        return {}
    if not isinstance(found, dict):
        raise TypeError("not a dictionary")
    return found


def main() -> None:
    answer: dict[str, Any]
    try:
        answer = {"values": from_registry() if sys.platform == "win32" else from_property_list()}
    except Exception as error:
        answer = {"unreadable": type(error).__name__}
    # A kind of value that no setting has, such as a date, becomes one that no check accepts.
    sys.stdout.write(json.dumps(answer, default=lambda _: {}))


if __name__ == "__main__":
    main()
