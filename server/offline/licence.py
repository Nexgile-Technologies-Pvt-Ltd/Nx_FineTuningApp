"""Makes licence files for team servers. Runs on our side, on a computer that has the key.

    uv run python -m server.offline.licence new-key --out licence-key.pem
    uv run python -m server.offline.licence write --key licence-key.pem --customer "Made-up AG" --ends 2027-12-31 --out licence

`new-key` prints the entry for `engine/nx_engine/core/licence_keys.json`. The password comes from
`NX_LICENCE_KEY_PASSWORD`, or you are asked. The key never goes into git (docs/decisions/E02.4.md).
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import sys
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from nx_engine.core import licence
from nx_engine.modules.security.supply import signing


def write(private: Ed25519PrivateKey, customer: str, issued_on: date, ends_on: date) -> str:
    """Return the text of a licence file."""
    if ends_on < issued_on:
        raise ValueError("The licence would end before it begins.")
    content = {
        "schema": licence.SCHEMA,
        "id": str(uuid.uuid4()),
        "customer": customer,
        "issued_on": issued_on.isoformat(),
        "ends_on": ends_on.isoformat(),
    }
    signature = private.sign(licence.signed_bytes(content))
    data = {
        "licence": content,
        "key": signing.key_id(private.public_key()),
        "ed25519": base64.b64encode(signature).decode(),
    }
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def main() -> None:
    """Make a key or a licence file."""
    parser = argparse.ArgumentParser(description="Makes licence files for team servers.")
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("new-key")
    one.add_argument("--out", type=Path, required=True)
    one = commands.add_parser("write")
    one.add_argument("--key", type=Path, required=True)
    one.add_argument("--customer", required=True)
    one.add_argument(
        "--ends", type=date.fromisoformat, required=True, help="the last day, such as 2027-12-31"
    )
    one.add_argument("--out", type=Path, required=True)
    given = parser.parse_args()
    if given.out.exists():
        sys.exit(f"{given.out} is there already.")
    password = os.environ.get("NX_LICENCE_KEY_PASSWORD") or getpass.getpass("Password of the key: ")
    try:
        if given.command == "new-key":
            pem, key_id, public = signing.new_key(password)
            given.out.touch(mode=0o600)
            given.out.write_bytes(pem)
            entry = {"id": key_id, "ed25519": public, "since": f"{datetime.now(UTC):%Y-%m-%d}"}
            print(json.dumps(entry, indent=2))
        else:
            private = signing.open_key(given.key.read_bytes(), password)
            today = datetime.now(UTC).date()
            text = write(private, given.customer, today, given.ends)
            given.out.write_text(text, encoding="utf-8")
            print(text)
    except (signing.SigningError, ValueError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
