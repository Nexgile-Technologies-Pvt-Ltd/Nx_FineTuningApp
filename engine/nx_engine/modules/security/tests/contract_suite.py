"""What every implementation of the `security` contract has to do.

`test_contract.py` runs it against the fake. The real parts run it as they land:
subclass the suite and give it a `part` fixture.
"""

from __future__ import annotations

import json
import pickle
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from nx_engine.contracts.security import (
    LOCAL_USER,
    MASK,
    THE_APP,
    Actor,
    ActorKind,
    Audit,
    AuditCategory,
    AuditDetailsError,
    AuditFilter,
    AuditHead,
    AuditResult,
    AuditUnavailableError,
    DataKind,
    Details,
    Egress,
    EgressPurpose,
    EgressRefusal,
    EgressRefusedError,
    FileDamagedError,
    FileScanner,
    PrivateFolder,
    Retention,
    Secret,
    SecretNameError,
    SecretNeedsEntryError,
    SecretNotFoundError,
    Secrets,
    SecretState,
    SecretStoreLockedError,
    SecretStoreUnavailableError,
    SecretTooLongError,
    SecurityError,
    StillInUseError,
    StoredItem,
    UnderHoldError,
    UnsafeFileError,
    WorkspaceFiles,
)
from nx_engine.core.ids import new_id

MARKER = "marker-7f3a-do-not-find-me"


def says_what_to_do(error: SecurityError) -> bool:
    return error.code.startswith("security.") and bool(error.detail) and bool(error.next_step)


class AuditSuite:
    """Needs the fixtures `audit` and `break_log`, which makes the log unwritable."""

    def test_satisfies_the_interface(self, audit: Audit) -> None:
        assert isinstance(audit, Audit)

    def test_record_keeps_everything(self, audit: Audit) -> None:
        before = datetime.now(UTC)
        entry = audit.record(
            "training.run_started",
            "run",
            "run-1",
            {"row_count": 1200, "resumed": False, "reason": None, "method": "lora"},
            category=AuditCategory.JOB,
            result=AuditResult.STARTED,
            project_id="project-1",
            actor=THE_APP,
        )
        assert entry.action == "training.run_started"
        assert (entry.object_type, entry.object_id) == ("run", "run-1")
        assert entry.category is AuditCategory.JOB
        assert entry.result is AuditResult.STARTED
        assert entry.project_id == "project-1"
        assert entry.actor == THE_APP
        assert dict(entry.details) == {
            "row_count": 1200,
            "resumed": False,
            "reason": None,
            "method": "lora",
        }
        assert before - timedelta(seconds=1) <= entry.at <= datetime.now(UTC)
        assert audit.search().entries[0] == entry

    def test_the_actor_is_the_local_user(self, audit: Audit) -> None:
        assert audit.record("projects.created", "project", "p").actor == LOCAL_USER

    def test_entries_form_a_chain(self, audit: Audit) -> None:
        entries = [audit.record("projects.renamed", "project", str(n)) for n in range(5)]
        assert [e.number for e in entries] == list(range(entries[0].number, entries[0].number + 5))
        for earlier, later in zip(entries, entries[1:], strict=False):
            assert later.previous_digest == earlier.digest
        assert len({e.digest for e in entries}) == 5
        assert audit.head() == AuditHead(number=entries[-1].number, digest=entries[-1].digest)
        check = audit.verify()
        assert check.intact
        assert check.first_damaged is None

    def test_verify_notices_another_log(self, audit: Audit) -> None:
        audit.record("projects.created", "project", "p")
        head = audit.head()
        assert head is not None
        assert audit.verify(head).intact
        assert not audit.verify(AuditHead(number=head.number, digest="f" * 64)).intact
        assert not audit.verify(AuditHead(number=head.number + 100, digest=head.digest)).intact

    @pytest.mark.parametrize(
        "details",
        [
            {"prompt": "x"},
            {"system_prompt": "x"},
            {"document_text": "x"},
            {"password": "x"},
            {"client_secret": "x"},
            {"note": "x" * 301},
            {"note": "two\nlines"},
            {"Bad Key": 1},
            {"ratio": 0.5},
            {"rows": ["a"]},
            {f"key_{n}": n for n in range(31)},
        ],
    )
    def test_text_prompts_and_secrets_are_refused(self, audit: Audit, details: dict) -> None:  # type: ignore[type-arg]
        with pytest.raises(AuditDetailsError) as error:
            audit.record("datasets.version_frozen", "dataset_version", "v", details)
        assert says_what_to_do(error.value)
        assert audit.search().entries == [] or all(
            e.object_id != "v" for e in audit.search().entries
        )

    def test_counts_and_digests_about_text_are_fine(self, audit: Audit) -> None:
        details: Details = {"prompt_count": 3, "prompt_tokens": 9, "text_digest": "ab" * 32}
        assert dict(audit.record("llm.called", "model", "m", details).details) == details

    @pytest.mark.parametrize("action", ["created", "Projects.created", "projects.", "a b.c", ""])
    def test_an_action_names_its_module(self, audit: Audit, action: str) -> None:
        with pytest.raises(AuditDetailsError):
            audit.record(action, "project", "p")

    def test_when_the_log_cannot_be_written(
        self, audit: Audit, break_log: Callable[[], None]
    ) -> None:
        audit.record("projects.created", "project", "p")
        break_log()
        with pytest.raises(AuditUnavailableError) as error:
            audit.record("projects.deleted", "project", "p")
        assert says_what_to_do(error.value)
        audit.record_read("document", "d", {"page_count": 3})  # reading goes on

    def test_reads_are_recorded(self, audit: Audit) -> None:
        audit.record_read("document", "doc-1", {"page_count": 3}, project_id="project-1")
        (entry,) = audit.search(AuditFilter(categories=[AuditCategory.DATA_READ])).entries
        assert (entry.object_type, entry.object_id) == ("document", "doc-1")

    def test_search_filters_and_pages(self, audit: Audit) -> None:
        for n in range(7):
            audit.record("projects.renamed", "project", f"id-{n}", {"note": f"Claims {n}"})
        audit.record(
            "registry.approved",
            "version",
            "v-1",
            category=AuditCategory.APPROVAL,
            result=AuditResult.REFUSED,
            project_id="other",
        )
        first = audit.search(AuditFilter(action="projects.renamed"), limit=3)
        assert [e.object_id for e in first.entries] == ["id-6", "id-5", "id-4"]
        second = audit.search(
            AuditFilter(action="projects.renamed"), cursor=first.next_cursor, limit=10
        )
        assert [e.object_id for e in second.entries] == ["id-3", "id-2", "id-1", "id-0"]
        assert second.next_cursor is None

        def ids(**wanted: object) -> list[str]:
            return [e.object_id for e in audit.search(AuditFilter(**wanted)).entries]  # type: ignore[arg-type]

        assert ids(text="claims 5") == ["id-5"]
        assert ids(object_id="v-1") == ["v-1"]
        assert ids(project_id="other") == ["v-1"]
        assert ids(results=[AuditResult.REFUSED]) == ["v-1"]
        assert ids(categories=[AuditCategory.APPROVAL]) == ["v-1"]
        assert ids(since=datetime.now(UTC) + timedelta(hours=1)) == []
        assert ids(until=datetime.now(UTC) - timedelta(hours=1)) == []
        assert ids(text="100%") == []

    def test_everybody_in_some_entries_comes_once(self, audit: Audit) -> None:
        def person(name: str) -> Actor:
            return Actor(kind=ActorKind.USER, name=name, id=name.split()[0])

        script = Actor(kind=ActorKind.AGENT, name="Night upload", id="key-1")
        for actor in (person("Ana"), script, person("Ana Diaz"), person("Ana Diaz"), LOCAL_USER):
            audit.record("datasets.row_edited", "dataset_version", "d-1", actor=actor)
        audit.record("datasets.row_edited", "dataset_version", "d-2", actor=person("Ben Osei"))
        found = audit.people(AuditFilter(object_id="d-1"))
        assert list(found) == [LOCAL_USER, person("Ana Diaz"), script], "with the newest name"
        assert person("Ben Osei") in audit.people()


class SecretsSuite:
    """Needs the fixtures `secrets`, `lock`, `remove_store` and `lose`."""

    NAME = "sources/source-1/client_secret"

    def test_satisfies_the_interface(self, secrets: Secrets) -> None:
        assert isinstance(secrets, Secrets)

    def test_put_get_delete(self, secrets: Secrets) -> None:
        info = secrets.put(self.NAME, MARKER, label="Client secret", screen_path="/sources/1")
        assert info.state is SecretState.SAVED
        assert secrets.get(self.NAME).reveal() == MARKER
        secrets.put(self.NAME, Secret("second"))
        assert secrets.get(self.NAME).reveal() == "second"
        assert [i.name for i in secrets.list()] == [self.NAME]
        secrets.delete(self.NAME)
        secrets.delete(self.NAME)
        assert list(secrets.list()) == []
        with pytest.raises(SecretNotFoundError) as error:
            secrets.get(self.NAME)
        assert says_what_to_do(error.value)

    @pytest.mark.parametrize(
        "value", ["ä€漢字🔑", "a\nb\r\n", " lead and trail ", "\x00\x01", "x" * 32_768]
    )
    def test_values_come_back_unchanged(self, secrets: Secrets, value: str) -> None:
        secrets.put(self.NAME, value)
        assert secrets.get(self.NAME).reveal() == value

    def test_a_secret_does_not_show_itself(self, secrets: Secrets) -> None:
        secrets.put(self.NAME, MARKER)
        secret = secrets.get(self.NAME)
        for shown in (str(secret), repr(secret), f"{secret}", f"{[secret]}", "%s" % secret):  # noqa: UP031
            assert MARKER not in shown
        with pytest.raises(TypeError):
            pickle.dumps(secret)
        assert all(MARKER not in repr(info) for info in secrets.list())

    @pytest.mark.parametrize(
        "name", ["", "plain", "Sources/x/y", "a/../b", "a/b c", "a/" + "b" * 200]
    )
    def test_bad_names_are_refused(self, secrets: Secrets, name: str) -> None:
        with pytest.raises(SecretNameError):
            secrets.put(name, "x")

    def test_empty_and_huge_values_are_refused(self, secrets: Secrets) -> None:
        with pytest.raises(SecurityError):
            secrets.put(self.NAME, "")
        with pytest.raises(SecretTooLongError) as error:
            secrets.put(self.NAME, "x" * 32_769)
        assert "xxx" not in error.value.detail

    def test_without_a_store_nothing_is_saved(
        self, secrets: Secrets, remove_store: Callable[[], None]
    ) -> None:
        remove_store()
        with pytest.raises(SecretStoreUnavailableError) as error:
            secrets.put(self.NAME, MARKER)
        assert says_what_to_do(error.value)
        assert MARKER not in str(error.value)
        assert list(secrets.list()) == []
        info = secrets.put(self.NAME, MARKER, session_only=True)
        assert info.state is SecretState.SESSION_ONLY
        assert secrets.get(self.NAME).reveal() == MARKER

    def test_a_locked_store_does_not_hang(self, secrets: Secrets, lock: Callable[[], None]) -> None:
        secrets.put(self.NAME, MARKER)
        lock()
        with pytest.raises(SecretStoreLockedError) as error:
            secrets.get(self.NAME)
        assert says_what_to_do(error.value)
        with pytest.raises(SecretStoreLockedError):
            secrets.put("sources/source-2/key", "x")

    def test_after_a_move_the_app_lists_what_to_enter(
        self, secrets: Secrets, lose: Callable[[str], None]
    ) -> None:
        secrets.put(self.NAME, MARKER, label="Client secret of “Claims share”")
        lose(self.NAME)
        with pytest.raises(SecretNeedsEntryError) as error:
            secrets.get(self.NAME)
        assert "Claims share" in error.value.detail
        (info,) = secrets.list()
        assert info.state is SecretState.NEEDS_ENTRY
        assert info.label == "Client secret of “Claims share”"

    def test_known_secrets_are_masked(self, secrets: Secrets) -> None:
        secrets.put(self.NAME, MARKER)
        masked = secrets.mask(f"401 for https://x/?key={MARKER}&again={MARKER}")
        assert MARKER not in masked
        assert masked.count(MASK) == 2


class EgressSuite:
    """Needs the fixtures `egress`, `answer` (sets the function that answers HTTP) and
    `lead` (says where a name leads)."""

    PURPOSE = EgressPurpose.MODEL_DOWNLOAD

    def refusal(self, egress: Egress, url: str, purpose: EgressPurpose = PURPOSE) -> EgressRefusal:
        with pytest.raises(EgressRefusedError) as error:
            egress.check(url, purpose)
        assert says_what_to_do(error.value)
        return error.value.refusal

    def test_satisfies_the_interface(self, egress: Egress) -> None:
        assert isinstance(egress, Egress)

    def test_nothing_is_allowed_at_first(self, egress: Egress) -> None:
        assert self.refusal(egress, "https://models.example.com/x") is EgressRefusal.NOT_ALLOWED

    def test_a_rule_covers_one_host_port_and_purpose(self, egress: Egress) -> None:
        rule = egress.allow("models.example.com", 443, self.PURPOSE)
        permit = egress.check("https://MODELS.example.com/a?b=c", self.PURPOSE)
        assert (permit.host, permit.port, permit.rule_id) == ("models.example.com", 443, rule.id)
        assert permit.addresses
        for url in (
            "https://models.example.com:8443/",
            "https://example.com/",
            "https://a.models.example.com/",
            "https://models.example.com.evil.example/",
            "https://models.example.com@evil.example/",
        ):
            assert self.refusal(egress, url) is EgressRefusal.NOT_ALLOWED
        assert (
            self.refusal(egress, "https://models.example.com/", EgressPurpose.MODEL_CALL)
            is EgressRefusal.NOT_ALLOWED
        )

    def test_a_star_covers_the_names_below(self, egress: Egress) -> None:
        egress.allow("*.example.com", 443, self.PURPOSE)
        assert egress.check("https://cdn.example.com/", self.PURPOSE)
        assert self.refusal(egress, "https://example.com/") is EgressRefusal.NOT_ALLOWED
        assert self.refusal(egress, "https://badexample.com/") is EgressRefusal.NOT_ALLOWED

    def test_a_permission_can_be_taken_back(self, egress: Egress) -> None:
        rule = egress.allow("models.example.com", 443, self.PURPOSE)
        assert [r.id for r in egress.rules()] == [rule.id]
        egress.take_back(rule.id)
        assert list(egress.rules()) == []
        assert self.refusal(egress, "https://models.example.com/") is EgressRefusal.NOT_ALLOWED

    def test_plain_http_is_refused(self, egress: Egress) -> None:
        egress.allow("models.example.com", 80, self.PURPOSE)
        assert self.refusal(egress, "http://models.example.com/") is EgressRefusal.NOT_ENCRYPTED

    @pytest.mark.parametrize("address", ["10.0.0.5", "169.254.169.254", "192.168.1.1", "fd00::1"])
    def test_a_name_that_leads_inside_is_refused_unless_allowed(
        self, egress: Egress, lead: Callable[[str, list[str]], None], address: str
    ) -> None:
        lead("files.example.com", [address])
        rule = egress.allow("files.example.com", 443, self.PURPOSE)
        assert self.refusal(egress, "https://files.example.com/") is EgressRefusal.INTERNAL_ADDRESS
        egress.take_back(rule.id)
        egress.allow("files.example.com", 443, self.PURPOSE, internal=True)
        assert list(egress.check("https://files.example.com/", self.PURPOSE).addresses) == [address]

    def test_plain_http_inside_the_network_needs_a_permission(
        self, egress: Egress, lead: Callable[[str, list[str]], None]
    ) -> None:
        lead("gpu1.example.com", ["10.0.0.5"])
        rule = egress.allow("gpu1.example.com", 8000, self.PURPOSE)
        url = "http://gpu1.example.com:8000/v1"
        assert self.refusal(egress, url) is EgressRefusal.INTERNAL_ADDRESS
        egress.take_back(rule.id)
        egress.allow("gpu1.example.com", 8000, self.PURPOSE, internal=True)
        assert egress.check(url, self.PURPOSE).scheme == "http"
        lead("gpu1.example.com", ["10.0.0.5", "93.184.216.34"])
        assert self.refusal(egress, url) is EgressRefusal.NOT_ENCRYPTED

    def test_a_connection_needs_a_purpose(self, egress: Egress) -> None:
        for purpose in (EgressPurpose.NOT_DECLARED, "model_download", None):
            with pytest.raises(EgressRefusedError) as error:
                egress.check("https://models.example.com/", purpose)  # type: ignore[arg-type]
            assert not error.value.can_be_allowed

    @pytest.mark.parametrize("url", ["", "nonsense", "https://", "https://x:99999/", "file:///etc"])
    def test_bad_addresses_are_refused(self, egress: Egress, url: str) -> None:
        assert self.refusal(egress, url) is EgressRefusal.BAD_ADDRESS

    def test_local_processes_need_no_permission(self, egress: Egress) -> None:
        local = EgressPurpose.LOCAL_PROCESS
        assert egress.check("http://127.0.0.1:8123/health", local).rule_id is None
        assert self.refusal(egress, "http://localhost.example:80/", local)
        assert self.refusal(egress, "https://models.example.com/", local)

    def test_the_client_checks_each_step(
        self, egress: Egress, answer: Callable[[Callable[[httpx.Request], httpx.Response]], None]
    ) -> None:
        def respond(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/start":
                return httpx.Response(302, headers={"location": "https://evil.example/steal"})
            return httpx.Response(200, json={"path": request.url.path})

        answer(respond)
        egress.allow("models.example.com", 443, self.PURPOSE)
        with egress.client(self.PURPOSE, follow_redirects=True) as http:
            assert http.get("https://models.example.com/ok").json() == {"path": "/ok"}
            with pytest.raises(EgressRefusedError) as error:
                http.get("https://models.example.com/start")
        assert error.value.host == "evil.example"
        assert error.value.can_be_allowed

    @pytest.mark.parametrize("option", ["transport", "mounts", "proxy", "verify", "trust_env"])
    def test_the_client_keeps_its_own_settings(self, egress: Egress, option: str) -> None:
        with pytest.raises(TypeError):
            egress.client(self.PURPOSE, **{option: None})

    def test_other_connections(self, egress: Egress) -> None:
        purpose = EgressPurpose.TRAINING_SERVER
        with pytest.raises(EgressRefusedError), egress.connection("ssh://gpu.example.com", purpose):
            raise AssertionError("The connection was opened.")
        egress.allow("gpu.example.com", 22, purpose)
        with egress.connection("ssh://gpu.example.com", purpose) as connection:
            assert connection.permit.port == 22
            connection.count(sent=10, received=20)

    def test_workers_get_offline_settings(self, egress: Egress) -> None:
        environment = egress.worker_environment()
        assert environment["HF_HUB_OFFLINE"] == "1"
        assert environment["HF_HUB_DISABLE_TELEMETRY"] == "1"


class WorkspaceFilesSuite:
    """Needs the fixture `files`."""

    def test_satisfies_the_interface(self, files: WorkspaceFiles) -> None:
        assert isinstance(files, WorkspaceFiles)

    def test_what_was_written_comes_back(self, files: WorkspaceFiles, tmp_path: Path) -> None:
        path = tmp_path / "file"
        self.write(files, path, b"one two three" * 50_000)
        with files.reader(path.open("rb"), "digest") as reader:
            assert reader.read(3) == b"one"
            assert reader.seek(13 * 40_000 + 4) == 520_004
            assert reader.read(3) == b"two"
            reader.seek(0)
            assert reader.read() == b"one two three" * 50_000

    def test_an_empty_file(self, files: WorkspaceFiles, tmp_path: Path) -> None:
        self.write(files, tmp_path / "file")
        with files.reader((tmp_path / "file").open("rb"), "digest") as reader:
            assert reader.read() == b""

    def test_another_name_a_cut_file_and_a_plain_file_are_refused(
        self, files: WorkspaceFiles, tmp_path: Path
    ) -> None:
        path = tmp_path / "file"
        self.write(files, path, b"content")
        whole = path.read_bytes()
        for name, content in (
            ("other digest", whole),
            ("digest", whole[:-3]),
            ("digest", b""),
            ("digest", b"a file that nobody encrypted"),
        ):
            path.write_bytes(content)
            with pytest.raises(FileDamagedError) as error:
                files.reader(path.open("rb"), name).read()
            assert says_what_to_do(error.value)

    def test_a_file_without_an_end_is_refused(self, files: WorkspaceFiles, tmp_path: Path) -> None:
        with (tmp_path / "file").open("wb") as target:
            files.writer(target).write(b"a stop in the middle" * 50_000)
        with pytest.raises(FileDamagedError):
            files.reader((tmp_path / "file").open("rb"), "digest").read()

    def test_a_private_folder_lasts_until_it_is_closed(self, files: WorkspaceFiles) -> None:
        folder = files.private_folder()
        assert isinstance(folder, PrivateFolder)
        (folder.path / "weights").write_bytes(b"x")
        folder.close()
        assert not folder.path.exists()
        with files.private_folder() as other:
            assert other.path != folder.path
            assert list(other.path.iterdir()) == []
        assert not other.path.exists()

    def test_a_folder_is_locked_and_opened_again(
        self, files: WorkspaceFiles, tmp_path: Path
    ) -> None:
        run = tmp_path / "run"
        run.mkdir()
        content = {"checkpoint-10/state.bin": b"weights" * 100_000, "rows.jsonl": b"", "a": b"x"}
        for name, data in content.items():
            (run / name).parent.mkdir(exist_ok=True)
            (run / name).write_bytes(data)
        files.lock_folder(run)
        (run / "b").write_bytes(b"later")
        files.lock_folder(run)
        assert not any((run / name).exists() for name in (*content, "b"))
        files.unlock_folder(run)
        files.unlock_folder(run)
        found = {
            path.relative_to(run).as_posix(): path.read_bytes()
            for path in run.rglob("*")
            if path.is_file()
        }
        assert found == {**content, "b": b"later"}

    def test_a_changed_file_stays_locked(self, files: WorkspaceFiles, tmp_path: Path) -> None:
        run = tmp_path / "run"
        run.mkdir()
        (run / "state").write_bytes(b"weights")
        files.lock_folder(run)
        (locked,) = run.iterdir()
        locked.write_bytes(locked.read_bytes()[:-1])
        with pytest.raises(FileDamagedError):
            files.unlock_folder(run)
        assert list(run.iterdir()) == [locked]

    def test_each_project_has_its_own_key(self, files: WorkspaceFiles, tmp_path: Path) -> None:
        ours, theirs = files.for_project(new_id()), files.for_project(new_id())
        assert isinstance(ours, WorkspaceFiles)
        run = tmp_path / "run"
        run.mkdir()
        (run / "state").write_bytes(b"weights")
        ours.lock_folder(run)
        for others in (theirs, files):
            with pytest.raises(FileDamagedError):
                others.unlock_folder(run)
        ours.unlock_folder(run)
        assert (run / "state").read_bytes() == b"weights"
        with ours.private_folder() as folder:
            assert folder.path.is_dir()

    def test_a_folder_that_was_never_made(self, files: WorkspaceFiles, tmp_path: Path) -> None:
        files.lock_folder(tmp_path / "none")
        files.unlock_folder(tmp_path / "none")

    @staticmethod
    def write(files: WorkspaceFiles, path: Path, *pieces: bytes) -> None:
        with path.open("wb") as target:
            writer = files.writer(target)
            for piece in pieces:
                writer.write(piece)
            writer.finish("digest")


def safetensors(numbers: bytes = bytes(16), **changes: Any) -> bytes:
    """A small file of weights. `changes` go into the entry of its one tensor."""
    entry = {"dtype": "F32", "shape": [len(numbers) // 4], "data_offsets": [0, len(numbers)]}
    header = json.dumps({"weight": entry | changes}).encode()
    return len(header).to_bytes(8, "little") + header + numbers


class FileScannerSuite:
    """Needs the fixture `scanner`."""

    def test_the_files_of_a_model_pass(self, scanner: FileScanner, tmp_path: Path) -> None:
        files = {
            "model.safetensors": safetensors(),
            "config.json": b"{}",
            "tokenizer/tokenizer.json": b"[]",
            "chat_template.jinja": "{{ “Grüße” }}".encode(),
            "README.md": b"# A model",
        }
        report = scanner.check(self.write(tmp_path, files))
        assert report.files == 5

    @pytest.mark.parametrize("name", ["modeling.py", "pytorch_model.bin", "weights.pkl", "a.exe"])
    def test_files_that_could_run_are_refused(
        self, scanner: FileScanner, tmp_path: Path, name: str
    ) -> None:
        with pytest.raises(UnsafeFileError) as error:
            scanner.check(self.write(tmp_path, {"config.json": b"{}", name: b"import os"}))
        assert name in error.value.detail
        assert says_what_to_do(error.value)

    @staticmethod
    def write(folder: Path, files: dict[str, bytes]) -> dict[str, Path]:
        for number, content in enumerate(files.values()):
            (folder / f"{number}").write_bytes(content)
        return {name: folder / f"{number}" for number, name in enumerate(files)}


class _OneKind:
    """Keeps made-up test sets."""

    module = "sample"
    kinds = (DataKind.CHECKPOINT,)

    def __init__(self) -> None:
        self.items: dict[str, StoredItem] = {}
        self.needed: set[str] = set()
        self.broken: set[str] = set()

    def add(self, name: str, project_id: str) -> StoredItem:
        item = StoredItem(
            kind=DataKind.CHECKPOINT,
            id=new_id(),
            name=name,
            project_id=project_id,
            since=datetime.now(UTC),
        )
        self.items[item.id] = item
        return item

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Sequence[StoredItem]:
        return ()

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
        if item.id in self.needed and not although_in_use:
            raise StillInUseError("A live model needs it.")
        if item.id in self.broken:
            raise OSError("The disk is gone.")
        self.items.pop(item.id, None)

    def left_of(self, item: StoredItem) -> Sequence[str]:
        return ["Its row."] if item.id in self.items else []


class RetentionSuite:
    """Needs the fixtures `retention`, and `hold`, which puts an object of a project under a hold. For the
    whole project it gets the project twice."""

    CLAIMS = "01900000-0000-7000-8000-000000000001"
    SERVICE = "01900000-0000-7000-8000-000000000002"

    def test_nothing_is_held_at_first(self, retention: Retention) -> None:
        assert isinstance(retention, Retention)
        assert not retention.held_projects()
        retention.refuse_held(project_id=self.CLAIMS, object_id=new_id())

    def test_items_that_somebody_wants_gone_now(
        self, retention: Retention, hold: Callable[[str, str], None]
    ) -> None:
        kept = _OneKind()
        retention.register(kept)
        first, used, third = (kept.add(name, self.CLAIMS) for name in ("One", "Two", "Three"))
        kept.needed.add(used.id)
        result = retention.delete_now([used, first], why="Removal 7")
        found = {it.item.id: it for it in result.items if it.module == kept.module}
        assert result.certificate_id
        assert found[first.id].deleted and not found[first.id].problem
        assert not found[used.id].deleted and found[used.id].problem == "A live model needs it."
        assert set(kept.items) == {used.id, third.id}
        again = retention.delete_now([used, first], why="Removal 7", although_in_use=True)
        assert all(it.deleted for it in again.items if it.module == kept.module)
        broken, good = (kept.add(name, self.CLAIMS) for name in ("Broken", "Good"))
        kept.broken.add(broken.id)
        done = retention.delete_now([broken, good], why="Removal 7")
        found = {it.item.id: it for it in done.items if it.module == kept.module}
        assert found[broken.id].problem and not found[broken.id].deleted
        assert found[good.id].deleted, "one that fails does not stop the others"
        del kept.items[broken.id]
        hold(third.id, self.CLAIMS)
        other = kept.add("Four", self.CLAIMS)
        with pytest.raises(UnderHoldError):
            retention.delete_now([other, third], why="Removal 8")
        assert set(kept.items) == {third.id, other.id}, "nothing was deleted at all"
        assert retention.backups().says

    def test_a_project_under_a_hold(
        self, retention: Retention, hold: Callable[[str, str], None]
    ) -> None:
        hold(self.CLAIMS, self.CLAIMS)
        assert set(retention.held_projects()) == {self.CLAIMS}
        for asked in (
            {"project_id": self.CLAIMS},
            {"object_id": self.CLAIMS},
            {"project_id": self.CLAIMS, "object_id": new_id()},
        ):
            with pytest.raises(UnderHoldError) as error:
                retention.refuse_held(**asked)
            assert says_what_to_do(error.value)
        retention.refuse_held(project_id=self.SERVICE)

    def test_a_document_under_a_hold(
        self, retention: Retention, hold: Callable[[str, str], None]
    ) -> None:
        document = new_id()
        hold(document, self.CLAIMS)
        assert set(retention.held_projects()) == {self.CLAIMS}
        for asked in ({"object_id": document}, {"project_id": self.CLAIMS}):
            with pytest.raises(UnderHoldError):
                retention.refuse_held(**asked)
        retention.refuse_held(project_id=self.CLAIMS, object_id=new_id())
