"""Why a file was not read, in words that a user can act on.

Every skipped file carries one ``Problem``. The code is stable and groups the
report. The message and the next step are shown as they are.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ProblemCode(StrEnum):
    EMPTY = "empty"
    LOCKED = "locked"
    NO_PERMISSION = "no_permission"
    PASSWORD = "password"
    PROTECTED = "protected"
    TOO_LARGE = "too_large"
    UNSUPPORTED = "unsupported"
    DAMAGED = "damaged"
    LINK = "link"
    LINK_OUTSIDE = "link_outside"
    SYSTEM_FILE = "system_file"
    NOT_A_FILE = "not_a_file"
    ONLINE_ONLY = "online_only"
    ARCHIVE_LIMIT = "archive_limit"
    CHANGING = "changing"
    GONE = "gone"
    CHECKED_OUT = "checked_out"
    ARCHIVED = "archived"
    CONNECTION = "connection"
    TOO_SLOW = "too_slow"
    NOT_PARSED = "not_parsed"
    PERMISSIONS = "permissions"
    """The source does not say who may see the file."""
    OUTSIDE_RULES = "outside_rules"
    """The file is there, and the rules of its source leave it out."""


#: Problems that can go away by themselves, so the next sync tries again even
#: when the file looks unchanged.
RETRY_CODES = frozenset(
    {
        ProblemCode.LOCKED,
        ProblemCode.NO_PERMISSION,
        ProblemCode.ONLINE_ONLY,
        ProblemCode.CHANGING,
        ProblemCode.GONE,
        ProblemCode.CHECKED_OUT,
        ProblemCode.ARCHIVED,
        ProblemCode.CONNECTION,
    }
)

#: These can go away without a change of the file, so a source that only reports changes
#: says nothing. The next sync then has to list every file.
SILENT_CODES = RETRY_CODES - {ProblemCode.CHECKED_OUT}


@dataclass(frozen=True, slots=True)
class Problem:
    code: ProblemCode
    message: str
    next_step: str

    @property
    def retry(self) -> bool:
        return self.code in RETRY_CODES


def empty() -> Problem:
    return Problem(ProblemCode.EMPTY, "The file is empty.", "Check the file at its source.")


def locked() -> Problem:
    return Problem(
        ProblemCode.LOCKED,
        "Another program has the file open and does not share it.",
        "Close the file in the other program. The next sync tries again.",
    )


def no_permission(what: str = "read this file", ask_for: str = "read access") -> Problem:
    return Problem(
        ProblemCode.NO_PERMISSION,
        f"The app is not allowed to {what}.",
        f"Ask the owner for {ask_for}. The next sync tries again.",
    )


def password() -> Problem:
    return Problem(
        ProblemCode.PASSWORD,
        "The file is protected with a password.",
        "Save a copy without a password at the source, or exclude the file.",
    )


def protected() -> Problem:
    return Problem(
        ProblemCode.PROTECTED,
        "The file is encrypted by an information protection label, so it cannot be read.",
        "Ask the owner for a copy without encryption, or exclude the file.",
    )


def too_large(size: int, limit: int) -> Problem:
    return Problem(
        ProblemCode.TOO_LARGE,
        f"The file has {readable_size(size)}. The limit is {readable_size(limit)}.",
        "Split the file, or raise the limit in the settings of this source.",
    )


def unsupported(what: str, next_step: str | None = None) -> Problem:
    return Problem(
        ProblemCode.UNSUPPORTED,
        f"The app cannot read this type of file: {what}.",
        next_step or "Save it as PDF or Word (.docx), or exclude the file.",
    )


def strange_name() -> Problem:
    return Problem(
        ProblemCode.UNSUPPORTED,
        "The name of the file has a part that is only “.” or “..”, so the app cannot ask for it.",
        "Give the file another name at the source, or exclude it.",
    )


def unusable_name() -> Problem:
    return Problem(
        ProblemCode.UNSUPPORTED,
        "The name has characters that are not allowed there, so the app cannot ask for it.",
        "Give it another name at the source.",
    )


def damaged(what: str = "The file is damaged and cannot be opened.") -> Problem:
    return Problem(
        ProblemCode.DAMAGED, what, "Open the file at its source to check it, and save it again."
    )


def link(target: str) -> Problem:
    return Problem(
        ProblemCode.LINK,
        f"This is a link to {target} in the same folder. The file is read there, once.",
        "Nothing to do.",
    )


def link_outside() -> Problem:
    return Problem(
        ProblemCode.LINK_OUTSIDE,
        "This is a link to a place outside the chosen folder.",
        "Connect the other folder as its own source if you need its files.",
    )


def link_inside(name: str) -> Problem:
    return Problem(
        ProblemCode.LINK,
        f"“{name}” is a link to something that is also in this source. It is read there, once.",
        "Nothing to do.",
    )


def link_not_open(ask_for: str) -> Problem:
    return Problem(
        ProblemCode.NO_PERMISSION,
        "This is a link to a file that does not exist any more, or that the app may not see.",
        f"Ask the owner of that file for {ask_for}, or remove the link. The next sync tries again.",
    )


def link_not_followed() -> Problem:
    return Problem(
        ProblemCode.LINK_OUTSIDE,
        "This is a link to another place. The app does not follow links on a file server.",
        "Connect the place that it leads to as its own source if you need its files.",
    )


def link_broken() -> Problem:
    return Problem(
        ProblemCode.LINK,
        "This is a link to a file that does not exist.",
        "Repair or remove the link at its source.",
    )


def system_file() -> Problem:
    return Problem(
        ProblemCode.SYSTEM_FILE,
        "This is a hidden, temporary or system file, not a document.",
        "Nothing to do.",
    )


def not_a_file() -> Problem:
    return Problem(
        ProblemCode.NOT_A_FILE, "This is a device or a connection, not a file.", "Nothing to do."
    )


def online_only() -> Problem:
    return Problem(
        ProblemCode.ONLINE_ONLY,
        "The file is only online and not on this computer.",
        "Choose “Download online files” for this source if the app may download it.",
    )


def archive_limit(what: str) -> Problem:
    return Problem(
        ProblemCode.ARCHIVE_LIMIT,
        f"The archive was not read to its end: {what}.",
        "Unpack the archive yourself and connect the folder, if you trust it.",
    )


def changing(tries: int) -> Problem:
    return Problem(
        ProblemCode.CHANGING,
        f"The file changed while it was read, {tries} times in a row.",
        "Wait until the other program has finished. The next sync tries again.",
    )


def gone() -> Problem:
    return Problem(
        ProblemCode.GONE,
        "The file was deleted between listing and reading.",
        "Nothing to do. The next sync checks again.",
    )


def checked_out() -> Problem:
    return Problem(
        ProblemCode.CHECKED_OUT,
        "Somebody has checked the file out, so its latest state is not published.",
        "Ask them to check it in. The next sync tries again.",
    )


def not_published() -> Problem:
    return Problem(
        ProblemCode.CHECKED_OUT,
        "The file has never been published. There is only a draft.",
        "Ask its author to publish a major version. The next sync tries again.",
    )


def archived() -> Problem:
    return Problem(
        ProblemCode.ARCHIVED,
        "The file is in an archive of the source and cannot be opened from there.",
        "Bring it back from the archive at the source. The next sync tries again.",
    )


def infected() -> Problem:
    return Problem(
        ProblemCode.PROTECTED,
        "The source found harmful software in this file and does not give it out.",
        "Ask your administrator to look at the file.",
    )


def interrupted() -> Problem:
    return Problem(
        ProblemCode.CONNECTION,
        "The connection broke while this file was read.",
        "Check your connection. The next sync tries again.",
    )


def refused_by_source(what: str) -> Problem:
    return Problem(
        ProblemCode.CONNECTION,
        f"The source did not give out this file: {what}.",
        "Open the file at its source to see why. The next sync tries again.",
    )


def outside_rules() -> Problem:
    return Problem(
        ProblemCode.OUTSIDE_RULES,
        "The rules of its source leave this file out.",
        "Change the rules of the source if you need this document.",
    )


def took_too_long() -> Problem:
    return Problem(
        ProblemCode.TOO_SLOW,
        "Reading this file took longer than the time limit, so it was stopped.",
        "Split the file, or read it again with more time.",
    )


def reader_stopped() -> Problem:
    return Problem(
        ProblemCode.NOT_PARSED,
        "The document reader stopped while it read this file. The file may be damaged, or "
        "too large for the memory of this computer.",
        "Read it again when the computer is less busy. If that fails, save the file as a new PDF.",
    )


def server_stopped() -> Problem:
    return Problem(
        ProblemCode.NOT_PARSED,
        "The Tika server stopped twice while it read this file. The file may be damaged, or too "
        "large for the memory of the server.",
        "Choose another reader for this file. Or give the server more memory, then read it again.",
    )


def server_left_out() -> Problem:
    return Problem(
        ProblemCode.TOO_LARGE,
        "The Tika server stopped at a limit of its own, so a part of the text is missing.",
        "Raise the limit of the server, choose another reader, or split the file.",
    )


def server_takes_less() -> Problem:
    return Problem(
        ProblemCode.TOO_LARGE,
        "The file is larger than the Tika server takes.",
        "Raise the limit of the server, choose another reader, or split the file.",
    )


def not_parsed() -> Problem:
    return Problem(
        ProblemCode.NOT_PARSED,
        "The document reader could not make sense of this file.",
        "Open the file to check it, and save it again, for example as PDF.",
    )


def too_much_inside() -> Problem:
    return Problem(
        ProblemCode.TOO_LARGE,
        "The file becomes far too large when it is unpacked.",
        "Check where the file comes from. Save a smaller copy if you trust it.",
    )


def permissions_not_told(
    why: str,
    next_step: str = "Sync again. If this stays, enter by hand who may see these documents.",
) -> Problem:
    """``why`` begins a sentence and has no full stop."""
    return Problem(ProblemCode.PERMISSIONS, f"{why}.", next_step)


def readable_size(size: int) -> str:
    """``1.5 MB``. Units of 1,000, as the file managers of macOS and Linux show them."""
    value = float(size)
    for unit in ("bytes", "KB", "MB", "GB"):
        if value < 1000 or unit == "GB":
            break
        value /= 1000
    return f"{int(value)} bytes" if unit == "bytes" else f"{value:,.1f} {unit}"
