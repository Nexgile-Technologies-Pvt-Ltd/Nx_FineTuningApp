"""Time-ordered IDs (UUID version 7, RFC 9562, section 5.7)."""

from __future__ import annotations

import os
import time
import uuid


def new_id() -> str:
    value = (time.time_ns() // 1_000_000) << 80
    value |= int.from_bytes(os.urandom(10), "big")
    value = (value & ~(0xF << 76)) | (7 << 76)
    value = (value & ~(0x3 << 62)) | (0x2 << 62)
    return str(uuid.UUID(int=value))
