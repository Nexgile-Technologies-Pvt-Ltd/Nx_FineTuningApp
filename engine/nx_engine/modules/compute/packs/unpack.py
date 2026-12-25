"""Unpacks the parts of a pack into one folder. See `archives.py` for the rules."""

from __future__ import annotations

import os
from collections.abc import Collection
from pathlib import Path
from typing import IO

from nx_engine.contracts.compute import PackError
from nx_engine.modules.compute.packs.archives import ArchiveError, Rules, entries, place_of, save
from nx_engine.modules.compute.packs.files import native, patiently
from nx_engine.modules.compute.packs.manifest import Manifest, Part


def unpack(
    manifest: Manifest, part: Part, source: Path, root: Path, *, wanted: Collection[str] = ()
) -> list[str]:
    """Write the files of one part below `root` and return their paths inside the pack.

    With `wanted`, only these files are written. "Repair" uses that.
    """
    rules, written = rules_for(manifest, part), []
    try:
        for name, stream, executable in entries(rules, native(source)):
            target = place_of(rules, name)
            if target is None or (wanted and target not in wanted):
                continue
            _write(root / target, stream, executable)
            written.append(target)
    except ArchiveError as error:
        raise PackError(str(error)) from None
    return written


def rules_for(manifest: Manifest, part: Part) -> Rules:
    return Rules(
        name=part.name,
        format=part.format,
        to=part.to,
        strip=part.strip,
        only=list(part.only),
        site=manifest.site or "",
        prefix=manifest.prefix or "",
    )


def _write(target: Path, stream: IO[bytes], executable: bool) -> None:
    text = native(target)
    if os.path.lexists(text):
        patiently(lambda: os.remove(text))
    save(text, stream, executable)
