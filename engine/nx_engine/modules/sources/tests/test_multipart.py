"""Files that arrive as a form."""

from __future__ import annotations

import io

import httpx
import pytest

from nx_engine.modules.sources.multipart import BadUploadError, read_files


class SmallSteps:
    """Hands out the body in pieces, as a network does."""

    def __init__(self, body: bytes, step: int) -> None:
        self._body = io.BytesIO(body)
        self._step = step

    def read(self, size: int = -1) -> bytes:
        return self._body.read(self._step)


def as_form(files: list[tuple[str, bytes]]) -> tuple[str, bytes]:
    parts = [("files", (name, content, "application/octet-stream")) for name, content in files]
    request = httpx.Request("POST", "http://app", files=parts, data={"note": "not a file"})
    return request.headers["content-type"], request.read()


FILES = [
    ("one.txt", b"first"),
    ("empty.txt", b""),
    ("Größe 日本.pdf", b"\r\n--almost\r\n--" + b"x" * 3000 + b"\r\n"),
    ('with "quotes".txt', b"\r\n\r\n"),
]


@pytest.mark.parametrize("step", [1, 7, 64, 1_000_000])
def test_every_byte_arrives_in_every_step_size(step: int) -> None:
    content_type, body = as_form(FILES)
    found = [
        (part.name, part.stream.read()) for part in read_files(content_type, SmallSteps(body, step))
    ]
    assert found == FILES


def test_a_file_that_nobody_reads_is_passed_over() -> None:
    content_type, body = as_form(FILES)
    assert [part.name for part in read_files(content_type, SmallSteps(body, 50))] == [
        name for name, _ in FILES
    ]


def test_names_with_a_star_and_text_before_the_first_part() -> None:
    body = (
        b"ignored\r\n--b\r\nContent-Disposition: form-data; name=files; "
        b"filename*=UTF-8''na%C3%AFve.txt\r\n\r\nx\r\n--b--\r\n"
    )
    [part] = read_files('multipart/form-data; boundary="b"', io.BytesIO(body))
    assert part.name == "naïve.txt"


@pytest.mark.parametrize("missing", [6, 1500, None])
def test_a_body_that_was_cut_off_is_refused(missing: int | None) -> None:
    content_type, body = as_form(FILES)
    arrived = body[:-missing] if missing else b""
    with pytest.raises(BadUploadError):
        for part in read_files(content_type, io.BytesIO(arrived)):
            part.stream.read()


@pytest.mark.parametrize("content_type", ["", "text/plain", "multipart/form-data"])
def test_another_type_of_body_is_refused(content_type: str) -> None:
    with pytest.raises(BadUploadError):
        list(read_files(content_type, io.BytesIO(b"--b")))
