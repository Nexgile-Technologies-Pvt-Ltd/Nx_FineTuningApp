"""What the organisation has set, read from macOS and from the registry of Windows."""

from __future__ import annotations

import datetime
import json
import plistlib
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from nx_engine.modules.desktop import policy


@pytest.fixture
def printed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> Any:
    def run(content: bytes | None) -> Any:
        file = tmp_path / "com.nexgile.nxfinetuning.plist"
        if content is not None:
            file.write_bytes(content)
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(policy.from_property_list, "__defaults__", (file,))
        policy.main()
        return json.loads(capsys.readouterr().out)

    return run


@pytest.mark.parametrize("kind", [plistlib.FMT_BINARY, plistlib.FMT_XML])
def test_a_property_list_of_macos_is_read(printed: Any, kind: plistlib.PlistFormat) -> None:
    said = {"UpdateMode": "ask", "UpdateDelayDays": 14, "AllowedHosts": ["münchen.example"]}
    assert printed(plistlib.dumps(said, fmt=kind)) == {"values": said}


def test_no_profile_means_that_nothing_is_set(printed: Any) -> None:
    assert printed(None) == {"values": {}}


@pytest.mark.parametrize("content", [b"<plist>", b"", plistlib.dumps(["a", "list"])])
def test_a_broken_profile_is_no_missing_one(printed: Any, content: bytes) -> None:
    assert list(printed(content)) == ["unreadable"]


def test_a_value_that_no_setting_has_stays_one_that_is_wrong(printed: Any) -> None:
    said = {"UpdateMode": datetime.datetime(2026, 1, 1), "BackupFolder": b"\x00"}
    assert printed(plistlib.dumps(said)) == {"values": {"UpdateMode": {}, "BackupFolder": {}}}


class Registry:
    """As much of `winreg` as the program uses. The real one was tried with Wine (docs/decisions/E03.9.md)."""

    HKEY_LOCAL_MACHINE = "HKLM"

    def __init__(self, keys: dict[str, list[tuple[str, Any]]]) -> None:
        self.keys = keys

    def OpenKey(self, root: str, path: str) -> Any:
        assert root == "HKLM"
        if path not in self.keys:
            raise FileNotFoundError(path)
        return _Key(values=self.keys[path])

    def QueryInfoKey(self, key: Any) -> tuple[int, int, int]:
        return 0, len(key.values), 0

    def EnumValue(self, key: Any, index: int) -> tuple[str, Any, int]:
        name, value = key.values[index]
        return name, value, 1


class _Key(SimpleNamespace):
    def __enter__(self) -> _Key:
        return self

    def __exit__(self, *_: object) -> None: ...


@pytest.mark.parametrize(
    ("keys", "said"),
    [
        ({}, {}),
        (
            {
                policy.REGISTRY: [("UpdateMode", "off"), ("UpdateDelayDays", 7)],
                rf"{policy.REGISTRY}\AllowedHosts": [("1", "a.example"), ("2", "b.example:8443")],
            },
            {
                "UpdateMode": "off",
                "UpdateDelayDays": 7,
                "AllowedHosts": ["a.example", "b.example:8443"],
            },
        ),
        # What stays when the organisation takes everything back.
        ({policy.REGISTRY: [], rf"{policy.REGISTRY}\AllowedHosts": []}, {}),
        # A list that somebody wrote as one value of several lines.
        ({policy.REGISTRY: [("AllowedHosts", ["a.example"])]}, {"AllowedHosts": ["a.example"]}),
    ],
)
def test_the_registry_of_windows_is_read(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    keys: dict[str, list[tuple[str, Any]]],
    said: dict[str, Any],
) -> None:
    monkeypatch.setitem(sys.modules, "winreg", Registry(keys))  # type: ignore[arg-type]
    monkeypatch.setattr(sys, "platform", "win32")
    policy.main()
    assert json.loads(capsys.readouterr().out) == {"values": said}


def test_the_program_loads_nothing_of_the_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app waits for it at each start."""
    source = Path(policy.__file__).read_text(encoding="utf-8")
    assert "nx_engine" not in source.split('"""', 2)[2]
