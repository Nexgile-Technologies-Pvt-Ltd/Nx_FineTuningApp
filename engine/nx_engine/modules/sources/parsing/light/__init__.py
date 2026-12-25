"""The built-in reader: it needs no add-on, no model and no network.

It reads what is in the file as text. It has no OCR, so a scan needs another reader. What it does
not do is listed in ``docs/decisions/E08.10.md``.
"""

from nx_engine.modules.sources.parsing.light.reader import LightParser

__all__ = ["LightParser"]
