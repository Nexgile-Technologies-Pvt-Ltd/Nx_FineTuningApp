"""Makes the signed file with a newer list. For whoever publishes the app, not for the app:

    uv run --package nx-engine python -m nx_engine.modules.catalogue.updates.make list.json

It signs `data/catalogue.json` of this checkout with the key of the release, from `NX_RELEASE_KEY` and
`NX_RELEASE_KEY_PASSWORD`. Raise `released_on`, or `edition` for a second list on the same day, or
the apps take it for the list that they have. Run `check_sources` before.

`--development-key <file>` signs with a key that is made on this computer. Only an app that runs from
the source accepts it, when the file is `catalogue-development.key` beside its folder for the packs.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
from importlib import resources
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nx_engine.modules.catalogue.updates.signed import (
    DEVELOPMENT_KEY,
    development_key,
    public_part,
    sign,
    trusted_keys,
)


def key_id(key: Ed25519PrivateKey) -> str:
    """The same ID as in the plan for the keys, docs/decisions/E20.5.md."""
    return "nx-" + hashlib.sha256(key.public_key().public_bytes_raw()).hexdigest()[:16]


def release_key() -> Ed25519PrivateKey:
    pem, password = os.environ.get("NX_RELEASE_KEY"), os.environ.get("NX_RELEASE_KEY_PASSWORD")
    if not pem or not password:
        raise SystemExit("NX_RELEASE_KEY and NX_RELEASE_KEY_PASSWORD are not set.")
    key = serialization.load_pem_private_key(pem.encode(), password.encode())
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit("This is not an Ed25519 key.")
    if trusted_keys().get(key_id(key)) != public_part(key):
        raise SystemExit(f"No app trusts the key {key_id(key)}. It is not in data/keys.json.")
    return key


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("out", type=Path, help="the file to write")
    parser.add_argument("--list", type=Path, help="another list than the one of this checkout")
    parser.add_argument("--development-key", type=Path, metavar="FILE")
    options = parser.parse_args(arguments)
    ours = resources.files("nx_engine.modules.catalogue").joinpath("data", "catalogue.json")
    text = (options.list or ours).read_text("utf-8")
    if options.development_key:
        content = sign(text, DEVELOPMENT_KEY, development_key(options.development_key))
    else:
        key = release_key()
        content = sign(text, key_id(key), key)
    options.out.write_bytes(content)
    print(f"Wrote {options.out} ({len(content)} bytes)")  # noqa: T201
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
