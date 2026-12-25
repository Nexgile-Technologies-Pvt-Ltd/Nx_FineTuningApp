"""Stands in for the parts of a Linux desktop that the app talks to: tray, notifications and battery.

For tests only. It needs a D-Bus of its own, so it runs under `dbus-run-session`:

    dbus-run-session -- python linux_desktop.py <notes file> <program> [arguments]

It starts the program, and writes one JSON object a line to the notes file for each thing that the desktop would show.
Commands come on standard input: `click <words>` clicks on the first line of the tray menu with these words, and
`battery <percent>` or `plugged in` changes the power supply. `end` ends the program.

- Tray: https://www.freedesktop.org/wiki/Specifications/StatusNotifierItem/
- Notifications: https://specifications.freedesktop.org/notification-spec/latest/
- Battery: https://upower.freedesktop.org/docs/
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from jeepney import (
    DBusAddress,
    HeaderFields,
    MatchRule,
    MessageType,
    Properties,
    message_bus,
    new_error,
    new_method_call,
    new_method_return,
    new_signal,
)
from jeepney.io.blocking import DBusConnection, open_dbus_connection

WATCHER = "org.kde.StatusNotifierWatcher"
NOTIFICATIONS = "org.freedesktop.Notifications"
UPOWER = "org.freedesktop.UPower"
BATTERY = "/org/freedesktop/UPower/devices/DisplayDevice"
DEVICE = UPOWER + ".Device"


class Desktop:
    """Answers the calls of the app."""

    def __init__(self, notes: Path) -> None:
        self.notes = notes.open("a", encoding="utf-8")
        self.bus = open_dbus_connection("SESSION")
        self.item: DBusAddress | None = None
        self.on_battery = False
        self.level = 100.0
        self.notified = 0
        self.shown = ""
        for name in (WATCHER, NOTIFICATIONS, UPOWER):
            self.bus.send_and_get_reply(message_bus.RequestName(name))
        rule = MatchRule(type="signal", interface="org.freedesktop.DBus", member="NameOwnerChanged")
        self.bus.send_and_get_reply(message_bus.AddMatch(rule))

    def note(self, **values: Any) -> None:
        self.notes.write(json.dumps(values) + "\n")
        self.notes.flush()

    # --- What the app asks ---

    def properties(self, interface: str) -> dict[str, tuple[str, Any]]:
        if interface == WATCHER:
            return {"IsStatusNotifierHostRegistered": ("b", True), "ProtocolVersion": ("i", 0)}
        if interface == UPOWER:
            return {"OnBattery": ("b", self.on_battery), "DaemonVersion": ("s", "1.90.2")}
        if interface == DEVICE:
            return {
                "Type": ("u", 2),
                "IsPresent": ("b", True),
                "PowerSupply": ("b", True),
                "State": ("u", 2 if self.on_battery else 1),
                "Percentage": ("d", self.level),
                "TimeToEmpty": ("x", 0),
                "TimeToFull": ("x", 0),
            }
        return {}

    def answer(self, call: Any) -> None:
        fields = call.header.fields
        member = fields.get(HeaderFields.member)
        interface = fields.get(HeaderFields.interface)
        if call.header.message_type != MessageType.method_call:
            if (
                member == "NameOwnerChanged"
                and self.item
                and call.body[0] == self.item.bus_name
                and not call.body[2]
            ):
                self.item = None
                self.shown = ""
                self.note(tray=None)
            return
        reply = new_error(call, "org.freedesktop.DBus.Error.UnknownMethod")
        if interface == "org.freedesktop.DBus.Properties" and member == "GetAll":
            reply = new_method_return(call, "a{sv}", (self.properties(call.body[0]),))
        elif interface == "org.freedesktop.DBus.Properties" and member == "Get":
            value = self.properties(call.body[0]).get(call.body[1])
            if value:
                reply = new_method_return(call, "v", (value,))
        elif member == "RegisterStatusNotifierItem":
            name = call.body[0]
            sender = fields[HeaderFields.sender]
            path = name if name.startswith("/") else "/StatusNotifierItem"
            owner = sender if name.startswith("/") else name
            self.item = DBusAddress(path, owner, "org.kde.StatusNotifierItem")
            reply = new_method_return(call)
        elif member == "Notify":
            self.notified += 1
            self.note(notification=call.body[3], body=call.body[4])
            reply = new_method_return(call, "u", (self.notified,))
        elif member == "GetCapabilities":
            reply = new_method_return(call, "as", (["body", "actions"],))
        elif member == "GetServerInformation":
            reply = new_method_return(call, "ssss", ("test", "test", "1", "1.2"))
        elif member == "EnumerateDevices":
            reply = new_method_return(call, "ao", ([BATTERY],))
        elif member == "GetDisplayDevice":
            reply = new_method_return(call, "o", (BATTERY,))
        self.bus.send(reply)

    # --- What the desktop does ---

    def set_power(self, on_battery: bool, level: float) -> None:
        self.on_battery, self.level = on_battery, level
        for path, interface in ((BATTERY, DEVICE), ("/org/freedesktop/UPower", UPOWER)):
            address = DBusAddress(path, interface="org.freedesktop.DBus.Properties")
            changed = (interface, self.properties(interface), [])
            self.bus.send(new_signal(address, "PropertiesChanged", "sa{sv}as", changed))

    def ask(self, message: Any) -> Any:
        """Ask the app, and answer what it asks meanwhile."""
        serial = next(self.bus.outgoing_serial)
        self.bus.send(message, serial=serial)
        until = time.monotonic() + 2
        while time.monotonic() < until:
            got = receive(self.bus, 0.5)
            if got is None:
                continue
            if got.header.fields.get(HeaderFields.reply_serial) == serial:
                return got.body if got.header.message_type == MessageType.method_return else None
            self.answer(got)
        return None

    def menu(self) -> list[tuple[int, str]]:
        """Return the lines of the tray menu."""
        assert self.item
        item = Properties(self.item)
        path = self.ask(item.get("Menu"))
        if not path:
            return []
        address = DBusAddress(path[0][1], self.item.bus_name, "com.canonical.dbusmenu")
        self.menu_address = address
        self.ask(new_method_call(address, "AboutToShow", "i", (0,)))
        layout = self.ask(new_method_call(address, "GetLayout", "iias", (0, -1, [])))
        if not layout:
            return []
        lines = []
        for _, (number, properties, _children) in layout[1][2]:
            label = properties.get("label")
            if label:
                lines.append((number, label[1]))
        return lines

    def look_at_tray(self) -> None:
        if not self.item:
            return
        tip = self.ask(Properties(self.item).get("ToolTip"))
        lines = self.menu()
        text = " ".join(part for part in tip[0][1][2:] if part) if tip else ""
        state = json.dumps([text, [label for _, label in lines]])
        if lines and state != self.shown:
            self.shown = state
            self.note(tray=text, menu=[label for _, label in lines])

    def click(self, words: str) -> None:
        if not self.item:
            return
        for number, label in self.menu():
            if words in label:
                event = (number, "clicked", ("i", 0), int(time.time()))
                self.ask(new_method_call(self.menu_address, "Event", "isvu", event))
                return


def receive(bus: DBusConnection, seconds: float) -> Any:
    try:
        return bus.receive(timeout=seconds)
    except TimeoutError:
        return None


def main() -> int:
    desktop = Desktop(Path(sys.argv[1]))
    commands: queue.SimpleQueue[str] = queue.SimpleQueue()
    threading.Thread(
        target=lambda: [commands.put(line.strip()) for line in sys.stdin], daemon=True
    ).start()
    bus = os.environ["DBUS_SESSION_BUS_ADDRESS"]
    program = subprocess.Popen(
        sys.argv[2:], env={**os.environ, "DBUS_SYSTEM_BUS_ADDRESS": bus}, stdin=subprocess.DEVNULL
    )
    looked = 0.0
    while program.poll() is None:
        got = receive(desktop.bus, 0.1)
        if got is not None:
            desktop.answer(got)
        while not commands.empty():
            command, _, rest = commands.get().partition(" ")
            if command == "click":
                desktop.click(rest)
            elif command == "battery":
                desktop.set_power(True, float(rest))
            elif command == "plugged":
                desktop.set_power(False, desktop.level)
            elif command == "end":
                program.terminate()
        if time.monotonic() - looked > 0.5:
            looked = time.monotonic()
            desktop.look_at_tray()
    return program.returncode


if __name__ == "__main__":
    sys.exit(main())
