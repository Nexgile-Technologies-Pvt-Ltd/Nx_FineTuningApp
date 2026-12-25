"""Checks an Ed25519 signature with nothing but Python.

Written after RFC 8032, sections 5.1 and 6: https://www.rfc-editor.org/rfc/rfc8032. It only checks. Nothing here is
secret, so it does not matter how long each step takes. The tests compare it with the examples of the RFC and with
the library `cryptography`.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Mapping

_P = 2**255 - 19
_ORDER = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_ROOT = pow(2, (_P - 1) // 4, _P)

_Point = tuple[int, int, int, int]
"""X, Y, Z and T, with x = X/Z, y = Y/Z and x·y = T/Z."""


class SignatureError(Exception):
    """The file is not signed, or not with a key that we trust."""


def _add(one: _Point, two: _Point) -> _Point:
    a = (one[1] - one[0]) * (two[1] - two[0]) % _P
    b = (one[1] + one[0]) * (two[1] + two[0]) % _P
    c = 2 * one[3] * two[3] * _D % _P
    d = 2 * one[2] * two[2] % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return e * f % _P, g * h % _P, f * g % _P, e * h % _P


def _times(number: int, point: _Point) -> _Point:
    found: _Point = (0, 1, 1, 0)
    while number:
        if number & 1:
            found = _add(found, point)
        point = _add(point, point)
        number >>= 1
    return found


def _same(one: _Point, two: _Point) -> bool:
    return (one[0] * two[2] - two[0] * one[2]) % _P == 0 and (
        one[1] * two[2] - two[1] * one[2]
    ) % _P == 0


def _point(data: bytes) -> _Point | None:
    number = int.from_bytes(data, "little")
    sign, y = number >> 255, number & ((1 << 255) - 1)
    if y >= _P:
        return None
    square = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if square == 0:
        return None if sign else (0, y, 1, 0)
    x = pow(square, (_P + 3) // 8, _P)
    if (x * x - square) % _P:
        x = x * _ROOT % _P
    if (x * x - square) % _P:
        return None
    if x & 1 != sign:
        x = _P - x
    return x, y, 1, x * y % _P


_BASE = _point((4 * pow(5, _P - 2, _P) % _P).to_bytes(32, "little"))


def is_right(public: bytes, content: bytes, signature: bytes) -> bool:
    """Return whether this signature was made for the content, with the private part of this key."""
    if len(public) != 32 or len(signature) != 64:
        return False
    key, start = _point(public), _point(signature[:32])
    scalar = int.from_bytes(signature[32:], "little")
    if key is None or start is None or scalar >= _ORDER or _BASE is None:
        return False
    digest = hashlib.sha512(signature[:32] + public + content).digest()
    factor = int.from_bytes(digest, "little") % _ORDER
    return _same(_times(scalar, _BASE), _add(start, _times(factor, key)))


def check(content: bytes, signature: bytes, keys: Mapping[str, str]) -> str:
    """Return the ID of the key that signed the content. Raises SignatureError.

    The format is that of `nx_engine/modules/security/supply/signing.py`."""
    try:
        data = json.loads(signature)
        name, value = str(data["key"]), base64.b64decode(data["ed25519"], validate=True)
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise SignatureError("The signature cannot be read.") from None
    if name not in keys:
        raise SignatureError(
            f"It is signed with the key {name[:40]}, which this tool does not trust."
        )
    if not is_right(base64.b64decode(keys[name]), content, value):
        raise SignatureError("The signature is wrong: the list was changed after it was signed.")
    return name
