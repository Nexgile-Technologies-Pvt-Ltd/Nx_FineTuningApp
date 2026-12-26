"""The real service for model files, with a made-up Hugging Face on this computer."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from nx_engine.contracts.catalogue import Catalogue, ModelEntry
from nx_engine.core import host, registry
from nx_engine.core.jobs import FINAL, JobState
from nx_engine.modules.catalogue.service import CatalogueService
from nx_engine.modules.catalogue.weights.addresses import Address
from nx_engine.modules.catalogue.weights.loads import Load
from nx_engine.modules.catalogue.weights.service import Candidate

from .jobs_here import JobsHere
from .sample_hub import SampleHub, StreamingSecurity
from .support import SMALL, World

NAME = "sample-org/sample-model"


class FilesWorld(World):
    """`files` is the part under test. `hub` stands in for a private server, and `place` for a
    folder of the user."""

    def __init__(self, hub: SampleHub, place: Path, security: Any = None) -> None:
        self.hub = hub
        self.place = place
        self.lists: dict[str, dict[str, Any]] = {}
        self.workspace_id = host.workspace().id
        self.jobs = JobsHere()
        super().__init__(security or StreamingSecurity())

    def open(self) -> CatalogueService:
        service = CatalogueService(
            security=self.security,
            projects=self.projects,
            documents=self.documents,
            versions=self.registry,
            clock=lambda: self.now,
            workspace_id=lambda: self.workspace_id,
            file_lists=self.lists,
            load_jobs=self.jobs,
            **self.options(),
        )
        service.files.loads.wait = lambda seconds: None
        registry.current().provide(Catalogue, service)  # the job looks for it there
        return service

    def options(self) -> dict[str, Any]:
        """More for the service."""
        return {}

    @property
    def files(self) -> Any:
        return self.catalogue.files

    @property
    def models(self) -> Path:
        folder: Path = self.files.shelf.folder
        return folder

    def restart(self) -> None:
        """As closing and opening the app does."""
        self.close()
        self.catalogue = self.open()
        self.jobs.open()

    def close(self) -> None:
        self.jobs.close()
        self.files.loads.close()

    # --- short ways to a situation ------------------------------------------

    def address(self, *, allowed: bool = True) -> Address:
        found = [a for a in self.files.addresses.list() if a.url == self.hub.url]
        address: Address = found[0] if found else self.files.addresses.add("Mirror", self.hub.url)
        if allowed:
            self.files.addresses.allow(address, internal=True)
        return address

    def expect(self, files: dict[str, bytes], model_id: str = SMALL) -> ModelEntry:
        """Say that the installed catalogue lists these files for one of its models, and offer
        them at the private server."""
        entry = self.catalogue.get_model(model_id)
        assert entry.repository and entry.revision
        self.lists[model_id] = {
            "commit": entry.revision,
            "files": {
                name: [len(content), hashlib.sha256(content).hexdigest()]
                for name, content in files.items()
            },
        }
        self.hub.publish(entry.repository, files)
        self.hub.repositories[entry.repository].versions[entry.revision] = files
        return entry

    def download(self, entry: ModelEntry) -> Load:
        load: Load = self.files.download(entry, address_id=self.address().id)
        return load

    def look_up(self, name: str = NAME, **options: Any) -> Candidate:
        candidate: Candidate = self.files.look_up(
            name, known=self.catalogue.find, address_id=self.address().id, **options
        )
        return candidate

    def look_into(self, folder: Path, **options: Any) -> Candidate:
        candidate: Candidate = self.files.look_into(folder, known=self.catalogue.find, **options)
        return candidate

    def bring(self, candidate: Candidate, **options: Any) -> ModelEntry:
        self.done(self.files.start_import(candidate, **options))
        return self.catalogue.get_model(candidate.record.model_id)

    def wait_for(self, is_so: Callable[[], bool], what: str = "it") -> None:
        end = time.monotonic() + 60  # The Windows computers of GitHub are slow.
        while not is_so():
            assert time.monotonic() < end, f"{what} did not happen"
            time.sleep(0.01)

    def ended(self, load: Load) -> Load:
        self.wait_for(lambda: self.files.loads.get(load.id).state in FINAL, "the end")
        found: Load = self.files.loads.get(load.id)
        return found

    def done(self, load: Load) -> Load:
        found = self.ended(load)
        assert found.state is JobState.SUCCEEDED, found.problem
        return found

    def failed(self, load: Load) -> str:
        """The code of the problem."""
        found = self.ended(load)
        assert found.state is JobState.FAILED and found.problem, found
        return found.problem.code

    def actions(self) -> list[tuple[str, str]]:
        return [(e.action, e.result.value) for e in self.security.audit.entries]
