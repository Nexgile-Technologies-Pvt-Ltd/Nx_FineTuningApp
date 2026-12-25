"""A company that does not exist: its SharePoint, its proxy and its model server.

    python company.py <folder>

The real app talks to this program as it would to a real company. It gets the address of the
company's proxy and the certificate of that proxy, both settings that every user has. The proxy
answers for Microsoft's addresses with the made-up SharePoint of the `sources` module. The
model server speaks like OpenAI, and its answers follow simple rules that are written below.

The first line of the output says where everything is. The test steers it through `/control`.
"""

from __future__ import annotations

import datetime
import hashlib
import ipaddress
import json
import math
import re
import ssl
import sys
import threading
from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from documents import (  # type: ignore[import-not-found]
    CHANGES_LATER,
    DEPARTMENTS,
    SECRET_ADDRESS,
    all_files,
    as_text,
    changed,
)
from nx_engine.modules.sources.tests import standin_sharepoint as microsoft

# --- SharePoint ---


class Office:
    """The library with the 100 files, and what went over the line."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.files = all_files()
        self.library = microsoft.StandInSharePoint()
        self.ids: dict[str, str] = {}
        self.downloads: Counter[str] = Counter()
        self.drop_at: int | None = None
        """The connection breaks when so many files were read."""
        self.is_down = False
        folders: dict[str, str | None] = {"": None}
        for file in self.files:
            folder, _, name = file.path.rpartition("/")
            parts = folder.split("/")
            for depth in range(1, len(parts) + 1):
                path = "/".join(parts[:depth])
                if path not in folders:
                    above = folders["/".join(parts[: depth - 1])]
                    folders[path] = self.library.add(above, parts[depth - 1])
            self.ids[file.path] = self.library.add(folders[folder], name, file.content)
        harmful = next(path for path in self.ids if path.endswith("Harmful.docx"))
        self.library.set(self.ids[harmful], malware={"description": "made up"})

    def answer(self, request: httpx.Request) -> httpx.Response | None:
        """None when the line is broken."""
        with self.lock:
            if request.url.host == microsoft.HOST:
                done = self.downloads.total()
                if self.drop_at is not None and done >= self.drop_at:
                    self.is_down, self.drop_at = True, None
            if self.is_down:
                return None
            response = self.library.answer(request)
            if request.url.host == microsoft.HOST:
                self.downloads[request.url.params["file"]] += 1
            return response

    def change_document(self) -> dict[str, str]:
        with self.lock:
            file = self.files[CHANGES_LATER]
            assert file.guide
            now = changed(file.guide)
            self.library.edit(self.ids[file.path], as_text(now))
            facts = zip(file.guide.sections[0].facts, now.sections[0].facts, strict=True)
            before, after = next(pair for pair in facts if pair[0] != pair[1])
            return {"path": file.path, "before": before, "after": after}

    def report(self) -> dict[str, Any]:
        with self.lock:
            paths = {id_: path for path, id_ in self.ids.items()}
            return {
                "downloads": {paths[id_]: n for id_, n in self.downloads.items()},
                "changes": sum(call.endswith("/delta") for call in self.library.calls),
                "is_down": self.is_down,
                "methods": sorted({f"{method} {host}" for host, method in self.library.methods}),
            }


# --- The model ---

_FACT = re.compile(r"\b(The [^.\n]*?) (is(?: now)?) ([^.\n]*(?:\.[^.\s][^.\n]*)*)\.")
_PASSAGE = re.compile(r"\[passage(?: \d+)? ([0-9a-f]{12})\]\n(.*?)\n\[end of passage", re.S)
_CATEGORY = re.compile(r"^- (c\d+): ([^.\n]+)", re.M)


class Model:
    """Answers with what stands in the text, so each answer can be checked.

    - Categories: the department that the document names. With two of them it is not sure.
    - Pairs: one for each sentence of the form "The ... is ...".
    - One pair in 25 is invented, so that the check of the sources has something to find.
    """

    def __init__(self) -> None:
        self.asked: Counter[str] = Counter()
        self.leaked = 0
        """Questions that held the planted address after the check for personal data."""

    def answer(self, messages: list[Mapping[str, str]], schema: Mapping[str, Any]) -> object:
        text = messages[-1]["content"]
        fields = schema.get("properties", {})
        if "category" in fields:
            return self._classify(text)
        if "categories" in fields:
            self.asked["suggest"] += 1
            return {
                "categories": [
                    {"name": name, "description": f"Rules of the department {name}."}
                    for name in DEPARTMENTS
                ]
            }
        self.leaked += SECRET_ADDRESS in text
        if "pairs" in fields:
            return self._pairs(text)
        if "verdict" in fields:
            return self._check(text)
        self.asked["other"] += 1
        return {}

    def _classify(self, text: str) -> object:
        self.asked["classify"] += 1
        listed, _, document = text.partition(" BEGIN\n")
        named = [
            (code, document.casefold().find(name.strip().casefold()))
            for code, name in _CATEGORY.findall(listed)
        ]
        found = sorted((place, code) for code, place in named if place >= 0)
        codes = [code for _, code in found]
        return {
            "category": codes[0] if codes else "none",
            "confidence": {0: 0.2, 1: 0.95}.get(len(codes), 0.5),
            "second": codes[1] if len(codes) > 1 else "none",
            "second_confidence": 0.45 if len(codes) > 1 else 0.02,
            "passage": 1,
            "reason": "The document names this department." if codes else "No department is named.",
        }

    def _pairs(self, text: str) -> object:
        self.asked["pairs"] += 1
        passage = _PASSAGE.search(text)
        pairs = []
        for subject, _, value in _FACT.findall(passage[2] if passage else ""):
            words = " ".join(subject.split())
            question = f"What is {words[0].lower()}{words[1:]}?"
            answer = f"{words} is {' '.join(value.split())}."
            if int(hashlib.sha256(question.encode()).hexdigest(), 16) % 25 == 0:
                answer = f"{words} is decided anew every year."
            pairs.append({"kind": "fact", "question": question, "answer": answer})
        return {"pairs": pairs}

    def _check(self, text: str) -> object:
        self.asked["check"] += 1
        passages = " ".join(plain(found[1]) for found in _PASSAGE.findall(text))
        answer = re.search(r"\[answer ([0-9a-f]{12})\]\n(.*?)\n\[end of answer", text, re.S)
        stands = answer is not None and plain(answer[2]) in passages.replace(" is now ", " is ")
        return {
            "sentence": answer[2] if stands and answer else "",
            "reason": "The sentence stands there." if stands else "The passages do not say this.",
            "verdict": "supported" if stands else "not_supported",
        }


def plain(text: str) -> str:
    return " ".join(text.casefold().split())


_SMALL = {"the", "is", "in", "of", "and", "it", "for", "a", "now"}


def vector(text: str, size: int = 256) -> list[float]:
    """Texts with the same words get the same vector, in whatever order the words stand."""
    numbers = [0.0] * size
    for word, times in Counter(re.findall(r"\w+", text.casefold())).items():
        if word in _SMALL:
            continue
        digest = hashlib.sha256(word.encode()).digest()
        for one in range(0, 16, 2):
            place = int.from_bytes(digest[one : one + 2])
            numbers[place % size] += times if place & 0x8000 else -times
    length = math.sqrt(math.fsum(n * n for n in numbers)) or 1.0
    return [n / length for n in numbers]


# --- The line ---


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    office: ClassVar[Office]
    model: ClassVar[Model]
    certificate: ClassVar[ssl.SSLContext]
    inside: str | None = None
    """The host behind the proxy, once the app has asked for one."""

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_CONNECT(self) -> None:
        self.inside = self.path.rpartition(":")[0]
        if self.office.is_down:
            self.close_connection = True
            return
        self.send_response(200, "Connection established")
        self.end_headers()
        self.wfile.flush()
        self.connection = self.certificate.wrap_socket(self.connection, server_side=True)
        self.rfile = self.connection.makefile("rb", self.rbufsize)
        self.wfile = self.connection.makefile("wb", 0)  # type: ignore[assignment]

    def do_GET(self) -> None:
        if self.inside:
            self._microsoft()
        elif self.path == "/v1/models":
            names = ["made-up-model", "made-up-vectors"]
            self._json(200, {"object": "list", "data": [{"id": name} for name in names]})
        elif self.path == "/control":
            self._json(
                200,
                self.office.report()
                | {"asked": dict(self.model.asked), "leaked": self.model.leaked},
            )
        else:
            self._json(404, {})

    def do_POST(self) -> None:
        if self.inside:
            self._microsoft()
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.path == "/v1/chat/completions":
            self._chat(body)
        elif self.path == "/v1/embeddings":
            self.model.asked["vectors"] += len(body["input"])
            data = [{"index": n, "embedding": vector(text)} for n, text in enumerate(body["input"])]
            usage = {"prompt_tokens": sum(len(text) // 4 for text in body["input"])}
            self._json(200, {"model": body["model"], "data": data, "usage": usage})
        elif self.path == "/control":
            self._json(200, self._control(body))
        else:
            self._json(404, {})

    def _control(self, body: Mapping[str, Any]) -> object:
        if "drop_after" in body:
            self.office.drop_at = self.office.downloads.total() + body["drop_after"]
        if body.get("restore"):
            self.office.is_down = False
        if body.get("change_document"):
            return self.office.change_document()
        return {}

    def _microsoft(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        request = httpx.Request(
            self.command,
            f"https://{self.inside}{self.path}",
            headers=dict(self.headers.items()),
            content=self.rfile.read(length),
        )
        response = self.office.answer(request)
        if response is None:
            self.close_connection = True
            return
        content = response.read()
        self.send_response(response.status_code)
        for name in ("Content-Type", "Location", "Retry-After"):
            if name in response.headers:
                self.send_header(name, response.headers[name])
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _chat(self, body: Mapping[str, Any]) -> None:
        asked = body.get("response_format", {}).get("json_schema", {}).get("schema", {})
        content = json.dumps(self.model.answer(body["messages"], asked), ensure_ascii=False)
        words = sum(len(message["content"]) for message in body["messages"]) // 4
        usage = {"prompt_tokens": words, "completion_tokens": len(content) // 4 + 1}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        base = {"id": "made-up", "object": "chat.completion.chunk", "model": "made-up-model 1"}
        done = {"index": 0, "delta": {"content": content}, "finish_reason": "stop"}
        for piece in ({"choices": [done]}, {"choices": [], "usage": usage}):
            self.wfile.write(f"data: {json.dumps(base | piece)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def _json(self, status: int, value: object) -> None:
        content = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


def certificates(folder: Path) -> tuple[Path, ssl.SSLContext]:
    """The proxy signs for Microsoft's names with a certificate of its own, as many do."""
    now = datetime.datetime.now(datetime.UTC)
    ours = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Sample Mutual proxy (made up)")])
    signer, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    until = now + datetime.timedelta(days=2)
    start = now - datetime.timedelta(days=1)
    root = (
        x509.CertificateBuilder(ours, ours, signer.public_key(), 1, start, until)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(signer.public_key()), False)
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False), True
        )
        .sign(signer, hashes.SHA256())
    )
    names = [x509.DNSName(name) for name in (microsoft.LOGIN, microsoft.GRAPH, microsoft.HOST)]
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, microsoft.GRAPH)])
    leaf = (
        x509.CertificateBuilder(ours, subject, key.public_key(), 2, start, until)
        .add_extension(
            x509.SubjectAlternativeName(
                [*names, x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), False
        )
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), False)
        .sign(signer, hashes.SHA256())
    )
    public, private = folder / "company-proxy.pem", folder / "made-up-key.pem"
    pem = serialization.Encoding.PEM
    public.write_bytes(root.public_bytes(pem))
    private.write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        + leaf.public_bytes(pem)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(private)
    return public, context


def main() -> None:
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    Handler.office, Handler.model = Office(), Model()
    certificate, Handler.certificate = certificates(folder)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    files = [
        {
            **{name: value for name, value in asdict(file).items() if name != "content"},
            "has_address": file.guide is not None
            and any(SECRET_ADDRESS in words for _, words in file.guide.lines()),
            "facts": [
                {"text": fact, "page": number if file.has_pages else 1}
                for number, section in enumerate(file.guide.sections if file.guide else (), start=1)
                for fact in section.facts
            ],
        }
        for file in Handler.office.files
    ]
    ready = {
        "address": f"http://127.0.0.1:{server.server_port}",
        "certificate": str(certificate),
        "tenant": microsoft.TENANT,
        "client_id": microsoft.CLIENT,
        "secret": microsoft.SECRET,
        "site": microsoft.SITE,
        "secret_address": SECRET_ADDRESS,
        "files": files,
    }
    print(json.dumps(ready), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    # The program ends with the test, also when nobody stops it.
    threading.Thread(
        target=lambda: (sys.stdin.read(), __import__("os")._exit(0)), daemon=True
    ).start()
    main()
