"""What a person chooses for reading files: the languages of scanned pages, and the readers.

The list of languages says which OCR model of the pack covers a language (``parsing/reader/ocr.py``). It was
taken from Docling 2.159.2 and RapidOCR 3.10.1. There is no model for Hebrew, for example.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from nx_engine.contracts.sources import SourcesError
from nx_engine.modules.sources.readers import checked_choice

LANGUAGES = {
    "af": "Afrikaans",
    "sq": "Albanian",
    "ar": "Arabic",
    "az": "Azerbaijani",
    "eu": "Basque",
    "be": "Belarusian",
    "bs": "Bosnian",
    "bg": "Bulgarian",
    "ca": "Catalan",
    "zh": "Chinese",
    "hr": "Croatian",
    "cs": "Czech",
    "da": "Danish",
    "nl": "Dutch",
    "en": "English",
    "et": "Estonian",
    "tl": "Filipino",
    "fi": "Finnish",
    "fr": "French",
    "gl": "Galician",
    "de": "German",
    "el": "Greek",
    "hi": "Hindi",
    "hu": "Hungarian",
    "is": "Icelandic",
    "id": "Indonesian",
    "ga": "Irish",
    "it": "Italian",
    "ja": "Japanese",
    "kk": "Kazakh",
    "ko": "Korean",
    "ky": "Kyrgyz",
    "lv": "Latvian",
    "lt": "Lithuanian",
    "mk": "Macedonian",
    "ms": "Malay",
    "mt": "Maltese",
    "mr": "Marathi",
    "mn": "Mongolian",
    "ne": "Nepali",
    "no": "Norwegian",
    "ps": "Pashto",
    "fa": "Persian",
    "pl": "Polish",
    "pt": "Portuguese",
    "ro": "Romanian",
    "ru": "Russian",
    "sr": "Serbian",
    "sk": "Slovak",
    "sl": "Slovenian",
    "es": "Spanish",
    "sw": "Swahili",
    "sv": "Swedish",
    "ta": "Tamil",
    "te": "Telugu",
    "th": "Thai",
    "tr": "Turkish",
    "uk": "Ukrainian",
    "ur": "Urdu",
    "uz": "Uzbek",
    "vi": "Vietnamese",
    "cy": "Welsh",
}
MOST = 3
"""Each further language can add another model that has to be tried (proposed)."""


class LanguagesError(SourcesError):
    code = "sources.languages_not_valid"
    status = 422


@dataclass(frozen=True, slots=True)
class ReadingChoice:
    """What a person chooses for reading the files of one source."""

    languages: tuple[str, ...] = ("en",)
    """The languages of scanned pages, the most likely one first."""
    readers: Mapping[str, str] = field(default_factory=dict)
    """Which reader reads a group of file types, when it is not the usual one."""

    @classmethod
    def of(
        cls, languages: Iterable[str], readers: Mapping[str, str] | None = None
    ) -> ReadingChoice:
        chosen = tuple(dict.fromkeys(languages))
        unknown = [code for code in chosen if code not in LANGUAGES]
        if unknown:
            raise LanguagesError(
                f"The app cannot read scanned pages in “{unknown[0]}”.",
                next_step="Choose languages from the list. Files with their own text are read "
                "in every language.",
            )
        if not 1 <= len(chosen) <= MOST:
            raise LanguagesError(
                f"Choose 1 to {MOST} languages for scanned pages.",
                next_step="Files with their own text are read in every language.",
            )
        return cls(chosen, checked_choice(readers or {}))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ReadingChoice:
        return cls(tuple(data.get("languages") or ("en",)), dict(data.get("readers") or {}))

    def as_dict(self) -> dict[str, Any]:
        return {"languages": list(self.languages), "readers": dict(self.readers)}
