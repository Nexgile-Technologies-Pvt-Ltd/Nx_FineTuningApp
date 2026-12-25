"""Loading, checking and removing the files of models (E12.2). All models here are made up."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import TypeAdapter

from nx_engine.contracts.catalogue import (
    LicenceClass,
    ModelGap,
    ModelIncompleteError,
    ModelKind,
    ModelNotOnThisComputerError,
    ModelUse,
    Purpose,
)
from nx_engine.contracts.desktop import Desktop, ManagedSettings, SetByOrganisationError
from nx_engine.contracts.registry import weights_digest
from nx_engine.contracts.training import Commit
from nx_engine.core import disks, events, registry
from nx_engine.core.jobs import JobState
from nx_engine.fakes.desktop import FakeDesktop
from nx_engine.modules.catalogue.records import RuleEffect, RuleField, Scope
from nx_engine.modules.catalogue.weights import addresses, loading, loads, service
from nx_engine.modules.catalogue.weights.loads import Load, LoadKind
from nx_engine.modules.catalogue.weights.problems import (
    AccessNeededError,
    AddressError,
    ChangedFileError,
    ModelFilesError,
    NotSafeError,
    StoppedError,
)
from nx_engine.modules.catalogue.weights.service import (
    AddressNotAllowedError,
    AlreadyThereError,
    FilesState,
    NotAllowedError,
    NotImportedError,
)
from nx_engine.modules.catalogue.weights.shelf import ModelInUseError

from .files_support import NAME, FilesWorld
from .sample_hub import (
    CONFIG,
    PICKLE,
    TEMPLATE,
    TOKENIZER,
    SampleHub,
    as_json,
    names_of,
    safetensors,
    sample_model,
    write,
)

BIG = safetensors({"embed": (64, 8), "head": (64, 8), "layer": (400, 500)})
"""800 KB, so that a break in the middle is a real one."""


@pytest.fixture
def hub() -> Iterator[SampleHub]:
    hub = SampleHub()
    yield hub
    hub.close()


@pytest.fixture
def world(
    workspace: object, hub: SampleHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[FilesWorld]:
    monkeypatch.setattr(loads, "LOOK_EVERY", 0.01)
    monkeypatch.setattr(service, "LOOK_EVERY", 0.01)
    world = FilesWorld(hub, tmp_path)
    yield world
    hub.gate.set()
    world.close()


def block(world: FilesWorld, field: RuleField, value: str) -> None:
    reason, scope = "A sample rule.", Scope.workspace()
    rule = world.catalogue.draft_rule(RuleEffect.BLOCK, field, value, reason, scope)
    world.catalogue.add_rule(rule)


# --- pinned, checked and complete ----------------------------------------------------------------


def test_a_model_of_the_catalogue_is_loaded_at_its_fixed_commit(world: FilesWorld) -> None:
    entry = world.expect(sample_model())
    world.hub.publish(entry.repository or "", sample_model(model__safetensors=b"newer"))
    with pytest.raises(ModelNotOnThisComputerError):
        world.catalogue.local_files(entry.id)

    load = world.done(world.download(entry))
    assert load.done_bytes == load.total_bytes

    local = world.catalogue.local_files(entry.id, to_train=True)
    assert local.revision == entry.revision
    assert local.folder.is_dir()
    assert set(names_of(local.folder)) == set(sample_model())
    assert (local.folder / "model.safetensors").read_bytes() == sample_model()["model.safetensors"]
    assert local.weights_digest == weights_digest(
        {"model.safetensors": local.files["model.safetensors"]}
    )
    assert all(entry.revision in r.path for r in world.hub.requests if "/resolve/" in r.path)
    assert world.files.status(entry).state is FilesState.HERE
    assert world.actions()[-2:] == [
        ("catalogue.model_downloaded", "started"),
        ("catalogue.model_downloaded", "succeeded"),
    ]


def test_a_repository_with_only_pickle_weights_is_refused(world: FilesWorld) -> None:
    """The pickle file here is a real one, but it holds only the letter “a”."""
    files = sample_model(model__safetensors=None, pytorch_model__bin=PICKLE)
    world.hub.publish(NAME, files)
    with pytest.raises(NotSafeError) as error:
        world.look_up()
    assert "pickle" in error.value.detail
    assert "can run code" in error.value.detail
    assert "safetensors" in error.value.next_step
    assert not world.hub.asked_for("pytorch_model.bin")


def test_pickle_files_beside_safetensors_are_left_out(world: FilesWorld) -> None:
    files = sample_model(pytorch_model__bin=PICKLE, modeling_sample__py=b"import os")
    world.hub.publish(NAME, files)
    candidate = world.look_up()
    assert {name for item in candidate.look.left_out for name in item.names} == {
        "pytorch_model.bin",
        "modeling_sample.py",
    }
    entry = world.bring(candidate)
    folder = world.catalogue.local_files(entry.id).folder
    assert set(names_of(folder)) == set(sample_model())


def test_a_model_with_code_of_its_own_is_refused_before_its_weights_come(
    world: FilesWorld,
) -> None:
    config = {**CONFIG, "model_type": "sample_new", "auto_map": {"AutoModel": "modeling.Sample"}}
    world.hub.publish(NAME, sample_model(config__json=as_json(config), modeling__py=b"print()"))
    with pytest.raises(NotSafeError, match="own program code"):
        world.look_up()
    assert not world.hub.asked_for("model.safetensors")


def test_a_file_that_is_only_named_safetensors_is_found_by_its_content(world: FilesWorld) -> None:
    world.hub.publish(NAME, sample_model(model__safetensors=PICKLE + bytes(200)))
    load = world.files.start_import(world.look_up())
    assert world.failed(load) == "catalogue.model_not_safe"
    assert world.catalogue.find(NAME) is None
    assert "model.safetensors" not in {Path(name).name for name in names_of(world.models)}


# --- a network that breaks -----------------------------------------------------------------------


def test_a_download_goes_on_after_a_break_at_95_percent(world: FilesWorld) -> None:
    entry = world.expect(sample_model(model__safetensors=BIG))
    stop = len(BIG) * 95 // 100
    world.hub.break_at["model.safetensors"] = [stop]
    world.done(world.download(entry))
    asked = [request.range for request in world.hub.asked_for("model.safetensors")]
    assert asked == [None, f"bytes={stop}-"]
    assert (world.catalogue.local_files(entry.id).folder / "model.safetensors").read_bytes() == BIG


def test_while_the_connection_is_away_nothing_says_how_long_it_takes(
    world: FilesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = world.expect(sample_model(model__safetensors=BIG))
    world.hub.break_at["model.safetensors"] = [500_000]
    seen: list[Load] = []
    world.files.loads.wait = lambda seconds: seen.extend(world.files.loads.open())
    told: list[tuple[str, dict[str, str]]] = []
    monkeypatch.setattr(events, "publish", lambda topic, data: told.append((topic, data)))
    load = world.done(world.download(entry))
    world.files.remove(entry)
    (away,) = seen
    assert away.is_cut_off
    assert (away.bytes_per_second, away.seconds_left) == (None, None)
    assert not load.is_cut_off
    news = ("catalogue.models_changed", {"model_id": entry.id})
    assert told == [news, news], "one when it came, one when it went"


def test_a_download_that_gave_up_goes_on_later(world: FilesWorld) -> None:
    entry = world.expect(sample_model(model__safetensors=BIG))
    world.hub.break_at["model.safetensors"] = [500_000] * (len(loading.PAUSES) + 1)
    load = world.download(entry)
    assert world.failed(load) == "catalogue.address_failed"
    status = world.files.status(entry)
    assert status.state is FilesState.FAILED
    assert status.missing == len(BIG) - 500_000
    assert "goes on where it stopped" in status.problem.next_step

    world.hub.requests.clear()
    world.done(world.files.loads.go_on(load.id))
    assert [r.range for r in world.hub.requests if r.method == "GET"] == ["bytes=500000-"]


def test_a_server_that_starts_from_the_beginning_is_fine_too(world: FilesWorld) -> None:
    entry = world.expect(sample_model(model__safetensors=BIG))
    world.hub.whole_only = True
    world.hub.break_at["model.safetensors"] = [500_000]
    world.done(world.download(entry))
    assert world.catalogue.check_files(entry.id)


def test_a_download_goes_on_after_the_app_was_closed(world: FilesWorld) -> None:
    entry = world.expect(sample_model(model__safetensors=BIG))
    world.hub.gate.clear()
    load = world.download(entry)
    world.wait_for(lambda: bool(world.hub.requests))
    threading.Timer(0.2, world.hub.gate.set).start()
    world.restart()
    world.done(load)
    assert world.catalogue.local_files(entry.id)


def test_pause_continue_and_cancel(world: FilesWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = world.expect(sample_model(model__safetensors=BIG))
    paused_at = 300_000
    add = loading.Work.add

    def slowly(work: loading.Work, size: int, *, received: bool = True) -> None:
        add(work, size, received=received)
        if work.done > paused_at:
            work.stop.wait(10)

    monkeypatch.setattr(loading.Work, "add", slowly)
    load = world.download(entry)
    world.wait_for(lambda: world.files.loads.get(load.id).done_bytes > paused_at)
    status = world.files.status(entry)
    assert status.state is FilesState.LOADING
    assert world.files.loads.get(world.download(entry).id).id == load.id  # a second click

    load = world.files.loads.pause(load.id)
    assert load.state is JobState.PAUSED
    assert 0 < load.done_bytes < load.total_bytes
    assert world.files.status(entry).state is FilesState.PAUSED
    with pytest.raises(ModelNotOnThisComputerError):
        world.catalogue.local_files(entry.id)

    load = world.files.loads.cancel(load.id)
    assert load.state is JobState.CANCELLED
    assert not list(names_of(world.models))
    assert world.files.status(entry).state is FilesState.NOT_HERE

    monkeypatch.undo()
    world.done(world.download(entry))


def test_the_address_is_busy_for_a_moment(world: FilesWorld) -> None:
    entry = world.expect(sample_model())
    address = world.address()
    world.hub.busy = 3
    world.done(world.files.download(entry, address_id=address.id))


def test_a_file_that_changed_on_the_way_is_never_kept(world: FilesWorld) -> None:
    entry = world.expect(sample_model())
    world.hub.instead["model.safetensors"] = sample_model(
        model__safetensors=safetensors({"embed": (64, 8), "head": (64, 8)}, fill=1)
    )["model.safetensors"]
    load = world.download(entry)
    assert world.failed(load) == "catalogue.model_file_changed"
    assert len(world.hub.asked_for("model.safetensors")) == 2
    assert not list(world.models.rglob("model.safetensors*"))


def test_the_first_error_ends_the_other_files(
    world: FilesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = {
        "weight_map": {"a": "model-1.safetensors", "b": "model-2.safetensors"},
        "metadata": {"total_size": 1},
    }
    files = sample_model(
        model__safetensors=None,
        **{
            "model__safetensors__index__json": as_json(index),
            "model-1__safetensors": PICKLE + bytes(100),
            "model-2__safetensors": BIG,
        },
    )
    entry = world.expect(files)
    begun = []
    pieces = loading.Loading._append

    def wait_for_the_other(self, stream, partial, digests, size) -> None:  # type: ignore[no-untyped-def]
        if partial.name.startswith("model-2"):
            begun.append(self.work.stop.wait(10))
        pieces(self, stream, partial, digests, size)

    monkeypatch.setattr(loading.Loading, "_append", wait_for_the_other)
    assert world.failed(world.download(entry)) == "catalogue.model_not_safe"
    assert begun in ([], [True])


# --- a changed file ------------------------------------------------------------------------------


def change_one_byte(path: Path) -> None:
    before = path.stat()
    with path.open("r+b") as file:
        file.seek(before.st_size // 2)
        old = file.read(1)
        file.seek(before.st_size // 2)
        file.write(bytes([old[0] ^ 1]))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


def test_a_changed_byte_blocks_the_model(world: FilesWorld) -> None:
    entry = world.expect(sample_model(model__safetensors=BIG))
    world.done(world.download(entry))
    path = world.catalogue.local_files(entry.id).folder / "model.safetensors"

    change_one_byte(path)  # with the old time, as a program that hides a change would do it
    with pytest.raises(ChangedFileError, match=r"model\.safetensors"):
        world.catalogue.check_files(entry.id)
    assert world.failed(world.files.start_check(entry)) == "catalogue.model_file_changed"

    os.utime(path)  # with a new time also the quick look finds it
    with pytest.raises(ChangedFileError):
        world.catalogue.local_files(entry.id)
    status = world.files.status(entry)
    assert status.state is FilesState.DAMAGED
    assert "was changed" in status.problem.detail

    # Loading it again repairs it.
    world.done(world.download(entry))
    assert world.catalogue.check_files(entry.id)
    assert world.files.status(entry).state is FilesState.HERE


def test_a_new_time_alone_changes_nothing(world: FilesWorld) -> None:
    entry = world.expect(sample_model())
    world.done(world.download(entry))
    path = world.catalogue.local_files(entry.id).folder / "config.json"
    os.utime(path, (1, 1))
    assert world.catalogue.local_files(entry.id)


def test_a_file_that_was_added_or_removed_blocks_the_model(world: FilesWorld) -> None:
    entry = world.expect(sample_model())
    world.done(world.download(entry))
    folder = world.catalogue.local_files(entry.id).folder
    (folder / "modeling_sample.py").write_text("print('hello')")
    with pytest.raises(ChangedFileError, match=r"modeling_sample\.py"):
        world.catalogue.local_files(entry.id)
    (folder / "modeling_sample.py").unlink()
    (folder / "Thumbs.db").write_bytes(b"made by Windows")
    assert world.catalogue.local_files(entry.id)
    (folder / "tokenizer.json").unlink()
    with pytest.raises(ChangedFileError, match=r"tokenizer\.json"):
        world.catalogue.local_files(entry.id)


def test_a_record_that_was_changed_does_not_help(world: FilesWorld) -> None:
    """Somebody who can change the weights can also change `model.json`. The digests of the app
    count, not the ones in the folder."""
    entry = world.expect(sample_model())
    world.done(world.download(entry))
    local = world.catalogue.local_files(entry.id)
    change_one_byte(local.folder / "model.safetensors")
    record = local.folder.parent / "model.json"
    data = json.loads(record.read_text("utf-8"))
    from nx_engine.modules.catalogue.weights.shelf import digest_of

    data["files"]["model.safetensors"]["sha256"] = digest_of(local.folder / "model.safetensors")
    record.write_text(json.dumps(data), "utf-8")
    with pytest.raises(ChangedFileError, match="not the file that the app expects"):
        world.catalogue.local_files(entry.id)


# --- terms that have to be accepted ---------------------------------------------------------------


def test_a_model_behind_terms_says_what_to_do(world: FilesWorld) -> None:
    from nx_engine.modules.catalogue.weights.source import HUGGING_FACE, Hub

    world.hub.publish(NAME, sample_model())
    world.hub.repositories[NAME].gated = True
    hub = Hub(url=HUGGING_FACE, client=lambda: None)  # type: ignore[arg-type,return-value]
    error = hub._access(NAME, gated=True)
    assert "accept the terms" in error.detail
    assert f"https://huggingface.co/{NAME}" in error.next_step
    assert "https://huggingface.co/settings/tokens" in error.next_step

    with pytest.raises(AccessNeededError, match="asks for a token"):
        world.look_up()
    address = world.address()
    world.files.addresses.set_token(address.id, SampleHub.TOKEN)
    assert world.files.addresses.has_token(address)
    entry = world.bring(world.look_up())
    assert world.catalogue.local_files(entry.id)

    # The token is in the secret store, and nowhere else.
    from nx_engine.core import host

    for file in host.workspace().folder.rglob("*"):
        if file.is_file():
            assert SampleHub.TOKEN.encode() not in file.read_bytes(), file
    assert SampleHub.TOKEN not in json.dumps([str(e) for e in world.security.audit.entries])


def test_the_token_is_not_given_to_another_host(world: FilesWorld) -> None:
    """Hugging Face sends large files from other servers, and those must not see the token."""
    other = SampleHub()
    try:
        for hub in (world.hub, other):
            hub.publish(NAME, sample_model())
        world.hub.repositories[NAME].gated = True
        world.hub.large_files_at = other.url
        address = world.address()
        world.files.addresses.set_token(address.id, SampleHub.TOKEN)
        load = world.files.start_import(world.look_up())
        assert world.failed(load) == "security.egress_refused"
        assert not other.requests

        from nx_engine.contracts.security import EgressPurpose

        world.security.egress.allow(
            "127.0.0.1", other.port, EgressPurpose.MODEL_DOWNLOAD, internal=True
        )
        world.done(world.files.loads.go_on(load.id))
        assert [request.token for request in other.requests] == [None]
        assert all(request.token == SampleHub.TOKEN for request in world.hub.requests)
    finally:
        other.close()


# --- newer versions --------------------------------------------------------------------------------


def test_a_newer_version_is_shown_but_the_fixed_one_stays(world: FilesWorld) -> None:
    first = world.hub.publish(NAME, sample_model())
    entry = world.bring(world.look_up())
    assert entry.revision == first
    assert world.files.newest(entry) == first
    second = world.hub.publish(NAME, sample_model(chat_template__jinja=b"{{ messages }}"))
    assert world.files.newest(entry) == second
    assert world.catalogue.get_model(entry.id).revision == first
    assert world.catalogue.local_files(entry.id).revision == first

    with pytest.raises(AlreadyThereError):
        world.look_up()


def test_a_fixed_version_can_be_chosen(world: FilesWorld) -> None:
    first = world.hub.publish(NAME, sample_model())
    second = world.hub.publish(NAME, sample_model(chat_template__jinja=b"{{ messages }}"))
    candidate = world.look_up(revision=first)
    assert (candidate.record.revision, candidate.newest) == (first, second)
    assert world.look_up().newest is None
    with pytest.raises(AddressError):
        world.look_up(revision="0" * 40)


# --- what an import brings --------------------------------------------------------------------------


def test_an_imported_model_is_an_entry_of_the_catalogue(world: FilesWorld) -> None:
    commit = world.hub.publish(NAME, sample_model())
    entry = world.bring(world.look_up())
    assert entry.id == "sample-model"
    assert entry.kind is ModelKind.IMPORTED
    assert entry.use is ModelUse.CHAT
    assert entry.repository == NAME
    assert entry.revision == commit
    assert entry.publisher.value == "sample-org"
    assert entry.context_length.value == 4096
    assert entry.parameters.value == 2 * 64 * 8
    assert entry.download_bytes.value == len(sample_model()["model.safetensors"])
    assert entry.weights_licence and entry.weights_licence.name == "Apache-2.0"
    assert entry.weights_licence.licence_class is LicenceClass.PERMISSIVE
    assert f"{world.hub.url}/{NAME}/blob/{commit}/" in (entry.weights_licence.url)
    assert entry.architecture and entry.architecture.layers == 2
    assert entry in world.catalogue.list_models()
    assert world.catalogue.licence_check(entry.id, Purpose.BASE).allowed
    assert world.catalogue.licence_check(entry.id, Purpose.TEACHER).allowed
    assert ("catalogue.model_imported", "succeeded") in world.actions()

    world.restart()
    assert world.catalogue.get_model(entry.id) == entry
    assert world.catalogue.check_files(entry.id)


def test_an_unknown_licence_needs_a_person(world: FilesWorld) -> None:
    card = b"---\nlicense: other\nlicense_name: sample-community\n---\n"
    world.hub.publish(NAME, sample_model(README__md=card, LICENSE=b"Only for sample use."))
    candidate = world.look_up()
    assert not candidate.decision.allowed
    with pytest.raises(NotAllowedError, match="Nobody has approved"):
        world.files.start_import(candidate)
    entry = world.bring(candidate, approved_by="Sample Counsel")
    decision = world.catalogue.licence_check(entry.id, Purpose.BASE)
    assert decision.allowed
    # A teacher needs more than that: a licence with limits needs a document.
    assert not world.catalogue.licence_check(entry.id, Purpose.TEACHER).allowed


def test_a_model_without_any_licence_is_refused(world: FilesWorld) -> None:
    world.hub.publish(NAME, sample_model(README__md=b"# Sample"))
    candidate = world.look_up()
    assert candidate.record.licence is None
    with pytest.raises(NotAllowedError, match="unknown means no"):
        world.files.start_import(candidate, approved_by="Sample Counsel")
    named = world.look_up(licence_name="Our contract 12")
    entry = world.bring(named, approved_by="Sample Counsel")
    assert entry.weights_licence and entry.weights_licence.name == "Our contract 12"


def test_a_blocked_model_cannot_be_imported(world: FilesWorld) -> None:
    world.hub.publish("moonshotai/sample-kimi", sample_model())
    candidate = world.look_up("moonshotai/sample-kimi")
    if candidate.decision.allowed:
        block(world, RuleField.PUBLISHER, "moonshotai")
        candidate = world.look_up("moonshotai/sample-kimi")
    assert not candidate.decision.allowed
    with pytest.raises(NotAllowedError):
        world.files.start_import(candidate, approved_by="Sample Counsel")


def test_the_address_has_to_be_allowed_first(world: FilesWorld) -> None:
    entry = world.expect(sample_model())
    address = world.address(allowed=False)
    with pytest.raises(AddressNotAllowedError):
        world.files.download(entry, address_id=address.id)
    with pytest.raises(AddressNotAllowedError):
        world.files.look_up(NAME, known=world.catalogue.find, address_id=address.id)
    assert not world.hub.requests


# --- an address that the organisation has set (DSK-17) ----------------------------------------------


def set_store(monkeypatch: pytest.MonkeyPatch, address: str | None) -> None:
    desktop = FakeDesktop()
    desktop.managed = ManagedSettings(model_store=address)
    provided = registry.current()
    monkeypatch.setattr(
        addresses,
        "registry",
        SimpleNamespace(get=lambda kind: desktop if kind is Desktop else provided.get(kind)),
    )


def test_models_come_only_from_the_address_of_the_organisation(
    world: FilesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = world.expect(sample_model())
    own = world.address()
    set_store(monkeypatch, world.hub.url)

    (address,) = world.files.addresses.list()
    assert (address.name, address.url) == ("Your organisation", world.hub.url)
    assert world.files.status(entry).address == address
    assert world.files.status(entry).allowed, "its host is allowed in this test"
    world.done(world.files.download(entry))
    assert world.files.status(entry).state is FilesState.HERE

    for other in (own.id, "hugging_face"):
        with pytest.raises(SetByOrganisationError) as error:
            world.files.look_up(NAME, known=world.catalogue.find, address_id=other)
        assert "only from 127.0.0.1" in error.value.detail
    with pytest.raises(SetByOrganisationError):
        world.files.addresses.add("Another", "https://models.example")
    with pytest.raises(SetByOrganisationError):
        world.files.addresses.remove(own.id)

    set_store(monkeypatch, None)
    assert [it.name for it in world.files.addresses.list()] == ["Hugging Face", "Mirror"]


def test_the_organisation_can_forbid_every_address(
    world: FilesWorld, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    entry = world.expect(sample_model())
    world.address()
    set_store(monkeypatch, "")

    assert world.files.addresses.list() == []
    status = world.files.status(entry)
    assert (status.address, status.allowed) == (None, False)
    asked = len(world.hub.requests)
    with pytest.raises(SetByOrganisationError, match="only come from files"):
        world.files.download(entry)
    with pytest.raises(SetByOrganisationError):
        world.files.look_up(NAME, known=world.catalogue.find)
    assert len(world.hub.requests) == asked

    folder = tmp_path / "from a stick"
    write(folder, sample_model())
    world.done(world.files.copy(entry, folder))
    assert world.files.status(entry).state is FilesState.HERE


def test_a_load_from_an_address_that_is_forbidden_now_does_not_go_on(
    world: FilesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = world.expect(sample_model(model__safetensors=BIG))
    world.hub.gate.clear()
    load = world.download(entry)
    world.wait_for(lambda: bool(world.hub.requests))
    threading.Timer(0.2, world.hub.gate.set).start()
    set_store(monkeypatch, "https://models.example")
    world.restart()
    assert world.failed(load) == "desktop.set_by_organisation"
    assert world.files.status(entry).state is not FilesState.HERE


# --- models without a tokenizer or a chat template --------------------------------------------------


def test_a_model_without_tokenizer_cannot_be_trained(world: FilesWorld) -> None:
    world.hub.publish(
        NAME,
        sample_model(tokenizer__json=None, tokenizer_config__json=None, chat_template__jinja=None),
    )
    candidate = world.look_up()
    assert any("tokenizer files are missing" in warning for warning in candidate.look.warnings)
    assert any("no chat template" in warning for warning in candidate.look.warnings)
    entry = world.bring(candidate)
    assert world.catalogue.local_files(entry.id).gaps == (
        ModelGap.TOKENIZER,
        ModelGap.CHAT_TEMPLATE,
    )
    for call in (world.catalogue.local_files, world.catalogue.check_files):
        with pytest.raises(ModelIncompleteError) as error:
            call(entry.id, to_train=True)
        assert "tokenizer" in error.value.detail

    # A tokenizer with more words than the model knows belongs to another model.
    wrong = write(
        world.place / "wrong", {"tokenizer.json": as_json({"added_tokens": [{"id": 64}]})}
    )
    with pytest.raises(ModelFilesError, match="belongs to another model"):
        world.files.add_missing(entry, wrong)
    assert world.catalogue.local_files(entry.id)

    right = write(world.place / "right", {"tokenizer.json": as_json(TOKENIZER)})
    before = world.catalogue.local_files(entry.id)
    assert world.files.add_missing(entry, right) == (ModelGap.CHAT_TEMPLATE,)
    template = write(world.place / "one", {"my template.jinja": TEMPLATE.encode()})
    assert world.files.add_missing(entry, template / "my template.jinja") == ()
    local = world.catalogue.check_files(entry.id, to_train=True)
    assert local.weights_digest == before.weights_digest
    assert (local.folder / "chat_template.jinja").read_text("utf-8") == TEMPLATE
    with pytest.raises(ModelFilesError, match="is complete"):
        world.files.add_missing(entry, right)


def test_a_model_of_the_catalogue_can_be_completed_too(world: FilesWorld) -> None:
    entry = world.expect(sample_model(chat_template__jinja=None))
    world.done(world.download(entry))
    with pytest.raises(ModelIncompleteError):
        world.catalogue.local_files(entry.id, to_train=True)
    folder = write(
        world.place / "older", {"tokenizer_config.json": as_json({"chat_template": TEMPLATE})}
    )
    assert world.files.add_missing(entry, folder) == ()
    assert world.catalogue.check_files(entry.id, to_train=True)
    world.restart()
    assert world.catalogue.local_files(entry.id, to_train=True)


def test_nothing_that_fits_in_the_folder(world: FilesWorld) -> None:
    entry = world.expect(sample_model(chat_template__jinja=None))
    world.done(world.download(entry))
    folder = write(world.place / "no", {"unrelated.txt": b"x", "tokenizer.json": as_json({})})
    with pytest.raises(ModelFilesError, match="nothing here that this model lacks"):
        world.files.add_missing(entry, folder)


def test_an_added_file_does_not_come_from_the_source(world: FilesWorld) -> None:
    """The source does not have the chat template, so loading the model again must not ask for it."""
    world.hub.publish(NAME, sample_model(chat_template__jinja=None))
    entry = world.bring(world.look_up())
    folder = write(world.place / "template", {"chat_template.jinja": TEMPLATE.encode()})
    assert world.files.add_missing(entry, folder) == ()
    assert world.files.remove(entry)
    world.done(world.files.download(entry))
    assert world.catalogue.local_files(entry.id).gaps == (ModelGap.CHAT_TEMPLATE,)


# --- from a folder ---------------------------------------------------------------------------------


def test_a_model_comes_from_a_folder(world: FilesWorld) -> None:
    folder = write(world.place / "My model", sample_model(pytorch_model__bin=PICKLE))
    candidate = world.look_into(folder)
    entry = world.bring(candidate)
    assert entry.name == "My model"
    assert entry.repository is None
    local = world.catalogue.local_files(entry.id)
    assert local.revision == entry.revision == local.weights_digest[:40]
    assert TypeAdapter(Commit).validate_python(entry.revision), "a run file takes it"
    assert "pytorch_model.bin" not in local.files
    # The copy is its own. The folder can go, or change.
    (folder / "model.safetensors").write_bytes(b"changed")
    assert world.catalogue.check_files(entry.id)
    with pytest.raises(ModelFilesError, match="no address to ask"):
        world.files.newest(entry)


def test_a_folder_can_stand_in_for_the_network(world: FilesWorld) -> None:
    """For computers without a way to the internet."""
    entry = world.expect(sample_model())
    folder = write(world.place / "usb", sample_model(extra__bin=b"left alone"))
    load = world.files.copy(entry, folder)
    assert load.kind is LoadKind.COPY
    world.done(load)
    assert world.catalogue.check_files(entry.id)
    assert not world.hub.requests


def test_a_folder_with_another_version_is_refused(world: FilesWorld) -> None:
    entry = world.expect(sample_model())
    other = write(world.place / "other", sample_model(config__json=as_json({**CONFIG, "x": 1})))
    assert world.failed(world.files.copy(entry, other)) == "catalogue.model_file_changed"
    (other / "tokenizer.json").unlink()
    with pytest.raises(ModelFilesError, match=r"tokenizer\.json"):
        world.files.copy(entry, other)
    with pytest.raises(AddressError):
        world.files.copy(entry, world.place / "nowhere")


def test_the_store_of_the_hugging_face_library_can_be_used(world: FilesWorld) -> None:
    """There, `snapshots/<commit>/` holds links to files in `blobs/`."""
    blobs, snapshot = world.place / "blobs", world.place / "snapshots" / "sample"
    for folder in (blobs, snapshot):
        folder.mkdir(parents=True)
    for number, (name, content) in enumerate(sample_model().items()):
        (blobs / str(number)).write_bytes(content)
        try:
            (snapshot / name).symlink_to(blobs / str(number))
        except OSError:
            pytest.skip("this account may not create links")
    entry = world.bring(world.look_into(snapshot))
    folder = world.catalogue.local_files(entry.id).folder
    assert not any(path.is_symlink() for path in folder.iterdir())


# --- a private server --------------------------------------------------------------------------------


def test_a_mirror_without_digests_is_said(world: FilesWorld) -> None:
    world.hub.with_digests = False
    world.hub.publish(NAME, sample_model())
    candidate = world.look_up()
    assert any("no digest" in warning for warning in candidate.look.warnings)
    entry = world.bring(candidate)
    status = world.files.status(entry)
    assert "model.safetensors" in status.kept.unproven
    change_one_byte(status.folder / "model.safetensors")
    with pytest.raises(ChangedFileError):
        world.catalogue.check_files(entry.id)


# --- the disk --------------------------------------------------------------------------------------


def test_free_space_is_checked_before_the_start(
    world: FilesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = world.expect(sample_model(model__safetensors=BIG))
    estimate = world.catalogue.fetch_estimate(entry.id)
    size = sum(len(content) for content in sample_model(model__safetensors=BIG).values())
    assert estimate.missing_bytes == size
    monkeypatch.setattr(disks, "free_bytes", lambda path: size)
    with pytest.raises(disks.DiskFullError):
        world.download(entry)
    status = world.files.status(entry)
    assert status.needed == size + disks.NEEDED_FREE
    assert status.free == size
    assert not world.hub.asked_for("model.safetensors")


def test_a_full_disk_in_the_middle_keeps_what_is_there(
    world: FilesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    entry = world.expect(sample_model(model__safetensors=BIG))
    append = loading.Loading._append

    def full(self, stream, partial, digests, size) -> None:  # type: ignore[no-untyped-def]
        if partial.name.startswith("model.safetensors"):
            raise OSError(errno.ENOSPC, "No space left on device")
        append(self, stream, partial, digests, size)

    monkeypatch.setattr(loading.Loading, "_append", full)
    load = world.download(entry)
    world.failed(load)
    problem = world.files.loads.get(load.id).problem
    assert "free" in problem.detail + problem.next_step
    monkeypatch.undo()
    world.done(world.files.loads.go_on(load.id))


# --- fetch, for the modules that need a model --------------------------------------------------------


def test_fetch_waits_until_the_model_is_here(
    world: FilesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = world.expect(sample_model())
    address = world.address()
    monkeypatch.setattr(world.files, "address_of", lambda entry: address)
    told: list[tuple[int, int]] = []
    local = world.catalogue.fetch(
        entry.id, to_train=True, on_progress=lambda done, total: told.append((done, total))
    )
    assert local.folder.is_dir()
    assert told[-1][0] == told[-1][1] > 0
    asked = len(world.hub.requests)
    assert world.catalogue.fetch(entry.id) == local
    assert len(world.hub.requests) == asked
    assert world.catalogue.fetch_estimate(entry.id).missing_bytes == 0


def test_fetch_can_be_cancelled(world: FilesWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = world.expect(sample_model())
    address = world.address()
    monkeypatch.setattr(world.files, "address_of", lambda entry: address)
    world.hub.gate.clear()
    asked = iter([False, True])
    threading.Timer(0.3, world.hub.gate.set).start()
    with pytest.raises(StoppedError):
        world.catalogue.fetch(entry.id, is_cancelled=lambda: next(asked))
    assert world.files.loads.latest(entry.id) is None  # it is part of the run, not a job
    assert world.files.status(entry).state is FilesState.NOT_HERE
    assert world.catalogue.fetch(entry.id)


def test_fetch_asks_the_licence_gate(world: FilesWorld) -> None:
    entry = world.expect(sample_model())
    block(world, RuleField.MODEL, entry.id)
    with pytest.raises(Exception, match="block") as error:
        world.catalogue.fetch(entry.id)
    assert getattr(error.value, "status", 0) == 403
    assert not world.hub.requests


# --- removing --------------------------------------------------------------------------------------


def test_the_files_can_be_deleted(world: FilesWorld) -> None:
    entry = world.expect(sample_model())
    world.done(world.download(entry))
    assert world.files.remove(entry)
    assert not list(names_of(world.models))
    assert world.files.status(entry).state is FilesState.NOT_HERE
    assert world.actions()[-1] == ("catalogue.model_files_removed", "succeeded")


def test_another_workspace_keeps_the_files(world: FilesWorld) -> None:
    entry = world.expect(sample_model())
    world.done(world.download(entry))
    first, world.workspace_id = world.workspace_id, "another-workspace"
    assert world.catalogue.local_files(entry.id)
    assert not world.files.remove(entry)
    world.workspace_id = first
    assert world.catalogue.local_files(entry.id)
    assert world.files.remove(entry)


def test_files_in_use_cannot_be_deleted(world: FilesWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = world.expect(sample_model())
    world.done(world.download(entry))

    def refuse(self: Path, target: Path) -> Path:
        raise PermissionError(13, "in use", str(self))

    monkeypatch.setattr(Path, "replace", refuse)
    with pytest.raises(ModelInUseError):
        world.files.remove(entry)
    monkeypatch.undo()
    assert world.catalogue.local_files(entry.id)


def test_an_imported_model_can_be_taken_out(world: FilesWorld) -> None:
    world.hub.publish(NAME, sample_model())
    entry = world.bring(world.look_up())
    with pytest.raises(NotImportedError):
        world.files.forget(entry, used_by=1)
    world.files.forget(entry, used_by=0)
    assert world.catalogue.find(NAME) is None
    assert world.catalogue.find(entry.id) is None
    with pytest.raises(NotImportedError):
        world.files.forget(world.catalogue.get_model("granite-4.2-3b"), used_by=0)
