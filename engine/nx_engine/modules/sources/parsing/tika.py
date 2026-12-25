"""Reads files with an Apache Tika server that the company runs itself.

The app does not bring Tika. It sends each file to the address that a person entered and
confirmed, through ``security.egress``. Versions 3 and 4 answer ``PUT /rmeta/xml`` in the same
form, see ``docs/decisions/E08.10.md``.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import Future, wait
from contextlib import contextmanager
from typing import Any, BinaryIO

import httpx
import pypdfium2  # type: ignore[import-untyped]

from nx_engine.contracts.security import EgressPurpose, EgressRefusedError, Security
from nx_engine.modules.sources import filetypes, problems
from nx_engine.modules.sources.parsers import (
    ParseFailedError,
    ParserMissingError,
    ParseStoppedError,
    ReaderAwayError,
    ReadSettings,
)
from nx_engine.modules.sources.parsing.found import Item, a_page
from nx_engine.modules.sources.parsing.light.pages import PdfPage, read_page
from nx_engine.modules.sources.parsing.markup import Markup
from nx_engine.modules.sources.parsing.reader.forms import fields_of
from nx_engine.modules.sources.parsing.simple import text_confidence
from nx_engine.modules.sources.parsing.structure import build
from nx_engine.modules.sources.pdfium import open_pdf
from nx_engine.modules.sources.reading import Reading

RULES = 1
"""Goes up when the rules in this module give another text for the same answer."""
PURPOSE: EgressPurpose = getattr(EgressPurpose, "DOCUMENT_READING", EgressPurpose.EXPORT)
"""An address that is allowed for reading a source may not get documents. The purpose with its own
name is asked for in #20."""
OFFICE = {filetypes.DOCX, filetypes.PPTX, filetypes.XLSX}
READS = frozenset({filetypes.PDF, filetypes.HTML, *OFFICE, *filetypes.IMAGES})
MAX_ANSWER = 200 * 1024**2
"""(proposed)"""
TRIES = 5
KNOWN_FOR = 300.0
"""Seconds until the server is asked again which version it is."""
COMES_BACK_IN = 30.0
"""Seconds that the server has to start again after a file that was too much for it (proposed)."""
NO_OCR = (
    "This page is a picture, and the Tika server found no text on it. It needs the program "
    "Tesseract to read pictures."
)
HIDDEN = "This page holds text that it does not show, and the Tika server reads it as well."
_VERSION = re.compile(r"Apache Tika (\d[\w.+-]{0,40})")
_CONTENT = re.compile(r"(?:x-tika|tk):content", re.IGNORECASE)
_FAILED = re.compile(r"(?:x-tika|tk):exception:(?:container[_-]exception|runtime)", re.IGNORECASE)
_LEFT_OUT = re.compile(r"(?:x-tika|tk):exception:write[_-]limit[_-]reached", re.IGNORECASE)
_NOT_LET_IN = {401, 403, 407}

type Sleep = Callable[[float], None]


class TikaParser:
    def __init__(
        self,
        security: Security,
        address: Callable[[], str | None],
        *,
        sleep: Sleep = time.sleep,
    ) -> None:
        """``address`` gives the server that a person confirmed, such as ``https://tika:9998``."""
        self._security = security
        self._address = address
        self._sleep = sleep
        self._known: tuple[str, float, str] | None = None

    def name(self, media_type: str, settings: ReadSettings) -> str:
        base, known = _base(self._here()), self._known
        if known is None or known[0] != base or time.monotonic() - known[1] > KNOWN_FOR:
            return f"Tika server {self.version()}, rules {RULES}"
        return f"Tika server {known[2]}, rules {RULES}"

    def version(self, address: str | None = None) -> str:
        """Asks the server. Raises ``ReaderAwayError`` when it does not answer as Tika does."""
        base = _base(address or self._here())
        with self._client(20.0) as http, _explained():
            answer = http.get(f"{base}/version")
        _check_status(answer.status_code)
        found = _VERSION.search(answer.text[:200]) if answer.is_success else None
        if found is None:
            raise _not_tika()
        self._known = (base, time.monotonic(), found[1])
        return found[1]

    def parse(
        self,
        file: BinaryIO,
        media_type: str,
        digest: str,
        settings: ReadSettings,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> Reading:
        if media_type not in READS:
            raise ParserMissingError(media_type)
        name = self.name(media_type, settings)
        answer = self._ask(file, media_type, settings.seconds, should_stop)
        found = _found_in(answer, settings)
        if media_type == filetypes.PDF:
            _add_pages(file, found, settings)
        elif media_type in filetypes.IMAGES:
            text = any(part["text"] for item in found["items"] for part in item["parts"])
            found["pages"] = [_picture_page(1, 0.0, 0.0, has_text=text)]
        return build(found, parser=name, digest=digest)

    # Inside

    def _here(self) -> str:
        address = self._address()
        if address is None:
            raise ReaderAwayError(
                "No Tika server is set up, or it was turned off.",
                "Set it up on the page Sources, under “Readers”. Or choose another reader.",
            )
        return address

    def _client(self, seconds: float) -> httpx.Client:
        return self._security.egress.client(PURPOSE, timeout=httpx.Timeout(seconds, connect=20.0))

    def _ask(
        self, file: BinaryIO, media_type: str, seconds: int, should_stop: Callable[[], bool]
    ) -> list[Mapping[str, Any]]:
        file.seek(0)
        content = file.read()
        until = time.monotonic() + seconds
        has_failed = False
        for attempt in range(TRIES):
            try:
                status, headers, body = self._send(content, media_type, until, should_stop)
            except httpx.TransportError:
                status, headers, body = 0, httpx.Headers(), b""
            if status == httpx.codes.TOO_MANY_REQUESTS:
                self._pause(_seconds_to_wait(headers, attempt), until, should_stop)
                continue
            if status == 0 or _has_crashed(status, body):
                # Tika starts again after a file that is too much for it. One that is switched
                # off does not, and that says nothing about the file.
                self._wait_until_back(until, should_stop)
                if has_failed:
                    raise ParseFailedError(problems.server_stopped())
                has_failed = True
                continue
            _check_status(status)
            return _listed(status, body)
        raise ReaderAwayError(
            "The Tika server has too much to do and does not take the file.",
            "Try again later. The documents wait until then.",
        )

    def _send(
        self, content: bytes, media_type: str, until: float, should_stop: Callable[[], bool]
    ) -> tuple[int, httpx.Headers, bytes]:
        """Waits in a thread of its own, so that a person can stop while the server works."""
        url = f"{_base(self._here())}/rmeta/xml"
        # Neither the name of the file nor where it comes from is sent.
        headers = {"Content-Type": media_type, "Accept": "application/json"}
        seconds = max(1.0, until - time.monotonic())
        done: Future[tuple[int, httpx.Headers, bytes]] = Future()

        def work() -> None:
            try:
                with (
                    self._client(seconds) as http,
                    http.stream("PUT", url, content=content, headers=headers) as answer,
                ):
                    body = bytearray()
                    for piece in answer.iter_bytes():
                        body += piece
                        if len(body) > MAX_ANSWER:
                            raise ParseFailedError(problems.too_much_inside())
                    done.set_result((answer.status_code, answer.headers, bytes(body)))
            except BaseException as error:
                done.set_exception(error)

        threading.Thread(target=work, name="ask-tika", daemon=True).start()
        while not wait([done], timeout=0.1).done:
            _go_on(until, should_stop)
        with _explained(also_cut=False):
            return done.result()

    def _wait_until_back(self, until: float, should_stop: Callable[[], bool]) -> None:
        self._known = None
        waited, pause = 0.0, 1.0
        while True:
            try:
                self.version()
                return
            except ReaderAwayError:
                if waited + pause > COMES_BACK_IN:
                    raise
            self._pause(pause, until, should_stop)
            waited, pause = waited + pause, pause * 2

    def _pause(self, seconds: float, until: float, should_stop: Callable[[], bool]) -> None:
        while seconds > 0:
            _go_on(until, should_stop)
            self._sleep(min(0.2, seconds))
            seconds -= 0.2


class _Markup(Markup):
    """What Tika adds to HTML: pages, slides and sheets, and what stands around the text."""

    FIRST_ROW_IS_HEADER = True
    PAGES = frozenset({"page", "slide-content", "sheet"})
    AROUND = frozenset({"header", "footer"})
    NOT_READ = frozenset({"acroform", "embedded"})
    """The fields of a form are read here, with their kind. The files inside are not."""
    _has_pages = False
    _is_around = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        classes = set((dict(attrs).get("class") or "").split())
        if tag == "div" and classes & self.NOT_READ:
            attrs = [("hidden", None)]
        super().handle_starttag(tag, attrs)
        if self._skipping is not None:
            return
        if tag == "div" and classes & self.PAGES:
            self.page += self._has_pages
            self._has_pages = True
        elif tag == "p" and classes & self.AROUND:
            self._is_around = True
        elif tag == "p" and any(name.startswith("list_") for name in classes):
            self._kind = ("list_item", None)  # The style of a paragraph in Word.

    def handle_endtag(self, tag: str) -> None:
        super().handle_endtag(tag)
        if tag == "p":
            self._is_around = False
            if not self._lists:
                self._kind = ("paragraph", None)

    def _put(self, item: Item) -> None:
        super()._put(item)
        if self._is_around:
            item["layer"] = "furniture"
        if item["kind"] == "list_item":
            part = item["parts"][0]
            part["text"] = part["text"].removeprefix("· ")


def _found_in(answer: list[Mapping[str, Any]], settings: ReadSettings) -> dict[str, Any]:
    texts = [_value(about, _CONTENT) for about in answer]
    page = _Markup(max_cells=settings.max_cells)
    page.read(texts[0])
    notes = []
    inside = sum(bool(_Markup().read(text).items) for text in texts[1:])
    if inside:
        notes.append(f"Files inside this file that were not read: {inside}.")
    if page.cut_tables:
        notes.append(f"A table is longer than the limit of {settings.max_cells:,} cells.")
    pages = [a_page(number) for number in range(1, page.page + 1)]
    return {"items": page.items, "pages": pages, "fields": [], "notes": notes}


def _add_pages(file: BinaryIO, found: dict[str, Any], settings: ReadSettings) -> None:
    """Tika says neither how large a page is nor whether it was a picture, so the app looks."""
    letters: dict[int, list[str]] = {}
    for item in found["items"]:
        letters.setdefault(item["parts"][0]["page"], []).append(item["parts"][0]["text"])
    pages = []
    try:
        with open_pdf(file) as document:
            count = len(document)
            wanted = min(count, settings.max_pages)
            found["fields"] = fields_of(document, wanted)
            for number in range(1, wanted + 1):
                looked = read_page(document[number - 1], number)
                pages.append(_page(looked, "".join(letters.get(number, []))))
    except pypdfium2.PdfiumError as error:
        raise ParseFailedError(problems.not_parsed()) from error
    if count > wanted:
        found["notes"].append(
            f"The file has {count:,} pages. The first {wanted:,} were read, which is the limit."
        )
    found["items"] = [item for item in found["items"] if item["parts"][0]["page"] <= wanted]
    found["pages"] = pages


def _page(looked: PdfPage, text: str) -> dict[str, Any]:
    number, width, height = looked.number, looked.width, looked.height
    if looked.is_picture:
        return _picture_page(number, width, height, has_text=bool(text))
    if text and looked.hidden:
        return a_page(number, width, height, method="text_layer", confidence=None, note=HIDDEN)
    method = "text_layer" if text else "none"
    return a_page(number, width, height, method=method, confidence=text_confidence(text))


def _picture_page(number: int, width: float, height: float, *, has_text: bool) -> dict[str, Any]:
    """The server does not say how sure it is about a picture, so a person looks at it."""
    if has_text:
        return a_page(number, width, height, method="ocr", confidence=None)
    return a_page(number, width, height, method="none", confidence=0.0, note=NO_OCR)


# What the server answers


def _listed(status: int, body: bytes) -> list[Mapping[str, Any]]:
    if status == httpx.codes.REQUEST_ENTITY_TOO_LARGE:
        raise ParseFailedError(problems.server_takes_less())
    if status != httpx.codes.OK:
        raise ParseFailedError(problems.not_parsed())
    try:
        answer = json.loads(body)
    except (ValueError, RecursionError) as error:
        raise _not_tika() from error
    if not isinstance(answer, list) or not answer or not all(isinstance(a, dict) for a in answer):
        raise _not_tika()
    if _value(answer[0], _LEFT_OUT):
        raise ParseFailedError(problems.server_left_out())
    if failed := _value(answer[0], _FAILED):
        is_locked = "EncryptedDocumentException" in failed
        raise ParseFailedError(problems.password() if is_locked else problems.not_parsed())
    return answer


def _value(about: Mapping[str, Any], name: re.Pattern[str]) -> str:
    """The names of the values have other letters in version 4 than in version 3."""
    found = next((value for key, value in about.items() if name.fullmatch(str(key))), "")
    return found if isinstance(found, str) else ""


def _has_crashed(status: int, body: bytes) -> bool:
    """Version 4 says in JSON what happened to the program that read the file."""
    if status != httpx.codes.SERVICE_UNAVAILABLE:
        return False
    try:
        reason = json.loads(body[:10_000])["status"]
    except (ValueError, KeyError, TypeError):
        return False
    if reason == "TIMEOUT":
        raise ParseFailedError(problems.took_too_long())
    return True


def _check_status(status: int) -> None:
    """Answers that say nothing about the file."""
    if status in _NOT_LET_IN:
        raise ReaderAwayError(
            "The Tika server does not let the app in.",
            "The app cannot sign in there. Ask your administrator to let this computer use it.",
        )
    if 300 <= status < 400 or status in {404, 405}:
        raise _not_tika()
    if status in {502, 503, 504}:
        raise ReaderAwayError(
            "The Tika server cannot answer now.",
            "Ask your administrator whether it runs. The documents wait until then.",
        )


def _not_tika() -> ReaderAwayError:
    return ReaderAwayError(
        "What answers at this address is not a Tika server.",
        "Check the address. A browser shows “Apache Tika” and a number at /version.",
    )


@contextmanager
def _explained(*, also_cut: bool = True) -> Iterator[None]:
    """Says in plain words why nothing came back. ``also_cut`` counts a broken line as well."""
    try:
        yield
    except EgressRefusedError as error:
        raise ReaderAwayError(
            f"The app may not send documents to the Tika server. {error.detail}", error.next_step
        ) from error
    except httpx.ReadTimeout as error:
        if also_cut:
            raise _no_answer() from error
        raise ParseFailedError(problems.took_too_long()) from error
    except httpx.TransportError as error:
        if also_cut:
            raise _no_answer() from error
        raise


def _no_answer() -> ReaderAwayError:
    return ReaderAwayError(
        "The Tika server does not answer.",
        "Check that it runs and that this computer reaches it. The documents wait until then.",
    )


def _go_on(until: float, should_stop: Callable[[], bool]) -> None:
    if should_stop():
        raise ParseStoppedError
    if time.monotonic() > until:
        raise ParseFailedError(problems.took_too_long())


def _seconds_to_wait(headers: httpx.Headers, attempt: int) -> float:
    given = headers.get("retry-after", "")
    return min(60.0, float(given) if given.isdecimal() else 2.0**attempt)


def _base(address: str) -> str:
    return address.rstrip("/")


__all__ = ["PURPOSE", "TikaParser"]
