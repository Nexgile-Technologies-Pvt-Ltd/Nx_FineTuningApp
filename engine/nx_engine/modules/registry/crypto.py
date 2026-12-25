"""Signatures with Ed25519 (RFC 8032), and one way to turn data into bytes."""

from __future__ import annotations

import hashlib
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

#: What a signature is for. It is part of the signed bytes, so that a signature on one kind
#: of statement never counts for another kind.
VERSION_STATEMENT = "nx.version-statement/v1"
EVIDENCE_PACK = "nx.evidence-pack/v1"
EVIDENCE_NOTES = "nx.evidence-notes/v1"


def canonical(data: object) -> str:
    """The same data always gives the same text."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def new_private_key() -> str:
    return Ed25519PrivateKey.generate().private_bytes_raw().hex()


def public_key(private_key: str) -> str:
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(private_key))
    return key.public_key().public_bytes_raw().hex()


def key_id(public: str) -> str:
    """The name of a key: the SHA-256 of its 32 public bytes."""
    return hashlib.sha256(bytes.fromhex(public)).hexdigest()


def fingerprint(identifier: str) -> str:
    """A key ID in groups of four, so that two people can compare it by voice."""
    return " ".join(identifier[n : n + 4] for n in range(0, len(identifier), 4)).upper()


def sign(private_key: str, purpose: str, statement: str) -> str:
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(private_key))
    return key.sign(_message(purpose, statement)).hex()


def is_valid(public: str, purpose: str, statement: str, signature: str) -> bool:
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public))
        key.verify(bytes.fromhex(signature), _message(purpose, statement))
    except (InvalidSignature, ValueError):
        return False
    return True


def _message(purpose: str, statement: str) -> bytes:
    return f"{purpose}\n{statement}".encode()
