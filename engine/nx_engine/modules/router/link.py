"""Starts the gateway, finds it again, and keeps the two sides in step.

The gateway is a process of its own. It stays when the engine crashes, so the next
engine looks for it first. All calls go from the engine to the gateway.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import httpx
import psutil
from nx_gateway.settings import Bundle, version

from nx_engine.contracts.router import GatewayState, GatewayStatus, PausedModel, RouterError
from nx_engine.core import gateways

log = logging.getLogger(__name__)


def _not_our_own_calls(record: logging.LogRecord) -> bool:
    return "/control/" not in record.getMessage()


# This module asks the gateway every few seconds. A line for each call hides the others.
logging.getLogger("httpx").addFilter(_not_our_own_calls)

START_SECONDS = 20.0
CALL_SECONDS = 5.0
ASK_SECONDS = 7500.0
#: While nothing happens, one call waits this long at the gateway for new entries.
WAIT_SECONDS = 20.0
#: Entries are fetched in groups, about once a second.
GROUP_SECONDS = 0.5
#: How often the engine looks if another module changed something that the gateway needs.
REFRESH_SECONDS = 5.0
RESTART_WAITS = (0.5, 1.0, 2.0, 5.0, 10.0, 30.0)
MAX_LOG_BYTES = 5_000_000

_KEEPS_TRYING = "The app keeps trying. If this stays, create a diagnostics file for support."


class EntryStore(Protocol):
    """Keeps the gateway's entries. It must have stored them when it returns."""

    def position(self) -> tuple[str | None, int]:
        """The gateway instance of the last stored entry, and its number."""
        ...

    def store(self, instance: str, entries: Sequence[Mapping[str, Any]]) -> None: ...


@dataclass(frozen=True, slots=True)
class LinkOptions:
    folder: Path
    token: str
    environment: Mapping[str, str]
    client: Callable[[], httpx.Client]
    """Makes an HTTP client for a process of this app on this computer."""


class GatewayUnreachableError(Exception):
    """The gateway does not run, or does not answer."""


class NoGatewayError(RouterError):
    """The same, for a person who waits for an answer."""

    code = "router.gateway_unreachable"
    status = 503
    next_step = "Look at the state of the gateway on the router screen, then start again."


class ModelGaveNoAnswerError(RouterError):
    """The model may not answer, or it failed."""

    status = 502

    def __init__(self, code: str, detail: str, next_step: str) -> None:
        super().__init__(detail, next_step=next_step)
        self.code = code


class GatewayLink:
    def __init__(
        self,
        options: LinkOptions,
        *,
        build: Callable[[], Bundle],
        entries: EntryStore,
        take_copies: Callable[[Mapping[str, Any]], None],
    ) -> None:
        self._options = options
        self._build = build
        self._entries = entries
        self._take_copies = take_copies
        self._copies_read: tuple[str, int] | None = None
        self._lock = threading.RLock()
        """Held while the gateway is started or gets new settings."""
        self._stop = threading.Event()
        self._look_now = threading.Event()
        """Set when the settings could have changed, so that nobody waits for the next look."""
        self._threads: list[threading.Thread] = []
        self._address: str | None = None
        self._pid: int | None = None
        self._sent: str | None = None
        self._revision = 0
        self._problem: str | None = None
        self._store_problem: str | None = None
        """Why the entries cannot be stored in the workspace now."""
        self._call = options.client()

    # Start and stop

    def start(self) -> None:
        """Returns at once. The work happens in the background."""
        with self._lock:
            if self._threads or self._stop.is_set():
                return
            for work in (self._keep_running, self._fetch_entries, self._fetch_copies):
                thread = threading.Thread(target=work, name=f"router{work.__name__}", daemon=True)
                self._threads.append(thread)
                thread.start()

    def stop(self, *, stop_gateway: bool = True, drain_seconds: float = 5.0) -> None:
        self._stop.set()
        self._look_now.set()
        with self._lock:
            # When the gateway is starting right now, wait for it. Else it would stay behind.
            address, pid = self._address, self._pid
        if stop_gateway and address is not None and pid is not None:
            try:
                self._request("POST", "/control/stop", json={"drain_seconds": drain_seconds})
                psutil.Process(pid).wait(timeout=drain_seconds + 5)
            except (GatewayUnreachableError, psutil.NoSuchProcess):
                pass
            except psutil.TimeoutExpired:
                _end(pid)
        for thread in self._threads:
            thread.join(timeout=CALL_SECONDS)
        self._call.close()

    # What the service uses

    def push(self) -> None:
        """Send the settings now, if they changed. When this returns, the gateway uses
        them for every new request. Raises GatewayUnreachableError."""
        with self._lock:
            if self._address is None:
                raise GatewayUnreachableError(self._problem or "The gateway is starting.")
            self._push(force=False)

    def look_now(self) -> None:
        """Returns at once. Many calls close together lead to one or two looks."""
        self._look_now.set()

    @staticmethod
    def not_started(port: int, network_access: bool, has_agents: bool) -> GatewayStatus:
        reason = "The gateway starts with your first agent."
        next_step = "Add the program that asks for answers as an agent."
        if has_agents:
            reason = "The gateway is not started yet."
            next_step = "Open the router screen. The app starts the gateway then."
        return GatewayStatus(
            state=GatewayState.STOPPED,
            address=address_for_agents(port),
            reason=reason,
            next_step=next_step,
            network_access=network_access,
        )

    def status(self, port: int, network_access: bool) -> GatewayStatus:
        address = address_for_agents(port)
        try:
            found = self.raw_status()
        except GatewayUnreachableError:
            if self._stop.is_set():
                state, reason, step = GatewayState.STOPPED, "The gateway has stopped.", None
            elif self._problem is None:
                state, reason, step = GatewayState.STARTING, "The gateway is starting.", None
            else:
                state, reason = GatewayState.FAILED, self._problem
                step = _KEEPS_TRYING
            return GatewayStatus(
                state=state,
                address=address,
                reason=reason,
                next_step=step,
                network_access=network_access,
            )
        # It answers requests, and still something can be wrong with the latest settings.
        problem = self._problem
        state, reason = GatewayState(found["state"]), problem or found["reason"]
        if found.get("waits_for_keys") and state is GatewayState.RUNNING and problem is None:
            state, reason = GatewayState.STARTING, "The gateway gets the keys of the models."
        return GatewayStatus(
            state=state,
            address=address,
            reason=reason,
            next_step=_KEEPS_TRYING if problem else found["next_step"],
            network_access=found["network_access"],
            added_ms_p50=found["added_ms_p50"],
            added_ms_p95=found["added_ms_p95"],
            measured_requests=found["measured_requests"],
            waiting_entries=found["waiting_entries"],
            lost_entries=found["lost_entries"],
            log_problem=self._log_problem(found["log_problem"]),
            paused_models=tuple(
                PausedModel(
                    target_id=pause["target_id"],
                    error_code=pause["error_code"],
                    errors_in_a_row=pause["errors"],
                    next_trial_at=datetime.now(UTC) + timedelta(seconds=pause["seconds"]),
                )
                for pause in found["paused_models"]
            ),
        )

    def _log_problem(self, at_the_gateway: str | None) -> str | None:
        """Requests go on, and still a person should know that the log is at risk."""
        if self._store_problem is not None:
            return (
                "The decision log cannot be stored in the workspace. "
                f"Its entries wait at the gateway. {self._store_problem}"
            )
        if at_the_gateway is not None:
            return (
                "The gateway cannot write new log entries to the disk "
                f"({at_the_gateway}). They wait in memory until the app has stored them."
            )
        return None

    def raw_status(self) -> dict[str, Any]:
        """What the gateway says about itself. Raises GatewayUnreachableError."""
        found: dict[str, Any] = self._request("GET", "/control/status")
        return found

    def ask(self, target_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Ask one model a question of the app itself. The text is not in the log. It can take
        minutes. Raises ModelGaveNoAnswerError and GatewayUnreachableError."""
        body = {"target_id": target_id, "payload": dict(payload)}
        # The gateway has the time limit of the policy. This one only counts when it hangs.
        answer = self._send("POST", "/control/ask", json=body, timeout=ASK_SECONDS)
        found: dict[str, Any] = answer.json()
        if isinstance(error := found.get("error"), dict):
            words = str(error["message"]).removesuffix(f" {error['next_step']}")
            raise ModelGaveNoAnswerError(error["code"], words, error["next_step"])
        if answer.status_code != 200:
            raise GatewayUnreachableError("The gateway belongs to another start of the app.")
        return found

    def take_shadow_texts(self, most: int) -> list[dict[str, Any]]:
        """Questions with their two answers, to be scored. The gateway forgets them now."""
        body = {"most": most}
        found: list[dict[str, Any]] = self._request("POST", "/control/shadows/take", json=body)[
            "texts"
        ]
        return found

    # In the background

    def _keep_running(self) -> None:
        failures = 0
        while not self._stop.is_set():
            self._look_now.clear()
            try:
                with self._lock:
                    if self._stop.is_set():
                        return
                    if not self._alive():
                        self._find_or_start()
                    self._push(force=False)
                self._problem = None
                failures = 0
            except Exception as error:
                # Whatever it is, agents wait for the gateway. So say it, and try again.
                self._problem = _in_words(error)
                log.warning("The gateway is not ready: %s", self._problem)
                if not isinstance(error, GatewayUnreachableError | GatewayStartError):
                    log.exception("Unexpected error while keeping the gateway running")
                wait = RESTART_WAITS[min(failures, len(RESTART_WAITS) - 1)]
                failures += 1
                # News does not make a gateway start sooner that could not start just now.
                self._stop.wait(wait)
                continue
            if not self._stop.is_set():
                self._look_now.wait(REFRESH_SECONDS)

    def _fetch_entries(self) -> None:
        while not self._stop.is_set():
            try:
                more = self._fetch_once()
            except GatewayUnreachableError:
                self._stop.wait(1.0)
            except Exception as error:
                # They stay at the gateway until they are stored, and it counts them.
                if self._store_problem is None:
                    log.exception("The entries of the gateway could not be stored")
                self._store_problem = getattr(error, "detail", None) or "Look at the log file."
                self._stop.wait(2.0)
            else:
                self._store_problem = None
                if not more:
                    self._stop.wait(GROUP_SECONDS)

    def _fetch_once(self) -> bool:
        instance, number = self._entries.position()
        query = {"instance": instance or "", "after": number, "wait": WAIT_SECONDS}
        found = self._request(
            "GET", "/control/entries", params=query, timeout=WAIT_SECONDS + CALL_SECONDS
        )
        if found["entries"]:
            self._entries.store(found["instance"], found["entries"])
        return bool(found["waiting"])

    def _fetch_copies(self) -> None:
        """Requests with their texts, for `traces`. An error here says its type only, because
        a message could hold a text."""
        while not self._stop.is_set():
            try:
                more = self._fetch_copies_once()
            except GatewayUnreachableError:
                self._stop.wait(1.0)
            except Exception as error:
                log.error("Copies for `traces` could not be handed over: %s", type(error).__name__)
                self._copies_read = None  # They come again. `traces` knows those that it has.
                self._stop.wait(5.0)
            else:
                if not more:
                    self._stop.wait(GROUP_SECONDS)

    def _fetch_copies_once(self) -> bool:
        instance, number = self._copies_read or ("", 0)
        query = {"instance": instance, "after": number, "wait": WAIT_SECONDS}
        found = self._request(
            "GET", "/control/copies", params=query, timeout=WAIT_SECONDS + CALL_SECONDS
        )
        if found["copies"] or found["not_given"]:
            self._take_copies(found)
        self._copies_read = found["instance"], found["last"]
        return bool(found["waiting"])

    # The process

    def _alive(self) -> bool:
        if self._address is None:
            return False
        try:
            self.raw_status()
        except GatewayUnreachableError:
            self._address = self._pid = self._sent = None
            return False
        return True

    def _find_or_start(self) -> None:
        door = gateways.door()
        if door is not None:
            # On a team server the gateways have pods of their own, and this door leads to them.
            self._address = door.address
            self._revision = self.raw_status()["settings_revision"]
            return
        state = _read_state(self._options.folder)
        if state is not None:
            self._address = f"http://127.0.0.1:{state['control_port']}"
            try:
                found = self.raw_status()
                if found["version"] == version():
                    self._pid, self._revision = found["pid"], found["settings_revision"]
                    log.info("Found the running gateway again")
                    return
                # After an update of the app, the old gateway must not go on.
                self._request("POST", "/control/stop", json={"drain_seconds": 5})
                psutil.Process(found["pid"]).wait(timeout=10)
            except (GatewayUnreachableError, psutil.Error):
                _end(state["pid"])
            self._address = None
        self._start_process()

    def _start_process(self) -> None:
        folder = self._options.folder
        folder.mkdir(parents=True, exist_ok=True)
        errors = folder / "gateway.log"
        if errors.exists() and errors.stat().st_size > MAX_LOG_BYTES:
            errors.replace(folder / "gateway.old.log")
        own_group: dict[str, Any] = {"start_new_session": True}
        if sys.platform == "win32":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            own_group = {"creationflags": flags}
        with errors.open("ab") as error_file:
            process = subprocess.Popen(
                [sys.executable, "-I", "-m", "nx_gateway"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=error_file,
                env=dict(self._options.environment),
                **own_group,
            )
        assert process.stdin is not None
        assert process.stdout is not None
        first = json.dumps({"token": self._options.token, "folder": str(folder)}) + "\n"
        late = threading.Timer(START_SECONDS, process.kill)
        late.start()
        try:
            process.stdin.write(first.encode())
            process.stdin.close()
            state = json.loads(process.stdout.readline())
        except (OSError, ValueError):
            process.kill()
            raise GatewayStartError("The gateway did not start.") from None
        finally:
            late.cancel()
            process.stdout.close()
        # Collect the process when it ends, so that it does not stay as a dead entry.
        threading.Thread(target=process.wait, daemon=True).start()
        self._address = f"http://127.0.0.1:{state['control_port']}"
        self._pid, self._revision, self._sent = process.pid, 0, None

    # Calls

    def _push(self, *, force: bool) -> None:
        bundle = self._build()
        secrets = {name: value.get_secret_value() for name, value in bundle.secrets.items()}
        settings = bundle.settings.model_dump(mode="json", by_alias=True)
        content = json.dumps([settings, secrets], sort_keys=True)
        if content == self._sent and not force:
            return
        self._revision += 1
        body = {"settings": settings | {"revision": self._revision}, "secrets": secrets}
        answer = self._request("PUT", "/control/settings", json=body)
        self._sent = content
        if not answer["saved"]:
            log.warning("The gateway uses the new settings but could not store them")

    def _request(self, method: str, path: str, **options: Any) -> dict[str, Any]:
        answer = self._send(method, path, **options)
        if answer.status_code == 422:
            raise SettingsNotTakenError(answer.json()["detail"])
        if answer.status_code != 200:
            raise GatewayUnreachableError("The gateway belongs to another start of the app.")
        found: dict[str, Any] = answer.json()
        return found

    def _send(self, method: str, path: str, **options: Any) -> httpx.Response:
        address = self._address
        if address is None:
            raise GatewayUnreachableError(self._problem or "The gateway is starting.")
        door = gateways.door()
        token = door.token if door is not None else self._options.token
        headers = {"authorization": f"Bearer {token}"}
        options.setdefault("timeout", CALL_SECONDS)
        try:
            return self._call.request(method, address + path, headers=headers, **options)
        except (httpx.HTTPError, RuntimeError):
            raise GatewayUnreachableError("The gateway does not answer.") from None


class GatewayStartError(Exception):
    pass


class SettingsNotTakenError(Exception):
    """A mistake in our own code. The gateway keeps the settings from before."""


def _in_words(error: Exception) -> str:
    if isinstance(error, GatewayUnreachableError | GatewayStartError):
        return str(error)
    if isinstance(error, SettingsNotTakenError):
        return "The gateway did not take the new settings. It goes on with the ones before."
    return "The app could not prepare the settings of the gateway."


def _read_state(folder: Path) -> dict[str, int] | None:
    try:
        state = json.loads((folder / "gateway.json").read_text(encoding="utf-8"))
        return {"pid": int(state["pid"]), "control_port": int(state["control_port"])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _end(pid: int) -> None:
    """End an old gateway, and make sure that it really is one: the system gives the
    number of an ended process to another program."""
    try:
        process = psutil.Process(pid)
        if "nx_gateway" not in process.cmdline():
            return
        process.terminate()
        process.wait(timeout=5)
    except psutil.TimeoutExpired:
        process.kill()
        time.sleep(0.2)
    except psutil.Error:
        pass


def address_for_agents(port: int) -> str:
    """The address that agents call."""
    door = gateways.door()
    return door.for_agents if door is not None else f"http://127.0.0.1:{port}"
