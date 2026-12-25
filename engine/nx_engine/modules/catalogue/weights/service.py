"""The files of models: what is here, what can be loaded, and how a new model comes in."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import (
    CatalogueError,
    DecisionCode,
    FetchEstimate,
    LicenceDecision,
    LocalModel,
    ModelEntry,
    ModelGap,
    ModelIncompleteError,
    ModelKind,
    ModelNotOnThisComputerError,
)
from nx_engine.contracts.registry import weights_digest
from nx_engine.contracts.security import LOCAL_USER, Security
from nx_engine.core import disks, jobs
from nx_engine.core.jobs import JobState
from nx_engine.modules.catalogue import store
from nx_engine.modules.catalogue.models import ImportedRow
from nx_engine.modules.catalogue.records import Confirmation
from nx_engine.modules.catalogue.store import OpenSession
from nx_engine.modules.catalogue.weights.addresses import Address, Addresses, AddressNotFoundError
from nx_engine.modules.catalogue.weights.choice import (
    TEMPLATE,
    TOKENIZER_SETTINGS,
    SourceFile,
    is_tokenizer_part,
)
from nx_engine.modules.catalogue.weights.content import check_file, read_json, read_text
from nx_engine.modules.catalogue.weights.licences import APPROVED_BY_THE_CUSTOMER
from nx_engine.modules.catalogue.weights.loading import Loaded, Work, missing_bytes
from nx_engine.modules.catalogue.weights.loads import (
    LOOK_EVERY,
    Jobs,
    Load,
    LoadKind,
    Loads,
    LoadStateError,
    Problem,
    Task,
    tell,
)
from nx_engine.modules.catalogue.weights.look import Look, Record, look_at
from nx_engine.modules.catalogue.weights.problems import (
    ChangedFileError,
    ModelFilesError,
    StoppedError,
)
from nx_engine.modules.catalogue.weights.settings import gaps
from nx_engine.modules.catalogue.weights.shelf import Kept, KeptFile, Shelf, digest_of
from nx_engine.modules.catalogue.weights.source import Folder, Snapshot, Source

_RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?")


class NotAllowedError(CatalogueError):
    code = "catalogue.not_allowed"
    status = 403


class AddressNotAllowedError(NotAllowedError):
    code = "catalogue.address_not_allowed"

    def __init__(self, address: Address) -> None:
        super().__init__(
            f"The app may not load models from {address.hosts[0][0]} yet.",
            next_step="Open the model in the catalogue, choose “Download”, and allow the address.",
        )


class AlreadyThereError(CatalogueError):
    code = "catalogue.model_already_there"
    status = 409

    def __init__(self, entry: ModelEntry) -> None:
        super().__init__(
            f"This model is already in the catalogue: {entry.name}.",
            next_step="Open it there. The app has checked the version that the catalogue names.",
        )
        self.model_id = entry.id


class NotImportedError(CatalogueError):
    code = "catalogue.model_not_imported"
    status = 409
    next_step = "Block the model with a rule instead."


class FilesState(StrEnum):
    HERE = "here"
    NOT_HERE = "not_here"
    LOADING = "loading"
    PAUSED = "paused"
    FAILED = "failed"
    DAMAGED = "damaged"


@dataclass(frozen=True, slots=True, kw_only=True)
class FilesStatus:
    """Everything that the screen shows about the files of one model."""

    state: FilesState
    is_checking: bool
    size: int | None
    missing: int | None
    free: int
    needed: int | None
    """What has to be free on the disk, with some room to spare."""

    address: Address | None
    """None when the model can only come from a folder."""

    allowed: bool
    """Whether the user has allowed this address."""

    seconds: float | None
    """How long the rest takes at the usual speed of this computer."""

    kept: Kept | None
    load: Load | None
    problem: Problem | None
    folder: Path | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Candidate:
    """A model that the user wants to import, before anything large is loaded."""

    record: Record
    look: Look
    came_from: str
    address: Address | None
    folder: Path | None
    newest: str | None
    """The commit that the publisher shows now, when it is another one."""

    free: int
    decision: LicenceDecision

    @property
    def needed(self) -> int:
        return self.look.size + disks.NEEDED_FREE

    @property
    def needs_approval(self) -> bool:
        return self.decision.code is DecisionCode.CONDITION_NOT_CONFIRMED


@cache
def installed_lists() -> Mapping[str, Mapping[str, Any]]:
    """The files of each model of the installed catalogue, with size and SHA-256. They come with
    the app, so also a wrong server or a changed copy of a model is found."""
    file = resources.files("nx_engine.modules.catalogue").joinpath("data", "files.json")
    data: dict[str, dict[str, Any]] = json.loads(file.read_text("utf-8"))["models"]
    return data


class ModelFiles:
    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        security: Security,
        clock: Callable[[], datetime],
        folder: Callable[[], Path],
        workspace_id: Callable[[], str],
        judge: Callable[[ModelEntry], LicenceDecision],
        lists: Mapping[str, Mapping[str, Any]] | None = None,
        jobs: Jobs = cast(Jobs, jobs),  # noqa: B008 - the module itself
    ) -> None:
        """`judge` asks the licence gate about a model that is not in the catalogue yet."""
        self._session = session
        self._read = read_session
        self._audit = security.audit
        self._clock = clock
        self._workspace_id = workspace_id
        self._judge = judge
        self._lists = installed_lists() if lists is None else lists
        self.shelf = Shelf(folder)
        self.addresses = Addresses(
            session=session,
            read_session=read_session,
            audit=security.audit,
            secrets=security.secrets,
            egress=security.egress,
            clock=clock,
        )
        self.loads = Loads(
            session=session,
            read_session=read_session,
            shelf=self.shelf,
            addresses=self.addresses,
            audit=security.audit,
            clock=clock,
            is_here=self._is_here,
            keep=self._keep,
            check=self._check_all,
            jobs=jobs,
        )

    # --- imported models ---------------------------------------------------

    def imported(self) -> list[ModelEntry]:
        with self._read() as session:
            rows = session.scalars(select(ImportedRow).order_by(ImportedRow.model_id))
            return [_record(row).to_entry() for row in rows]

    def record(self, model_id: str) -> Record | None:
        with self._read() as session:
            row = session.get(ImportedRow, model_id)
            return _record(row) if row else None

    def forget(self, entry: ModelEntry, used_by: int) -> None:
        """Take an imported model out of the catalogue, with its files."""
        if entry.kind is not ModelKind.IMPORTED:
            raise NotImportedError(f"{entry.name} came with the app, so it stays on the list.")
        if used_by:
            raise NotImportedError(
                f"{used_by} model lines have used {entry.name}, so their history needs it."
            )
        self.remove(entry)
        with self._session() as session:
            self._note("catalogue.model_removed", entry, {}, session)
            session.delete(session.get_one(ImportedRow, entry.id))
        tell(entry.id)

    # --- what is here ------------------------------------------------------

    def local(self, entry: ModelEntry, *, to_train: bool = False) -> LocalModel:
        kept = self._kept(entry)
        if kept is None:
            raise ModelNotOnThisComputerError(entry.name, next_step=self._how_far(entry))
        kept = self.shelf.claim(self.shelf.look(kept), self._workspace_id())
        return self._ready(kept, to_train)

    def check(self, entry: ModelEntry, *, to_train: bool = False) -> LocalModel:
        kept = self._kept(entry)
        if kept is None:
            raise ModelNotOnThisComputerError(entry.name, next_step=self._how_far(entry))
        self.shelf.look(kept)
        return self._ready(self.shelf.read_all(kept, now=self._clock()), to_train)

    def _ready(self, kept: Kept, to_train: bool) -> LocalModel:
        if to_train and kept.gaps:
            raise ModelIncompleteError(kept.name, kept.gaps)
        return self.shelf.local(kept)

    def _how_far(self, entry: ModelEntry) -> str | None:
        load = self.loads.latest(entry.id)
        if load is None or not load.is_active or not load.total_bytes:
            return None
        return (
            f"{100 * load.done_bytes // load.total_bytes}% of it is here. Wait until the download "
            "has ended, or continue it when it is paused."
        )

    def _kept(self, entry: ModelEntry) -> Kept | None:
        """What is on the disk, when its digests are the ones that the app expects."""
        if entry.revision is None or entry.kind in (ModelKind.HOSTED, ModelKind.TUNED):
            return None
        kept = self.shelf.get(entry.id, entry.revision)
        if kept is None:
            return None
        expected = {file.name: file.sha256 for file in self._expected(entry)}
        for name, file in kept.files.items():
            if name in expected:
                fits = expected[name] == file.sha256
            else:
                fits = name in kept.added and is_tokenizer_part(name)
            if not fits:
                raise ChangedFileError(
                    f"“{name}” of {entry.name} is not the file that the app expects."
                )
        if missing := expected.keys() - kept.files.keys():
            raise ChangedFileError(f"“{min(missing)}” of {entry.name} is missing.")
        return kept

    def _expected(self, entry: ModelEntry) -> tuple[SourceFile, ...]:
        """The files of this model with their digests, as the app knows them. Empty when it
        does not know them."""
        if entry.kind is ModelKind.IMPORTED:
            with self._read() as session:
                row = session.get(ImportedRow, entry.id)
                known = json.loads(row.files) if row else {}
        else:
            known = self._lists.get(entry.id, {}).get("files", {})
        return tuple(
            SourceFile(name=name, size=size, sha256=sha256)
            for name, (size, sha256) in known.items()
        )

    def estimate(self, entry: ModelEntry) -> FetchEstimate:
        try:
            if self._kept(entry) is not None:
                return FetchEstimate(missing_bytes=0, seconds=0.0)
        except ChangedFileError:
            pass
        files = self._expected(entry)
        if not files or entry.revision is None:
            return FetchEstimate(missing_bytes=entry.download_bytes.value)
        there = self.shelf.unfinished(entry.id, entry.revision)
        if not there.exists():  # then only the damaged files of the finished one come again
            there = self.shelf.place(entry.id, entry.revision)
        missing = missing_bytes(there, files)
        speed = self.loads.usual_speed()
        return FetchEstimate(missing_bytes=missing, seconds=missing / speed if speed else None)

    def status(self, entry: ModelEntry) -> FilesStatus:
        problem: Problem | None = None
        kept: Kept | None = None
        state = FilesState.NOT_HERE
        try:
            kept = self._kept(entry)
            if kept is not None:
                kept = self.shelf.look(kept)
                state = FilesState.HERE
        except ChangedFileError as error:
            state = FilesState.DAMAGED
            problem = Problem(code=error.code, detail=error.detail, next_step=error.next_step)
        load = self.loads.latest(entry.id)
        if kept is None and state is FilesState.NOT_HERE:
            state = self._state_of(load)
            if load and state is FilesState.FAILED:
                problem = load.problem
        address = self.address_of(entry)
        files = self._expected(entry)
        estimate = self.estimate(entry)
        missing = estimate.missing_bytes if state is not FilesState.HERE else 0
        return FilesStatus(
            state=state,
            is_checking=load is not None and load.kind is LoadKind.CHECK and load.is_active,
            size=sum(file.size or 0 for file in files) or entry.download_bytes.value,
            missing=missing,
            free=disks.free_bytes(self.shelf.folder),
            needed=None if missing is None else missing + disks.NEEDED_FREE,
            address=address,
            allowed=address is not None and self.addresses.is_allowed(address),
            seconds=estimate.seconds if missing else 0.0,
            kept=kept,
            load=load,
            problem=problem,
            folder=self.shelf.place(entry.id, entry.revision) / "files"
            if kept and entry.revision
            else None,
        )

    def state(self, entry: ModelEntry, load: Load | None) -> FilesState | None:
        """The same in one word, for a list. It does not look at the files themselves."""
        if entry.revision is None or entry.kind in (ModelKind.HOSTED, ModelKind.TUNED):
            return None
        try:
            if self._kept(entry) is not None:
                return FilesState.HERE
        except ChangedFileError:
            return FilesState.DAMAGED
        return self._state_of(load)

    def _state_of(self, load: Load | None) -> FilesState:
        """What the last load says about a model that is not here."""
        if load is None or load.kind is LoadKind.CHECK:
            return FilesState.NOT_HERE
        if load.is_active:
            return FilesState.PAUSED if load.state is JobState.PAUSED else FilesState.LOADING
        return FilesState.FAILED if self.loads.can_go_on(load) else FilesState.NOT_HERE

    def address_of(self, entry: ModelEntry) -> Address | None:
        if entry.repository is None:
            return None
        if entry.kind is not ModelKind.IMPORTED:
            return self.addresses.usual()
        record = self.record(entry.id)
        if record is None or record.address_id is None:
            return None
        if self.addresses.is_set_by_organisation:  # Its own address may be closed now.
            return self.addresses.usual()
        try:
            return self.addresses.get(record.address_id)
        except AddressNotFoundError:
            return None

    # --- bringing a model of the catalogue here ----------------------------

    def download(self, entry: ModelEntry, *, address_id: str | None = None) -> Load:
        """Load a model of the catalogue at its fixed commit. A private server may stand in for
        Hugging Face, because the app knows the digest of each file."""
        self._refuse_blocked(entry)
        return self._start(self._download_of(entry, address_id))

    def check_download(self, entry: ModelEntry) -> None:
        """Raise what a download would raise now, and start nothing. Fine when the files are here."""
        if self.status(entry).state is FilesState.HERE:
            return
        self._refuse_blocked(entry)
        self._need_space(self._download_of(entry))

    def _refuse_blocked(self, entry: ModelEntry) -> None:
        """A model with open conditions may come here, but not one that a rule forbids."""
        decision = self._judge(entry)
        if decision.code in (DecisionCode.BLOCKED_BY_RULE, DecisionCode.UNKNOWN_TERMS):
            raise NotAllowedError(decision.reason, next_step=decision.next_step)

    def _download_of(self, entry: ModelEntry, address_id: str | None = None) -> Task:
        # Where the organisation allows no address, `get` says so.
        ask = address_id or self.addresses.is_set_by_organisation
        address = self.addresses.get(address_id) if ask else self.address_of(entry)
        files = self._expected(entry)
        if address is None or entry.repository is None or entry.revision is None or not files:
            raise ModelFilesError(
                f"The app does not know where to load {entry.name} from.",
                next_step="Load its files from a folder.",
            )
        if not self.addresses.is_allowed(address):
            raise AddressNotAllowedError(address)
        return Task(
            model_id=entry.id,
            name=entry.name,
            kind=LoadKind.DOWNLOAD,
            revision=entry.revision,
            came_from=f"{address.hosts[0][0]}/{entry.repository}",
            address_id=address.id,
            repository=entry.repository,
            files=files,
        )

    def copy(self, entry: ModelEntry, folder: Path) -> Load:
        """Take a model of the catalogue from a folder. Its digests have to fit."""
        self._refuse_blocked(entry)
        there = {file.name for file in Folder.at(folder).files}
        files = self._expected(entry)
        if not files or entry.revision is None:
            raise ModelFilesError(f"The app does not know the files of {entry.name}.")
        missing = [file.name for file in files if file.name not in there]
        if missing:
            raise ModelFilesError(
                f"The folder does not hold all files of {entry.name}. {len(missing)} are missing, "
                f"for example “{missing[0]}”.",
                next_step=f"Copy the whole repository {entry.repository or ''} at the commit "
                f"{entry.revision[:12]} into the folder.",
            )
        return self._start(
            Task(
                model_id=entry.id,
                name=entry.name,
                kind=LoadKind.COPY,
                revision=entry.revision,
                came_from=f"folder {folder.name}",
                folder=str(folder),
                files=files,
            )
        )

    def _need_space(self, task: Task) -> None:
        disks.need_space(self.shelf.folder, self.loads.missing(task) + disks.NEEDED_FREE)

    def _start(self, task: Task) -> Load:
        if task.kind is not LoadKind.CHECK and task.revision:
            self._need_space(task)
        return self.loads.start(task)

    def fetch(
        self,
        entry: ModelEntry,
        *,
        to_train: bool = False,
        on_progress: Callable[[int, int], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> LocalModel:
        try:
            return self.local(entry, to_train=to_train)
        except ModelNotOnThisComputerError:
            pass
        # In the thread of the caller's own job, because a job that waits for another one can wait
        # for ever: only a few run at once.
        running, is_mine = self.loads.begin(self._download_of(entry))
        while not running.over.wait(LOOK_EVERY):
            if is_cancelled and is_cancelled():
                if is_mine:
                    running.stop()
                raise StoppedError(f"The download of {entry.name} was stopped.")
            if on_progress:
                on_progress(running.work.done, running.work.total)
        running.result()
        if on_progress:
            on_progress(running.work.total, running.work.total)
        return self.local(entry, to_train=to_train)

    def start_check(self, entry: ModelEntry) -> Load:
        """Read every byte of a model that is here, in the background."""
        kept = self._kept(entry)
        if kept is None:
            raise ModelNotOnThisComputerError(entry.name)
        files = tuple(
            SourceFile(name=name, size=file.size, sha256=file.sha256)
            for name, file in kept.files.items()
        )
        return self._start(
            Task(
                model_id=entry.id,
                name=entry.name,
                kind=LoadKind.CHECK,
                revision=entry.revision,
                came_from="this computer",
                files=files,
            )
        )

    def _check_all(self, task: Task, work: Work) -> None:
        assert task.revision is not None
        kept = self.shelf.get(task.model_id, task.revision)
        if kept is None:
            raise ModelNotOnThisComputerError(task.name)
        self.shelf.look(kept)
        self.shelf.read_all(
            kept,
            now=self._clock(),
            report=lambda size: work.add(size, received=False),
            is_stopped=work.stop.is_set,
        )

    def _is_here(self, task: Task) -> bool:
        """Whether an earlier start of the same work has already done everything."""
        if task.revision is None or (task.record and self.record(task.model_id) is None):
            return False
        kept = self.shelf.get(task.model_id, task.revision)
        if kept is None:
            return False
        for file in task.files:
            there = kept.files.get(file.name)
            if there is None or file.sha256 not in (None, there.sha256):
                return False
        try:
            self.shelf.claim(self.shelf.look(kept), self._workspace_id())
        except ChangedFileError:
            return False
        return True

    def _keep(self, task: Task, loaded: Loaded, part: Path) -> Callable[[Session], None]:
        """Put a complete model on the shelf. Returns what has to be saved with it."""
        now = self._clock()
        weights = {n: f for n, f in loaded.files.items() if n.endswith(".safetensors")}
        # A folder has no commit. Its digest gets the length of one, because a run file takes no other.
        revision = task.revision or weights_digest({n: f.sha256 for n, f in weights.items()})[:40]
        kept = Kept(
            model_id=task.model_id,
            name=task.name,
            revision=revision,
            came_from=task.came_from,
            kept_at=now,
            checked_at=now,
            files=loaded.files,
            unproven=loaded.unproven,
            gaps=loaded.gaps,
            workspaces=(self._workspace_id(),),
        )
        self.shelf.finish(kept, part)

        def save(session: Session) -> None:
            if task.record is None:
                return
            record = replace(
                task.record,
                revision=revision,
                shape=loaded.shape,
                parameters=loaded.parameters,
                download_bytes=sum(file.size for file in weights.values()),
            )
            session.merge(
                ImportedRow(
                    model_id=record.model_id,
                    revision=revision,
                    record=json.dumps(record.to_json(), ensure_ascii=False),
                    files=_files_json(loaded.files),
                    imported_at=now,
                    imported_by=LOCAL_USER.name,
                )
            )
            details = {
                "source": task.came_from[:300],
                "revision": revision,
                "licence": record.licence.name if record.licence else None,
                "approved_by": task.approved_by,
                "weights_digest": kept.weights_digest,
                "unproven_file_count": len(loaded.unproven),
            }
            self._note("catalogue.model_imported", record.to_entry(), details, session)
            if task.approved_by and record.licence:
                store.add_confirmation(
                    session,
                    Confirmation(
                        model_id=record.model_id,
                        condition_id=APPROVED_BY_THE_CUSTOMER,
                        licence_version=record.licence.version,
                        confirmed_by=task.approved_by,
                        confirmed_at=now,
                    ),
                )

        return save

    # --- importing another model -------------------------------------------

    def look_up(
        self,
        repository: str,
        *,
        known: Callable[[str], ModelEntry | None],
        revision: str | None = None,
        address_id: str | None = None,
        licence_name: str | None = None,
    ) -> Candidate:
        """Read the small files of a repository, and say what an import would bring."""
        address = self.addresses.get(address_id)
        repository = repository.strip().removeprefix(f"{address.url}/").strip("/")
        same = known(repository)
        if same is not None and same.repository == repository:
            raise AlreadyThereError(same)
        if not self.addresses.is_allowed(address):
            raise AddressNotAllowedError(address)
        hub = self.addresses.hub(address)
        snapshot = hub.snapshot(repository, (revision or "").strip() or None)
        newest = hub.newest(repository) if revision else None
        return self._candidate(
            snapshot,
            name=repository.split("/")[-1],
            known=known,
            licence_name=licence_name,
            came_from=f"{address.hosts[0][0]}/{repository}",
            address=address,
            newest=newest if newest != snapshot.commit else None,
        )

    def look_into(
        self,
        folder: Path,
        *,
        known: Callable[[str], ModelEntry | None],
        name: str | None = None,
        licence_name: str | None = None,
    ) -> Candidate:
        """The same for a folder."""
        source = Folder.at(folder)
        return self._candidate(
            source,
            name=(name or "").strip() or folder.name,
            known=known,
            licence_name=licence_name,
            came_from=f"folder {folder.name}",
            folder=folder,
        )

    def _candidate(
        self,
        source: Source,
        *,
        name: str,
        known: Callable[[str], ModelEntry | None],
        licence_name: str | None,
        came_from: str,
        address: Address | None = None,
        folder: Path | None = None,
        newest: str | None = None,
    ) -> Candidate:
        today = self._clock().date()
        said = (licence_name or "").strip() or None
        look = look_at(source, read_on=today, said=said)
        hub = source if isinstance(source, Snapshot) else None
        weights = [file.size or 0 for file in look.files if file.name.endswith(".safetensors")]
        record = Record(
            model_id=free_id(name, known),
            name=name[:120],
            use=look.use,
            publisher=hub.owner if hub else None,
            repository=hub.repository if hub else None,
            revision=hub.commit if hub else "",
            link=source.link,
            address_id=address.id if address else None,
            read_on=today,
            licence=look.licence.licence,
            licence_note=look.licence.note,
            shape=look.shape,
            download_bytes=sum(weights) or None,
        )
        return Candidate(
            record=record,
            look=look,
            came_from=came_from,
            address=address,
            folder=folder,
            newest=newest,
            free=disks.free_bytes(self.shelf.folder),
            decision=self._judge(record.to_entry()),
        )

    def start_import(self, candidate: Candidate, *, approved_by: str | None = None) -> Load:
        """Load it, and put it into the catalogue when every check has passed."""
        decision = candidate.decision
        approved_by = (approved_by or "").strip() or None
        if decision.code is DecisionCode.CONDITION_NOT_CONFIRMED:
            if approved_by is None:
                raise NotAllowedError(
                    "Nobody has approved the licence of this model yet.",
                    next_step="Read the licence, and enter who approved it for your company.",
                )
        elif decision.code is DecisionCode.UNKNOWN_TERMS:
            raise NotAllowedError(
                "The files name no licence, and unknown means no.",
                next_step="Find out which licence the model has, and enter its name.",
            )
        elif not decision.allowed:
            raise NotAllowedError(decision.reason, next_step=decision.next_step)
        disks.need_space(self.shelf.folder, candidate.needed)
        return self.loads.start(
            Task(
                model_id=candidate.record.model_id,
                name=candidate.record.name,
                kind=LoadKind.COPY if candidate.folder else LoadKind.DOWNLOAD,
                revision=candidate.record.revision or None,
                came_from=candidate.came_from,
                address_id=candidate.record.address_id,
                repository=candidate.record.repository,
                folder=str(candidate.folder) if candidate.folder else None,
                files=candidate.look.files,
                record=candidate.record,
                approved_by=approved_by,
            )
        )

    # --- a newer version ----------------------------------------------------

    def newest(self, entry: ModelEntry) -> str:
        """Ask the source which commit it shows now. The fixed one stays in use."""
        address = self.address_of(entry)
        if address is None or entry.repository is None:
            raise ModelFilesError(
                f"{entry.name} came from a folder, so there is no address to ask.",
                next_step="Ask whoever gave you the files.",
            )
        if not self.addresses.is_allowed(address):
            raise AddressNotAllowedError(address)
        return self.addresses.hub(address).newest(entry.repository)

    # --- removing and completing --------------------------------------------

    def remove(self, entry: ModelEntry) -> bool:
        """Delete the files from this computer. The model stays in the catalogue. Returns False
        when another workspace still needs them."""
        load = self.loads.latest(entry.id)
        if load and load.is_active:
            raise LoadStateError(
                f"The app is still working on {entry.name}.", next_step="Cancel that first."
            )
        if entry.revision:
            self.shelf.drop_unfinished(entry.id, entry.revision)
        kept = self.shelf.get(entry.id, entry.revision or "")
        if kept is None:
            return True
        self._note("catalogue.model_files_removed", entry, {"byte_count": kept.size})
        is_gone = self.shelf.let_go(kept, self._workspace_id())
        tell(entry.id)
        return is_gone

    def add_missing(self, entry: ModelEntry, path: Path) -> tuple[ModelGap, ...]:
        """Add the tokenizer or the chat template from a folder or a file, and say what is still
        missing. Files that the model has already are never replaced."""
        kept = self._kept(entry)
        if kept is None:
            raise ModelNotOnThisComputerError(entry.name)
        if not kept.gaps:
            raise ModelFilesError(
                f"{entry.name} is complete.", next_step="Nothing has to be added."
            )
        found = _missing_parts(path, kept)
        if not found:
            raise ModelFilesError(
                "There is nothing here that this model lacks.",
                next_step=f"Choose the folder or the file with the {_in_words(kept.gaps)}.",
            )
        place = self.shelf.place(kept.model_id, kept.revision)
        files, vocabulary = dict(kept.files), entry.architecture
        for name, content in found.items():
            new = place / "added.part"
            disks.write_safely(new, content)
            try:
                check_file(new, name)
                if name == "tokenizer.json" and vocabulary:
                    _fits(content, vocabulary.vocabulary_size, entry.name)
            except CatalogueError:
                disks.remove(new)
                raise
            target = place / "files" / name
            target.parent.mkdir(exist_ok=True)
            disks.replace(new, target)
            now = target.stat()
            files[name] = KeptFile(now.st_size, digest_of(target), now.st_mtime_ns)
        settings: dict[str, Any] = {}
        if TOKENIZER_SETTINGS in files:
            text = read_text(place / "files" / TOKENIZER_SETTINGS, TOKENIZER_SETTINGS)
            settings = read_json(text, TOKENIZER_SETTINGS)
        completed = replace(
            kept,
            files=files,
            added=(*kept.added, *found),
            gaps=gaps(frozenset(files), settings),
        )
        with self._session() as session:
            self._note(
                "catalogue.model_files_added", entry, {"files": ", ".join(found)[:300]}, session
            )
        self.shelf.write(completed)
        return completed.gaps

    # --- helpers -----------------------------------------------------------

    def _note(
        self,
        action: str,
        entry: ModelEntry,
        details: Mapping[str, str | int | None],
        session: Session | None = None,
    ) -> None:
        self._audit.record(action, "model", entry.id, details, session=session)


def free_id(name: str, known: Callable[[str], ModelEntry | None]) -> str:
    """A short name for folders and links that no other model has."""
    base = re.sub(r"[^a-z0-9.]+", "-", name.lower()).strip("-.")[:80].strip("-.") or "model"
    if _RESERVED.fullmatch(base):  # Windows keeps these names for itself
        base = f"model-{base}"
    number, found = 1, base
    while known(found) is not None:
        number += 1
        found = f"{base}-{number}"
    return found


def _record(row: ImportedRow) -> Record:
    return Record.from_json(json.loads(row.record))


def _files_json(files: Mapping[str, KeptFile]) -> str:
    return json.dumps({name: [file.size, file.sha256] for name, file in files.items()})


def _in_words(missing: tuple[ModelGap, ...]) -> str:
    words = {ModelGap.TOKENIZER: "tokenizer files", ModelGap.CHAT_TEMPLATE: "chat template"}
    return " and the ".join(words[gap] for gap in missing)


def _missing_parts(path: Path, kept: Kept) -> dict[str, bytes]:
    """Files at this path that fill a gap, with the names that the model needs."""
    if path.is_file():
        name = TEMPLATE if path.suffix == ".jinja" else path.name
        there = {name: path}
    else:
        there = {file.name: path / file.name for file in Folder.at(path).files}
    wanted = {name: file for name, file in there.items() if is_tokenizer_part(name)}
    if ModelGap.TOKENIZER not in kept.gaps:
        wanted = {n: f for n, f in wanted.items() if "chat_template" in n}
    found = {
        name: read_text(file, name).encode()
        if name.endswith((".json", ".jinja", ".txt"))
        else file.read_bytes()
        for name, file in wanted.items()
        if name not in kept.files
    }
    has_template = any("chat_template" in name for name in found)
    settings = there.get(TOKENIZER_SETTINGS)
    if ModelGap.CHAT_TEMPLATE in kept.gaps and not has_template and settings:
        # Older models keep the template inside this file.
        inside = read_json(read_text(settings, TOKENIZER_SETTINGS), TOKENIZER_SETTINGS)
        if isinstance(inside.get("chat_template"), str):
            found[TEMPLATE] = inside["chat_template"].encode()
    return found


def _fits(content: bytes, vocabulary: int, model_name: str) -> None:
    """The tokenizer of another model would give numbers that this model does not know."""
    data = json.loads(content)
    words = (data.get("model") or {}).get("vocab") or {}
    numbers = list(words.values()) if isinstance(words, dict) else [len(words) - 1]
    numbers += [token.get("id", 0) for token in data.get("added_tokens") or ()]
    if max(numbers, default=0) >= vocabulary:
        raise ModelFilesError(
            f"This tokenizer has more words than {model_name} knows, so it belongs to another model.",
            next_step="Look for the tokenizer files of this model.",
        )
