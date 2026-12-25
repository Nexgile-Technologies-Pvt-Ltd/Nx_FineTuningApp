"""Time-ordered IDs (UUID version 7, RFC 9562). Python has its own only from 3.14 on."""

from __future__ import annotations

import os
import time
import uuid


def new_id() -> str:
    value = (time.time_ns() // 1_000_000) << 80
    value |= int.from_bytes(os.urandom(10), "big")
    value &= ~(0xF << 76) & ~(0x3 << 62)
    value |= (0x7 << 76) | (0x2 << 62)
    return str(uuid.UUID(int=value))
