"""One file with a whole pack, for a computer or a server without internet.

A `.nxpack` file is a ZIP without compression: `pack.json`, `pack.sig`, and the parts
under their digests.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

from nx_engine.contracts.compute import PackError, PackNotTrustedError
from nx_engine.modules.compute.packs.download import Downloader
from nx_engine.modules.compute.packs.files import native
from nx_engine.modules.compute.packs.manifest import (
    MAX_MANIFEST_BYTES,
    SignedManifest,
    TrustedKeys,
    open_manifest,
)
from nx_engine.modules.compute.packs.progress import NO_REPORT, Work
from nx_engine.modules.compute.packs.store import LIST, SIGNATURE


def write_bundle(
    signed: SignedManifest, downloads: Downloader, target: Path, work: Work = NO_REPORT
) -> Path:
    """Load what is missing, then write one file. It appears only when it is complete."""
    downloads.fetch(signed.manifest.parts, work)
    temporary = target.with_name(target.name + ".partial")
    try:
        with zipfile.ZipFile(native(temporary), "w", zipfile.ZIP_STORED, allowZip64=True) as file:
            file.writestr(LIST, signed.raw)
            file.writestr(SIGNATURE, signed.signature)
            for part in signed.manifest.parts:
                work.go_on()
                file.write(native(downloads.place(part)), f"parts/{part.sha256}")
        temporary.replace(target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return target


def read_bundle(
    source: Path, downloads: Downloader, keys: TrustedKeys, work: Work = NO_REPORT
) -> SignedManifest:
    """Check the signature, then copy each part into the downloads with its digest check.

    After this, `PackStore.install` finds everything there and opens no connection."""
    try:
        with zipfile.ZipFile(native(source)) as file:
            if any(file.getinfo(n).file_size > MAX_MANIFEST_BYTES for n in (LIST, SIGNATURE)):
                raise PackNotTrustedError("The list in this file is far too large.")
            signed = open_manifest(file.read(LIST), file.read(SIGNATURE), keys)
            total, done = signed.manifest.download_size, 0
            for part in signed.manifest.parts:
                if not downloads.place(part).exists():
                    with file.open(f"parts/{part.sha256}") as stream:
                        downloads.add(part, stream.read, work)
                done += part.size
                work.report("Checking the file", done, total)
            return signed
    except (KeyError, zipfile.BadZipFile):
        raise PackNotTrustedError("This file is not a complete add-on pack.") from None
    except OSError as error:
        raise PackError(f"The file cannot be read ({error.strerror}).") from None
