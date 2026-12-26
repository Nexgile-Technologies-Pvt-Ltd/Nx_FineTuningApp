"""`security.secrets` over a store in memory, and over the store of this computer."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import pickle
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

import psutil
import pytest

from nx_engine.contracts.security import (
    MASK,
    AuditResult,
    AuditUnavailableError,
    SecretNeedsEntryError,
    SecretNotFoundError,
    SecretState,
    SecretStoreLockedError,
    SecretStoreState,
    SecretStoreUnavailableError,
)
from nx_engine.fakes.security import FakeAudit
from nx_engine.modules.security.models import Sessions
from nx_engine.modules.security.secret_store.base import GuardedStore, OsStore
from nx_engine.modules.security.secret_store.for_tests import MemoryList, MemoryStore
from nx_engine.modules.security.secret_store.listed import DatabaseList
from nx_engine.modules.security.secret_store.masking import Masker, mask_logs
from nx_engine.modules.security.secret_store.select import NoStore, choose_store
from nx_engine.modules.security.secret_store.service import SecretService
from nx_engine.modules.security.tests.contract_suite import MARKER, SecretsSuite

NAME = SecretsSuite.NAME
BIG = "-----BEGIN KEY-----\n" + "\n".join(f"line{n:04d}" * 8 for n in range(100))


@dataclass
class Setup:
    service: SecretService
    store: MemoryStore
    listed: MemoryList
    audit: FakeAudit


def build(store: OsStore, workspace: str = "ws-1", listed: MemoryList | None = None) -> Setup:
    listed = listed or MemoryList()
    audit = FakeAudit()
    service = SecretService(
        workspace_id=workspace, store=store, listed=listed, audit=audit, masker=Masker()
    )
    return Setup(service, store, listed, audit)  # type: ignore[arg-type]


@pytest.fixture(params=[None, 1200], ids=["one_item", "small_items_as_on_windows"])
def setup(request: pytest.FixtureRequest) -> Setup:
    return build(MemoryStore(max_length=request.param))


class TestServiceInMemory(SecretsSuite):
    @pytest.fixture
    def secrets(self, setup: Setup) -> SecretService:
        return setup.service

    @pytest.fixture
    def lock(self, setup: Setup) -> Callable[[], None]:
        return lambda: setattr(setup.store, "state", SecretStoreState.LOCKED)

    @pytest.fixture
    def remove_store(self, setup: Setup) -> Callable[[], None]:
        return lambda: setattr(setup.store, "state", SecretStoreState.UNAVAILABLE)

    @pytest.fixture
    def lose(self, setup: Setup) -> Callable[[str], None]:
        return lambda name: setup.store.items.clear()


class TestListInTheDatabase(SecretsSuite):
    @pytest.fixture
    def store(self) -> MemoryStore:
        return MemoryStore()

    @pytest.fixture
    def secrets(self, store: MemoryStore, sessions: Sessions) -> SecretService:
        return SecretService(
            workspace_id="ws-1",
            store=store,
            listed=DatabaseList(sessions),
            audit=FakeAudit(),
            masker=Masker(),
        )

    @pytest.fixture
    def lock(self, store: MemoryStore) -> Callable[[], None]:
        return lambda: setattr(store, "state", SecretStoreState.LOCKED)

    @pytest.fixture
    def remove_store(self, store: MemoryStore) -> Callable[[], None]:
        return lambda: setattr(store, "state", SecretStoreState.UNAVAILABLE)

    @pytest.fixture
    def lose(self, store: MemoryStore) -> Callable[[str], None]:
        return lambda name: store.items.clear()

    def test_the_database_never_holds_the_value(
        self, secrets: SecretService, tmp_path: Path
    ) -> None:
        secrets.put(NAME, MARKER)
        secrets.put(NAME, MARKER, session_only=True)
        secrets.delete(NAME)
        files = [path for path in tmp_path.rglob("*") if path.is_file()]
        assert files
        assert not any(MARKER.encode() in path.read_bytes() for path in files)


def test_two_workspaces_do_not_mix() -> None:
    store = MemoryStore()
    one, two = build(store, "ws-1").service, build(store, "ws-2").service
    one.put(NAME, "first")
    two.put(NAME, "second")
    assert one.get(NAME).reveal() == "first"
    two.delete(NAME)
    assert one.get(NAME).reveal() == "first"
    with pytest.raises(SecretNotFoundError):
        two.get(NAME)


def test_delete_leaves_nothing_behind(setup: Setup) -> None:
    setup.service.put(NAME, BIG)
    setup.service.put(NAME, BIG + "x")
    setup.service.put(NAME, "short")
    assert len(setup.store.items) == 1
    setup.service.put(NAME, BIG)
    setup.service.delete(NAME)
    assert setup.store.items == {}


def test_a_secret_survives_a_new_start_of_the_app(setup: Setup) -> None:
    setup.service.put(NAME, BIG)
    later = build(setup.store, listed=setup.listed).service
    assert later.get(NAME).reveal() == BIG


@pytest.mark.parametrize(
    "damage", ["", "nonsense", "nx1 a b c", "nx1 v 9999999 d t", "cut", "flip"]
)
def test_a_damaged_value_is_asked_for_again(setup: Setup, damage: str) -> None:
    setup.service.put(NAME, BIG)
    key = f"ws-1/{NAME}"
    good = setup.store.items[key]
    flipped = good[:-1] + ("A" if good[-1] != "A" else "B")
    setup.store.items[key] = {"cut": good[:-5], "flip": flipped}.get(damage, damage)
    with pytest.raises(SecretNeedsEntryError):
        setup.service.get(NAME)
    assert setup.service.list()[0].state is SecretState.NEEDS_ENTRY
    setup.service.put(NAME, "new")
    assert setup.service.get(NAME).reveal() == "new"


def test_an_old_value_is_asked_for_again(setup: Setup) -> None:
    setup.service.put(NAME, "old password")
    old = dict(setup.store.items)
    setup.service.put(NAME, "new password")
    setup.store.items.clear()
    setup.store.items.update(old)  # for example a restored backup of the keyring
    with pytest.raises(SecretNeedsEntryError) as error:
        setup.service.get(NAME)
    assert "older value" in error.value.detail


def test_a_stop_in_the_middle_keeps_the_old_value() -> None:
    class Stops(MemoryStore):
        writes_left = 1000

        def write(self, key: str, value: str) -> None:
            self.writes_left -= 1
            if self.writes_left < 0:
                raise SecretStoreUnavailableError("The computer was switched off.")
            super().write(key, value)

    store = Stops(max_length=1200)
    setup = build(store)
    setup.service.put(NAME, BIG)
    store.writes_left = 3
    with pytest.raises(SecretStoreUnavailableError):
        setup.service.put(NAME, BIG + "x")
    store.writes_left = 1000
    assert setup.service.get(NAME).reveal() == BIG


def test_session_only_is_gone_after_a_new_start_and_the_app_says_so(setup: Setup) -> None:
    setup.service.put(NAME, "saved before")
    setup.service.put(NAME, MARKER, session_only=True, label="Password of the share")
    assert setup.store.items == {}, "a value for one session leaves nothing in the store"
    later = build(setup.store, listed=setup.listed).service
    with pytest.raises(SecretNeedsEntryError) as error:
        later.get(NAME)
    assert "one session" in error.value.detail
    assert [(i.label, i.state) for i in later.list()] == [
        ("Password of the share", SecretState.NEEDS_ENTRY)
    ]


def test_each_change_is_in_the_activity_log_without_the_value(setup: Setup) -> None:
    setup.service.put(NAME, MARKER)
    setup.service.delete(NAME)
    setup.store.state = SecretStoreState.UNAVAILABLE
    with pytest.raises(SecretStoreUnavailableError):
        setup.service.put(NAME, MARKER)
    log = setup.audit.entries
    assert [(e.action, e.result) for e in log] == [
        ("security.secret_saved", AuditResult.STARTED),
        ("security.secret_saved", AuditResult.SUCCEEDED),
        ("security.secret_deleted", AuditResult.STARTED),
        ("security.secret_deleted", AuditResult.SUCCEEDED),
        ("security.secret_saved", AuditResult.STARTED),
        ("security.secret_saved", AuditResult.FAILED),
    ]
    assert MARKER not in repr(log)


def test_nothing_changes_when_the_activity_log_cannot_be_written(setup: Setup) -> None:
    setup.service.put(NAME, "before")
    setup.audit.available = False
    with pytest.raises(AuditUnavailableError):
        setup.service.put(NAME, "after")
    with pytest.raises(AuditUnavailableError):
        setup.service.delete(NAME)
    assert setup.service.get(NAME).reveal() == "before"


# -- masking ------------------------------------------------------------------ #


@pytest.fixture
def masker() -> Iterator[Masker]:
    before = logging.getLogRecordFactory()
    masker = Masker()
    mask_logs(masker)
    yield masker
    logging.setLogRecordFactory(before)


def test_masking_knows_the_common_ways_to_write_a_secret() -> None:
    import base64
    from urllib.parse import quote, quote_plus

    secret = 'p@ss "wörd"/+=&\\'
    masker = Masker()
    masker.add(secret)
    encoded = base64.b64encode(secret.encode()).decode()
    for text in (secret, quote(secret, safe=""), quote_plus(secret), encoded, repr(secret)):
        assert masker.mask(f"a {text} b").replace('"', "").replace("'", "") in {
            f"a {MASK} b",
            f"a {MASK}= b",
            f"a {MASK}== b",
        }


def test_masking_hides_the_longest_first_and_leaves_short_values() -> None:
    masker = Masker()
    masker.add("abcd")
    masker.add("abcdefgh")
    masker.add("1")
    assert masker.mask("abcdefgh abcd 1") == f"{MASK} {MASK} 1"


def test_one_line_of_a_key_file_is_hidden() -> None:
    masker = Masker()
    masker.add(BIG)
    assert masker.mask("bad line: " + BIG.splitlines()[7]) == f"bad line: {MASK}"


def test_log_lines_and_errors_hide_secrets(
    masker: Masker, caplog: pytest.LogCaptureFixture
) -> None:
    masker.add(MARKER)
    log = logging.getLogger("some.library")
    log.warning("plain " + MARKER)
    log.warning("argument %s and %d", MARKER, 7)
    log.warning("inside %s", {"password": MARKER})
    log.warning("named %(value)s", {"value": MARKER})
    try:
        raise RuntimeError(f"401 for {MARKER}")
    except RuntimeError:
        log.exception("failed")
    output = caplog.text
    assert MARKER not in output
    assert output.count(MASK) >= 5
    assert "argument ••• and 7" in output
    assert "RuntimeError" in output


# -- a store that does not answer ---------------------------------------------- #


def test_a_store_that_waits_does_not_stop_the_app() -> None:
    answered = threading.Event()

    class Waits(MemoryStore):
        def read(self, key: str) -> str | None:
            answered.wait(10)
            return super().read(key)

    store = Waits()
    guarded = GuardedStore(store, time_limit=0.1)
    started = time.monotonic()
    with pytest.raises(SecretStoreLockedError) as error:
        guarded.read("a")
    assert "window" in error.value.next_step
    with pytest.raises(SecretStoreLockedError):
        guarded.write("a", "x")
    assert guarded.status().state is SecretStoreState.LOCKED
    assert time.monotonic() - started < 2
    answered.set()
    deadline = time.monotonic() + 5
    while guarded.status().state is not SecretStoreState.READY:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    guarded.write("a", "x")
    assert store.items == {"a": "x"}


# -- which store --------------------------------------------------------------- #


def test_the_test_store_exists_only_in_a_source_checkout(tmp_path: Path) -> None:
    wanted = {"NX_TEST_SECRET_STORE": "memory"}
    checkout = tmp_path / "checkout" / "engine" / "code.py"
    installed = tmp_path / "Nx FineTuningApp" / "resources" / "code.py"
    (tmp_path / "checkout" / ".git").mkdir(parents=True)

    def chosen(environment: dict[str, str], place: Path) -> OsStore:
        return choose_store(platform="linux", environment=environment, code_folder=place)

    assert isinstance(chosen(wanted, checkout), MemoryStore)
    assert isinstance(chosen({}, checkout), GuardedStore)
    assert isinstance(chosen(wanted, installed), GuardedStore)


def test_an_unknown_system_has_no_store() -> None:
    store = choose_store(platform="freebsd14", environment={})
    assert isinstance(store, NoStore)
    assert store.status().state is SecretStoreState.UNAVAILABLE
    with pytest.raises(SecretStoreUnavailableError):
        build(store).service.put(NAME, "x")


@pytest.mark.parametrize("variable", ["PYTHON_KEYRING_BACKEND", "KEYRING_PROPERTY_FILE_PATH"])
def test_a_variable_of_the_user_cannot_choose_a_weaker_store(variable: str) -> None:
    store = choose_store(
        platform="win32", environment={variable: "keyrings.alt.file.PlaintextKeyring"}
    )
    assert store.name == "Windows Credential Manager"


# -- the real store of this computer ------------------------------------------- #


def use_everywhere(setup: Setup, masker: Masker, folder: Path) -> None:
    """Save the marker, and let the app write its log, its list and its entries into the folder."""
    log = logging.getLogger("nx.test")
    handler = logging.FileHandler(folder / "engine.log")
    log.addHandler(handler)
    service = SecretService(
        workspace_id=setup.service._workspace_id,
        store=setup.store,
        listed=setup.listed,
        audit=setup.audit,
        masker=masker,
    )
    service.put(NAME, MARKER)
    log.error("could not sign in with %s", service.get(NAME).reveal())
    (folder / "workspace.txt").write_text(repr(setup.listed.rows) + repr(setup.audit.entries))
    handler.close()
    log.removeHandler(handler)
    assert MASK in (folder / "engine.log").read_text()


def files_with(word: str, folder: Path) -> list[Path]:
    """Windows writes some texts with two bytes for each letter."""
    forms, found = (word.encode(), word.encode("utf-16-le")), []
    for path in folder.rglob("*"):
        with contextlib.suppress(OSError):  # not ours to read
            if path.is_file() and any(form in path.read_bytes() for form in forms):
                found.append(path)
    return found


def processes_with(word: str) -> list[str]:
    """Command lines and environments of all processes that we may read."""
    found = []
    for process in psutil.process_iter():
        for read in (process.cmdline, process.environ):
            with contextlib.suppress(psutil.Error, OSError):  # a process of another person
                if word in repr(read()):
                    found.append(process.name())
    return found


NEW_START = """
import hashlib, pickle, sys
from pathlib import Path
from nx_engine.modules.security.secret_store.select import choose_store
from nx_engine.modules.security.tests.test_secrets import NAME, build

workspace, listed = pickle.loads(Path(sys.argv[1]).read_bytes())
service = build(choose_store(environment={}), workspace, listed).service
print(hashlib.sha256(service.get(NAME).reveal().encode()).hexdigest())
"""


def check_a_new_start(setup: Setup, folder: Path) -> None:
    """A process of its own finds the secret with the list of the workspace, as the engine does."""
    setup.service.put(NAME, BIG)
    file = folder / "list"
    file.write_bytes(pickle.dumps((setup.service._workspace_id, setup.listed)))
    command = [sys.executable, "-c", NEW_START, str(file)]
    done = subprocess.run(command, capture_output=True, text=True, timeout=90)
    assert done.stdout.strip() == hashlib.sha256(BIG.encode()).hexdigest(), done.stderr


def files_of_the_store() -> Path:
    """Where the system keeps the secrets that `choose_store` saves only for this computer."""
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"], "Microsoft", "Credentials")
    return Path.home() / "Library" / "Keychains"


@pytest.mark.skipif(sys.platform not in {"win32", "darwin"}, reason="Linux has its own tests")
class TestStoreOfThisComputer(SecretsSuite):
    @pytest.fixture
    def setup(self) -> Iterator[Setup]:
        store = choose_store(environment={})
        if store.status().state is not SecretStoreState.READY:
            pytest.skip(f"not run: {store.status().reason}")
        setup = build(store, workspace=f"test-{uuid.uuid4()}")
        yield setup
        for row in setup.listed.all():
            if row.version is not None:
                setup.service.delete(row.name)

    @pytest.fixture
    def secrets(self, setup: Setup) -> SecretService:
        return setup.service

    @pytest.fixture
    def lose(self, setup: Setup) -> Callable[[str], None]:
        def lose(name: str) -> None:
            setup.store.remove(setup.service._key(name))

        return lose

    @pytest.fixture
    def lock(self) -> None:
        pytest.skip("not run: a test cannot lock the store of the person at this computer")

    @pytest.fixture
    def remove_store(self) -> None:
        pytest.skip("not run: a test cannot remove the store of this computer")

    def test_a_long_value(self, secrets: SecretService) -> None:
        secrets.put(NAME, BIG)
        assert secrets.get(NAME).reveal() == BIG

    def test_a_new_start_of_the_engine_finds_it(self, setup: Setup, tmp_path: Path) -> None:
        check_a_new_start(setup, tmp_path)

    def test_a_search_for_the_secret_finds_nothing(
        self, setup: Setup, masker: Masker, tmp_path: Path
    ) -> None:
        """Files of the app and of the store, log, command lines and environments."""
        use_everywhere(setup, masker, tmp_path)
        assert any(files_of_the_store().iterdir()), "the system keeps its files somewhere else"
        assert files_with(MARKER, files_of_the_store()) == []
        assert files_with(MARKER, tmp_path) == []
        assert files_with(NAME, tmp_path) != [], "the search itself has to work"
        assert processes_with(MARKER) == []


linux_only = pytest.mark.skipif(sys.platform != "linux", reason="this is about Linux")
needs_keyring = pytest.mark.skipif(
    not (shutil.which("dbus-daemon") and shutil.which("gnome-keyring-daemon")),
    reason="not run: this computer has no dbus-daemon or gnome-keyring-daemon",
)


@dataclass
class Desktop:
    """A session bus and a keyring service with an empty home folder of their own."""

    home: Path
    bus: subprocess.Popen[str]

    def start_keyring(self, password: str | None) -> None:
        command = ["gnome-keyring-daemon", "--daemonize", "--components=secrets"]
        if password is not None:
            command.insert(1, "--unlock")
        subprocess.run(
            command, input=password, text=True, check=True, capture_output=True, timeout=20
        )

    def write_keyring_without_password(self) -> None:
        folder = self.home / "share" / "keyrings"
        folder.mkdir(parents=True)
        (folder / "default").write_text("login")
        (folder / "login.keyring").write_text(
            "[keyring]\ndisplay-name=Login\nctime=0\nmtime=0\nlock-on-idle=false\nlock-after=false\n"
        )


@pytest.fixture
def desktop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Desktop]:
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    bus = subprocess.Popen(
        ["dbus-daemon", "--session", "--nofork", "--print-address"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    assert bus.stdout is not None
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", bus.stdout.readline().strip())
    yield Desktop(tmp_path, bus)
    bus.terminate()  # the keyring service ends with its bus
    bus.wait(10)


@linux_only
@needs_keyring
class TestGnomeKeyring(SecretsSuite):
    @pytest.fixture
    def setup(self, desktop: Desktop) -> Setup:
        desktop.start_keyring("password of the user")
        return build(choose_store(environment={}))

    @pytest.fixture
    def secrets(self, setup: Setup) -> SecretService:
        return setup.service

    @pytest.fixture
    def lose(self, setup: Setup) -> Callable[[str], None]:
        return lambda name: setup.store.remove(f"ws-1/{name}")

    @pytest.fixture
    def lock(self) -> Callable[[], None]:
        def lock() -> None:
            from contextlib import closing

            import secretstorage  # type: ignore[import-not-found]

            with closing(secretstorage.dbus_init()) as connection:
                secretstorage.get_default_collection(connection).lock()

        return lock

    @pytest.fixture
    def remove_store(self, desktop: Desktop) -> Callable[[], None]:
        def remove() -> None:
            desktop.bus.terminate()
            desktop.bus.wait(10)

        return remove

    def test_a_new_start_of_the_engine_finds_it(self, setup: Setup, tmp_path: Path) -> None:
        check_a_new_start(setup, tmp_path)

    def test_a_search_for_the_secret_finds_nothing(
        self, setup: Setup, desktop: Desktop, masker: Masker, tmp_path: Path
    ) -> None:
        """Files, log, command lines and environments of all processes that we may read."""
        use_everywhere(setup, masker, tmp_path)
        assert files_with(MARKER, desktop.home) == []
        assert files_with(NAME, desktop.home) != [], "the search itself has to work"
        assert processes_with(MARKER) == []


@linux_only
@needs_keyring
def test_a_keyring_without_a_password_is_refused(desktop: Desktop) -> None:
    """GNOME Keyring would write the secret into a file as readable text."""
    desktop.write_keyring_without_password()
    desktop.start_keyring(None)
    store = choose_store(environment={})
    service = build(store).service
    assert service.status().state is SecretStoreState.LOCKED
    status = service.unlock()
    assert status.state is SecretStoreState.UNAVAILABLE
    assert "no password" in (status.reason or "")
    with pytest.raises(SecretStoreUnavailableError) as error:
        service.put(NAME, MARKER)
    assert "readable text" in error.value.detail
    assert "this session only" in error.value.next_step
    assert files_with(MARKER, desktop.home) == []


@linux_only
def test_linux_without_a_secret_service(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    setup = build(choose_store(environment={}))
    with pytest.raises(SecretStoreUnavailableError) as error:
        setup.service.put(NAME, MARKER)
    assert "no secret store" in error.value.detail
    assert "this session only" in error.value.next_step
    assert setup.service.list() == []
    setup.service.put(NAME, MARKER, session_only=True)
    assert setup.service.get(NAME).reveal() == MARKER
    assert not any(MARKER in value for value in os.environ.values())


def test_the_old_list_row_is_kept_when_only_the_label_is_missing(setup: Setup) -> None:
    setup.service.put(NAME, "a", label="Key of the server", screen_path="/compute/1")
    info = setup.service.put(NAME, "b")
    assert (info.label, info.screen_path) == ("Key of the server", "/compute/1")
    row = setup.listed.rows[NAME]
    setup.listed.rows[NAME] = replace(row, version="0" * 16)
    assert setup.service.list()[0].state is SecretState.NEEDS_ENTRY
