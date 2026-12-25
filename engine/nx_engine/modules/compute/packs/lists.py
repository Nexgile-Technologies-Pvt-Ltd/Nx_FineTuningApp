"""The signed lists that this version of the app brings, one for each pack and system.

    lists/trainer-linux-x86_64.json       what `build.py` wrote
    lists/trainer-linux-x86_64.json.sig   added by the release build, never in git
    lists/development/                    packs for tests, such as training without a GPU

The public keys are in `keys.json`. A release has no other keys. On a developer's
computer there are no signatures, so the app signs the lists there with a key of its
own, which is made on that computer and is worth nothing anywhere else.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Sequence
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nx_engine.contracts.compute import (
    Gpu,
    GpuVendor,
    Machine,
    PackKind,
    PackNotTrustedError,
)
from nx_engine.modules.compute.packs.manifest import (
    SignedManifest,
    TrustedKeys,
    architecture,
    open_manifest,
    sign,
)

FOLDER = Path(__file__).parent / "lists"
DEVELOPMENT_KEY = "development"


class PackLists:
    def __init__(self, folder: Path = FOLDER, *, development_key: Path | None = None) -> None:
        """`development_key` is the place of the key for a developer's computer. A release
        never gives one."""
        self._folder = folder
        keys = folder / "keys.json"
        self.keys: TrustedKeys = json.loads(keys.read_bytes()) if keys.is_file() else {}
        self._private_key = _own_key(development_key) if development_key else None
        if self._private_key:
            public = self._private_key.public_key().public_bytes_raw()
            self.keys = {**self.keys, DEVELOPMENT_KEY: base64.b64encode(public).decode()}
        self._found: list[SignedManifest] | None = None

    def all(self) -> Sequence[SignedManifest]:
        """The lists whose signature is good. One that is not good is left out."""
        if self._found is None:
            self._found = []
            files = sorted(self._folder.glob("*-*.json"))
            if self._private_key:
                files += sorted((self._folder / "development").glob("*-*.json"))
            for file in files:
                raw, place = file.read_bytes(), file.with_name(file.name + ".sig")
                if place.is_file():
                    signature = place.read_bytes()
                elif self._private_key:
                    signature = sign(raw, DEVELOPMENT_KEY, self._private_key)
                else:
                    continue
                try:
                    self._found.append(open_manifest(raw, signature, self.keys))
                except PackNotTrustedError:
                    continue
        return self._found

    def for_computer(self, kind: PackKind, machine: Machine) -> SignedManifest | None:
        """The pack of this kind for this system. When there are several, one for the GPU
        that is there wins over one for any computer, and that wins over the rest."""
        fitting = [
            signed
            for signed in self.all()
            if signed.manifest.kind is kind
            and signed.manifest.platform.os is machine.os
            and signed.manifest.platform.architecture == architecture(machine)
        ]

        def rank(signed: SignedManifest) -> int:
            needs = signed.manifest.gpu
            if needs is None:
                return 1
            return 2 if _has(machine.gpus, needs.vendor) else 0

        return max(fitting, key=rank, default=None)


def _has(gpus: Sequence[Gpu], vendor: GpuVendor) -> bool:
    return any(gpu.vendor is vendor for gpu in gpus)


def _own_key(place: Path) -> Ed25519PrivateKey:
    if not place.is_file():
        place.parent.mkdir(parents=True, exist_ok=True)
        place.touch(mode=0o600)
        place.write_bytes(Ed25519PrivateKey.generate().private_bytes_raw())
    return Ed25519PrivateKey.from_private_bytes(place.read_bytes())
