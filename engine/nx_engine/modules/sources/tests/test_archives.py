from __future__ import annotations

import io
import zipfile

import pytest

from nx_engine.modules.sources.archives import (
    ArchiveLimits,
    ArchiveMember,
    clean_path,
    read_archive,
)
from nx_engine.modules.sources.filetypes import GZIP, TAR, ZIP
from nx_engine.modules.sources.problems import ProblemCode
from nx_engine.modules.sources.tests import samples


def read(
    data: bytes, media_type: str = ZIP, limits: ArchiveLimits | None = None
) -> tuple[dict[str, bytes], dict[str, ProblemCode]]:
    good: dict[str, bytes] = {}
    bad: dict[str, ProblemCode] = {}
    for member in read_archive(io.BytesIO(data), media_type, limits):
        if member.problem is not None:
            bad[member.path] = member.problem.code
        elif member.file is not None:
            good[member.path] = member.file.read()
    return good, bad


@pytest.mark.parametrize(
    ("data", "media_type"),
    [
        (samples.zip_file({"a/b.txt": b"one", "c.txt": b"two"}), ZIP),
        (samples.tar_file({"a/b.txt": b"one", "c.txt": b"two"}, mode="w"), TAR),
        (samples.tar_file({"a/b.txt": b"one", "c.txt": b"two"}), GZIP),
    ],
)
def test_reads_each_kind(data: bytes, media_type: str) -> None:
    assert read(data, media_type) == ({"a/b.txt": b"one", "c.txt": b"two"}, {})


def test_archives_inside_archives_up_to_the_limit() -> None:
    data = samples.zip_file({"deep.txt": b"found"})
    for level in (3, 2, 1):
        data = samples.zip_file({f"level{level}.zip": data, f"file{level}.txt": b"x"})
    good, bad = read(data)
    assert set(good) == {"file1.txt", "level1.zip/file2.txt", "level1.zip/level2.zip/file3.txt"}
    assert bad == {"level1.zip/level2.zip/level3.zip": ProblemCode.ARCHIVE_LIMIT}


def test_too_many_files() -> None:
    data = samples.zip_file({f"{n}.txt": b"x" for n in range(11)})
    assert read(data, limits=ArchiveLimits(files=10)) == ({}, {"": ProblemCode.ARCHIVE_LIMIT})
    # TAR has no list at the start, so reading stops when the limit is reached.
    data = samples.tar_file({f"{n}.txt": b"x" for n in range(11)})
    good, bad = read(data, GZIP, ArchiveLimits(files=10))
    assert len(good) == 10
    assert bad == {"": ProblemCode.ARCHIVE_LIMIT}


def test_count_covers_nested_archives_together() -> None:
    inner = samples.zip_file({f"{n}.txt": b"x" for n in range(6)})
    data = samples.zip_file({"a.zip": inner, "b.zip": inner})
    good, bad = read(data, limits=ArchiveLimits(files=10))
    assert len(good) < 12
    assert ProblemCode.ARCHIVE_LIMIT in bad.values()


def test_too_much_content_in_total() -> None:
    data = samples.zip_file({f"{n}.txt": b"0" * 1000 for n in range(5)})
    limits = ArchiveLimits(total_bytes=3000)
    assert read(data, limits=limits) == ({}, {"": ProblemCode.ARCHIVE_LIMIT})


def test_archive_that_lies_about_its_size() -> None:
    data = bytearray(samples.zip_file({"bomb.txt": b"0" * 5_000_000}))
    # Overwrite the claimed size in the list at the end with 10 bytes.
    at = data.rindex(b"PK\x01\x02")
    data[at + 24 : at + 28] = (10).to_bytes(4, "little")
    good, bad = read(bytes(data), limits=ArchiveLimits(total_bytes=1_000_000))
    assert all(len(content) <= 10 for content in good.values())
    assert good or bad


def test_tar_bomb_stops_before_it_is_unpacked() -> None:
    data = samples.tar_file({"bomb.txt": b"0" * 5_000_000})
    assert len(data) < 10_000
    limits = ArchiveLimits(total_bytes=1_000_000)
    assert read(data, GZIP, limits) == ({}, {"": ProblemCode.ARCHIVE_LIMIT})


def test_one_very_large_file_does_not_stop_the_others() -> None:
    data = samples.zip_file({"big.txt": b"0" * 5000, "small.txt": b"ok"})
    good, bad = read(data, limits=ArchiveLimits(file_bytes=1000))
    assert good == {"small.txt": b"ok"}
    assert bad == {"big.txt": ProblemCode.TOO_LARGE}


def test_encrypted_and_system_files_are_named() -> None:
    data = bytearray(samples.zip_file({"secret.txt": b"x", "__MACOSX/._a": b"x", "ok.txt": b"y"}))
    # Set the "encrypted" flag of the first entry in the list at the end.
    at = data.index(b"PK\x01\x02")
    data[at + 8] |= 0x1
    good, bad = read(bytes(data))
    assert good == {"ok.txt": b"y"}
    assert bad == {
        "secret.txt": ProblemCode.PASSWORD,
        "__MACOSX/._a": ProblemCode.SYSTEM_FILE,
    }


def test_links_are_not_followed() -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        info = zipfile.ZipInfo("link")
        info.external_attr = 0o120777 << 16
        archive.writestr(info, "/etc/passwd")
    assert read(out.getvalue()) == ({}, {"link": ProblemCode.LINK})


def test_damaged_archive_keeps_what_was_read() -> None:
    data = samples.tar_file({"a.txt": b"one", "b.txt": bytes(range(256)) * 40}, mode="w")
    good, bad = read(data[:3000], TAR)
    assert good == {"a.txt": b"one"}
    assert ProblemCode.DAMAGED in bad.values()


def test_compressed_file_that_is_no_archive() -> None:
    import gzip

    assert read(gzip.compress(b"words"), GZIP) == ({}, {"": ProblemCode.UNSUPPORTED})


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("../../etc/passwd", "etc/passwd"),
        ("/abs/file.txt", "abs/file.txt"),
        ("C:\\Users\\a.txt", "Users/a.txt"),
        ("a/./b//c.txt", "a/b/c.txt"),
    ],
)
def test_paths_cannot_leave_the_archive(path: str, expected: str) -> None:
    assert clean_path(path) == expected


def test_content_is_only_valid_until_the_next_member() -> None:
    members: list[ArchiveMember] = list(
        read_archive(io.BytesIO(samples.zip_file({"a.txt": b"1", "b.txt": b"2"})), ZIP)
    )
    assert members[0].file is not None
    assert members[0].file.closed
