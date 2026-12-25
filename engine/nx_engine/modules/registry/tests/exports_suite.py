"""What every ``Exports`` has to do. The module and the stand-in run the same tests."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from nx_engine.contracts.registry import (
    ExportNotFoundError,
    Exports,
    ExportWanted,
    FileKind,
    NotAnExportError,
    VersionNotFoundError,
    VersionOrigin,
    VersionStatus,
)
from nx_engine.fakes.registry import SAMPLE_LINE_ID

NOTE = "From the desktop of the sample team."
NOBODY = "01900000-0000-7000-8099-000000000001"


@dataclass(frozen=True, slots=True, kw_only=True)
class Pair:
    """Two workspaces: a version goes out of the first one, and into the second one."""

    here: Exports
    there: Exports
    version_id: str
    folder: Path

    def file(self) -> Path:
        export = self.here.prepare(self.version_id, ExportWanted())
        path = self.folder / "it arrived.zip"
        path.write_bytes(b"".join(self.here.stream(export.id)))
        return path


class ExportsContractSuite:
    @pytest.fixture
    def pair(self) -> Pair:
        raise NotImplementedError

    def test_what_can_be_in_it_is_known_first(self, pair: Pair) -> None:
        choice = pair.here.choice(pair.version_id)
        assert choice.model
        assert choice.licences
        with pytest.raises(VersionNotFoundError):
            pair.here.choice(NOBODY)

    def test_an_export_is_the_same_byte_for_byte_each_time(self, pair: Pair) -> None:
        export = pair.here.prepare(pair.version_id, ExportWanted())
        first = b"".join(pair.here.stream(export.id))
        assert first == b"".join(pair.here.stream(export.id))
        assert pair.here.get(export.id) == export
        assert export.version_id == export.content.version.id == pair.version_id
        assert any(file.kind is FileKind.GUIDE for file in export.content.files)

    def test_an_unknown_export_says_so(self, pair: Pair) -> None:
        with pytest.raises(ExportNotFoundError):
            pair.here.get(NOBODY)
        with pytest.raises(ExportNotFoundError):
            b"".join(pair.here.stream(NOBODY))

    def test_a_look_changes_nothing_and_leaves_the_file(self, pair: Pair) -> None:
        file = pair.file()
        before = file.read_bytes()
        look = pair.there.look(file)
        assert look.content.version.id == pair.version_id
        assert look.size_bytes == len(before)
        assert file.read_bytes() == before

    @pytest.mark.parametrize("kept", [0.0, 0.5, 0.999])
    def test_a_file_that_was_cut_off_is_refused_and_stays(self, pair: Pair, kept: float) -> None:
        file = pair.file()
        data = file.read_bytes()
        file.write_bytes(data[: int(len(data) * kept)])
        with pytest.raises(NotAnExportError):
            pair.there.look(file)
        with pytest.raises(NotAnExportError):
            pair.there.take_in(file, line_id=SAMPLE_LINE_ID, note=NOTE)
        assert file.exists()  # the transfer can go on

    def test_it_becomes_one_candidate_also_when_it_comes_twice(self, pair: Pair) -> None:
        file = pair.file()
        first = pair.there.take_in(file, line_id=SAMPLE_LINE_ID, note=NOTE)
        assert first.version.status is VersionStatus.CANDIDATE
        assert first.version.origin is VersionOrigin.IMPORT
        assert (first.version.line_id, first.version.scores) == (SAMPLE_LINE_ID, ())
        assert NOTE in (first.version.note or "")
        assert file.exists()
        again = pair.there.take_in(file, line_id=SAMPLE_LINE_ID, note=NOTE)
        assert again.version.id == first.version.id
