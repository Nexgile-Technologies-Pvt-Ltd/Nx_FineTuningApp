"""A cleaned view of a text for the detectors, with a way back to the original."""

from __future__ import annotations

import re
from dataclasses import dataclass

# One character becomes one other character, so positions stay the same.
_SAME_LENGTH: dict[int, int | str] = {
    **{code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)},  # full-width letters, digits
    **dict.fromkeys((0xA0, 0x202F, 0x2007, 0x2009, 0x200A, 0x3000), " "),
    **dict.fromkeys((0x2010, 0x2011, 0x2012, 0x2013, 0x2212), "-"),
    **dict.fromkeys((0x2019, 0x02BC), "'"),
}
# Characters that a reader does not see. They must not hide a value.
_INVISIBLE = re.compile("[\u00ad\u200b\u200c\u200d\u200e\u200f\u2060\ufeff]")


@dataclass(frozen=True, slots=True)
class View:
    """``text`` is what the detectors read. ``positions`` is ``None`` when equal."""

    text: str
    positions: tuple[int, ...] | None = None

    def source_range(self, start: int, end: int) -> tuple[int, int]:
        """Turn a range of the view into a range of the original text."""
        if self.positions is None:
            return start, end
        return self.positions[start], self.positions[end - 1] + 1


def make_view(text: str) -> View:
    """Fold look-alike characters and leave out invisible ones."""
    folded = text.translate(_SAME_LENGTH)
    if not _INVISIBLE.search(folded):
        return View(folded)
    kept = [index for index, char in enumerate(folded) if not _INVISIBLE.match(char)]
    return View("".join(folded[index] for index in kept), tuple(kept))
