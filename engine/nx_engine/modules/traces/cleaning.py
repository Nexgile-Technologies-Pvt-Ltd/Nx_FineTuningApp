"""Removes personal data from one request, before anything of it is written (TRC-3).

The rules are those of the project, and `curation` applies them. All texts of a request go
there together, because a name that is found in one message is then found in the others, too.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from nx_engine.contracts.traces import LeftOut, TracesError
from nx_engine.modules.traces.ports import Cleaned, Cleaner
from nx_engine.modules.traces.shape import Said, texts_of, with_texts

UNKNOWN = "und"
#: So many words can be without a clear language. More than that is a language that the app
#: does not know, and it would miss personal data in it (proposed).
FEW_WORDS = 20

_MARK = "\x1e"
_BETWEEN = f"\n\n{_MARK}\n\n"
#: A picture or a file that is written into a text. Nobody can find personal data in it.
_FILE_IN_TEXT = re.compile(r"\bdata:[\w.+/=;-]{0,200};base64,[\w+/=%-]*")
_FILE = "[FILE]"


class CleaningFailedError(Exception):
    """The clean-up does not work now. It never says what was in the texts."""


class NotStoredError(Exception):
    """This request may not be stored."""

    def __init__(self, reason: LeftOut) -> None:
        super().__init__(reason.value)
        self.reason = reason


class CleanUpNotReadyError(TracesError):
    code = "traces.cannot_clean"
    status = 503
    next_step = "Try again in some minutes. Nothing was stored."


class TextNotStoredError(TracesError):
    code = "traces.text_not_stored"


_WHY = {
    LeftOut.HELD_BACK: (
        "The text has data that the privacy rules of this project hold back.",
        "Leave this data out, and try again.",
    ),
    LeftOut.LANGUAGE_NOT_CHECKED: (
        "The app cannot check the language of this text for personal data.",
        "Write it in a language that the app checks, or change the rules under “Curation”.",
    ),
}


@dataclass(frozen=True, slots=True)
class CleanRequest:
    said: Said
    labels: Sequence[str]
    redactions: Mapping[str, int]
    redaction_version: str
    language_known: bool


def clean(
    cleaner: Cleaner, project_id: str, said: Said, labels: Sequence[str] = ()
) -> CleanRequest:
    """``labels`` are short texts about the request, such as its task. An agent chooses them, so
    they can hold a name as well.

    Raises NotStoredError for this request only, and CleaningFailedError for all of them."""
    if cleaner.problem() is not None:
        raise CleaningFailedError
    own = texts_of(said)
    texts = [_plain(text) for text in (*own, *labels)]
    question = _plain(next((m.text for m in reversed(said.messages) if m.role == "user"), ""))
    try:
        cleaned = _together(cleaner, project_id, texts)
        # A long system prompt in English must not hide a question in another language.
        asked = cleaner.clean(project_id, [question]) if question.strip() else None
    except Exception:
        # Without the cause: its message could quote the text.
        raise CleaningFailedError from None
    if cleaned.hold_for:
        raise NotStoredError(LeftOut.HELD_BACK)
    language_known = _is_checked(cleaned, texts) and (
        asked is None or _is_checked(asked, [question])
    )
    return CleanRequest(
        with_texts(said, cleaned.texts[: len(own)]),
        cleaned.texts[len(own) :],
        dict(cleaned.redactions),
        cleaned.redaction_version,
        language_known,
    )


def clean_texts(cleaner: Cleaner, project_id: str, texts: Sequence[str]) -> Sequence[str]:
    """What somebody writes about a trace is cleaned like the trace. Raises TracesErrors."""
    try:
        return clean(cleaner, project_id, Said(()), texts).labels
    except CleaningFailedError:
        raise CleanUpNotReadyError(
            "The app cannot remove personal data now, so it stores no text."
        ) from None
    except NotStoredError as error:
        detail, next_step = _WHY[error.reason]
        raise TextNotStoredError(detail, next_step=next_step) from None


def _plain(text: str) -> str:
    return _FILE_IN_TEXT.sub(_FILE, text.replace(_MARK, " "))


def _together(cleaner: Cleaner, project_id: str, texts: Sequence[str]) -> Cleaned:
    if not texts:
        return Cleaned(())
    whole = cleaner.clean(project_id, [_BETWEEN.join(texts)])
    parts = whole.texts[0].split(_BETWEEN)
    if len(parts) != len(texts):
        # A find went over a border. Then each text alone.
        whole = cleaner.clean(project_id, texts)
        parts = list(whole.texts)
    if len(parts) != len(texts):
        raise CleaningFailedError
    return Cleaned(
        parts,
        whole.redactions,
        whole.hold_for,
        whole.unchecked_languages,
        whole.allows_unchecked_language,
        whole.redaction_version,
    )


def _is_checked(cleaned: Cleaned, texts: Sequence[str]) -> bool:
    """False when nobody knows the language, and it is allowed all the same."""
    unchecked = set(cleaned.unchecked_languages)
    if not unchecked:
        return True
    if not cleaned.allows_unchecked_language:
        words = sum(len(re.findall(r"[^\W\d_]{2,}", text)) for text in texts)
        if unchecked != {UNKNOWN} or words >= FEW_WORDS:
            raise NotStoredError(LeftOut.LANGUAGE_NOT_CHECKED)
    return False
