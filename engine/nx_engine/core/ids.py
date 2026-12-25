"""Time-ordered IDs (UUID version 7, RFC 9562), stored as text.

Python 3.12 has no `uuid.uuid7`. The 12 bits after the time are a counter, so IDs made in the same
millisecond by one process still sort in the order they were made.
"""

from __future__ import annotations

import secrets
import threading
import time
import uuid

_lock = threading.Lock()
_last_ms = 0
_counter = 0


def new_id() -> str:
    """Return a new time-ordered ID."""
    global _last_ms, _counter
    with _lock:
        now = time.time_ns() // 1_000_000
        if now > _last_ms:
            _last_ms = now
            _counter = secrets.randbits(11)
        else:
            # The same millisecond, or a clock that was set back: keep counting from the last ID.
            _counter += 1
            if _counter > 0xFFF:
                _last_ms += 1
                _counter = 0
        ms, counter = _last_ms, _counter
    value = (ms & 0xFFFFFFFFFFFF) << 80
    value |= 0x7 << 76
    value |= counter << 64
    value |= 0b10 << 62
    value |= secrets.randbits(62)
    return str(uuid.UUID(int=value))
