"""Time-ordered IDs (UUID version 7, RFC 9562, section 5.7)."""

from __future__ import annotations

import secrets
import threading
import time
import uuid

_TAIL_BITS = 74

_lock = threading.Lock()
_last_ms = 0
_last_tail = 0


def new_id() -> str:
    """IDs from one process always grow, also within a millisecond and when the clock is
    set back."""
    global _last_ms, _last_tail
    with _lock:
        now = time.time_ns() // 1_000_000
        if now > _last_ms:
            _last_ms, _last_tail = now, secrets.randbits(_TAIL_BITS - 1)
        else:
            _last_tail += 1 + secrets.randbits(32)
            if _last_tail >> _TAIL_BITS:
                _last_ms, _last_tail = _last_ms + 1, secrets.randbits(_TAIL_BITS - 1)
        high = _last_tail >> 62
        low = _last_tail & ((1 << 62) - 1)
        value = _last_ms << 80 | 0x7 << 76 | high << 64 | 0b10 << 62 | low
    return str(uuid.UUID(int=value))
