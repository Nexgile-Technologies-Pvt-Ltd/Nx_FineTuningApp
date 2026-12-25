"""Opens the parts of a pack and says where each file goes. No file can go outside.

This runs in the app, and for a GPU server it runs there, sent in front of `helper.py`. So
it needs only Python 3.6 and its standard library.
"""

# ruff: noqa: UP006, UP035, UP045

import os
import posixpath
import tarfile
import zipfile
from io import BytesIO
from shutil import copyfileobj
from typing import IO, Any, Dict, Iterator, List, NamedTuple, Optional, Tuple

ArchiveEntry = Tuple[str, IO[bytes], bool]
"""The name in the archive, its content, and whether it is a program."""


class ArchiveError(Exception):
    """The archive is damaged, or it holds something that no pack may hold."""


class Rules(NamedTuple):
    """What the signed list says about one part."""

    name: str
    format: str
    """wheel, tar, zip or file."""
    to: str
    strip: int
    only: List[str]
    site: str
    prefix: str


def safe_relative(text: str) -> str:
    """A path that stays inside the folder of the pack, on every system."""
    wrong = (
        not text
        or text.startswith("/")
        or "\\" in text
        or ":" in text
        or "\0" in text
        or any(part in ("..", ".") for part in text.split("/"))
    )
    if wrong:
        raise ValueError(f"{text!r} is not a path inside the pack")
    return "/".join(part for part in text.split("/") if part)


def entries(rules: Rules, source: str) -> Iterator[ArchiveEntry]:
    try:
        if rules.format == "file":
            with open(source, "rb") as file:
                yield posixpath.basename(rules.name), file, True
        elif rules.format == "tar":
            yield from _tar_entries(source)
        else:
            yield from _zip_entries(source)
    except (tarfile.TarError, zipfile.BadZipFile, EOFError) as error:
        raise ArchiveError(f"“{rules.name}” cannot be unpacked ({error}).") from None


def _zip_entries(source: str) -> Iterator[ArchiveEntry]:
    with zipfile.ZipFile(source) as archive:
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            mode = entry.external_attr >> 16
            if mode and (mode & 0o170000) == 0o120000:
                raise ArchiveError(
                    f"The archive holds a link, which is not allowed: {entry.filename}"
                )
            with archive.open(entry) as stream:
                yield entry.filename, stream, bool(mode & 0o111)


def _tar_entries(source: str) -> Iterator[ArchiveEntry]:
    """Links are written as copies, so that the pack also works where links are not allowed.

    The copies are made in a second pass from start to end. Following each link where it
    stands would unpack a compressed archive from its beginning every time.
    """
    links: Dict[str, str] = {}
    with tarfile.open(source) as archive:
        for entry in archive:
            if entry.issym():
                folder = posixpath.dirname(entry.name)
                links[entry.name] = posixpath.normpath(posixpath.join(folder, entry.linkname))
            elif entry.islnk():
                links[entry.name] = posixpath.normpath(entry.linkname)
            elif entry.isfile():
                stream = archive.extractfile(entry)
                if stream:
                    with stream:
                        yield entry.name, stream, bool(entry.mode & 0o111)
    copies: Dict[str, List[str]] = {}
    for name in links:
        copies.setdefault(_end_of(name, links), []).append(name)
    if not copies:
        return
    with tarfile.open(source) as archive:
        for entry in archive:
            names = copies.get(posixpath.normpath(entry.name), [])
            stream = archive.extractfile(entry) if names and entry.isfile() else None
            if stream is None:
                continue  # A link to a folder is left out.
            with stream:
                content = stream.read()
            for name in names:
                yield name, BytesIO(content), bool(entry.mode & 0o111)


def _end_of(name: str, links: Dict[str, str]) -> str:
    """The file that a chain of links ends at. A circle ends at its own name."""
    seen = {name}
    while name in links and links[name] not in seen:
        name = links[name]
        seen.add(name)
    return name


def place_of(rules: Rules, name: str) -> Optional[str]:
    """Where a file goes inside the pack. None when it is not needed."""
    try:
        parts = safe_relative(name[2:] if name.startswith("./") else name).split("/")
    except ValueError:
        raise ArchiveError(
            f"“{rules.name}” tries to write outside its folder, so it was refused."
        ) from None
    if "__pycache__" in parts:
        return None  # Python writes these itself, and again when the time of a source differs.
    if "lib-dynload" in parts and parts[-1].startswith("_dbm."):
        return None  # Holds Berkeley DB, under a licence that we do not ship. Nothing uses it.
    if rules.format == "wheel":
        return _wheel_place(rules, parts)
    inner = parts[rules.strip :]
    if not inner:
        return None
    if rules.only and not any(inner[: len(f)] == f for f in (o.split("/") for o in rules.only)):
        return None
    return posixpath.join(rules.to, *inner)


def _wheel_place(rules: Rules, parts: List[str]) -> Optional[str]:
    """The layout from the packaging documentation, "Binary distribution format"."""
    if not parts[0].endswith(".data"):
        return posixpath.join(rules.site, *parts)
    if len(parts) < 3:
        return None
    if parts[1] in ("purelib", "platlib"):
        return posixpath.join(rules.site, *parts[2:])
    if parts[1] == "data":
        return posixpath.join(rules.prefix, *parts[2:])
    return None  # Scripts and headers. Programs are started with `python -m`.


def save(target: str, stream: IO[bytes], executable: bool) -> int:
    """Write one file and return its size."""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "wb") as file:
        copyfileobj(stream, file, 1024 * 1024)
        size = file.tell()
    os.chmod(target, 0o755 if executable else 0o644)
    return size


def unpack_all(rules: Dict[str, Any], source: str, root: str) -> List[Tuple[str, int]]:
    """Every file of one part below `root`, with its size. For a server."""
    known, written = Rules(**rules), []
    for name, stream, executable in entries(known, source):
        place = place_of(known, name)
        if place is not None:
            written.append((place, save(os.path.join(root, place), stream, executable)))
    return written
