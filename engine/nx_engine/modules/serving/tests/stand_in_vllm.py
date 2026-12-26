"""Stands in for vLLM, with the few routes and habits that matter here.

It is started like the Python of the pack. It answers with made-up text that says which
adapter was on. What goes wrong is in the files that it loads: "breaks the server",
"does not fit", or in the messages: "fall over". A model that says "loads slowly" needs a
second to load. "write 0.1 0.5" asks for a first word after 0.1 seconds, and the end after
0.5 more."""

import argparse
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer


class BreaksError(Exception):
    pass


def words_of(folder: str) -> str:
    file = next(Path(folder).glob("*.safetensors"))
    text = file.read_text(encoding="utf-8").partition(" says: ")[2]
    if "breaks the server" in text:
        raise BreaksError
    return text


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("model")
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--served-model-name", required=True)
    parser.add_argument("--enable-lora", action="store_true")
    parser.add_argument("--lora-modules", nargs="*", default=[])
    options, _ = parser.parse_known_args(sys.argv[sys.argv.index("serve") + 1 :])
    try:
        says = {options.served_model_name: words_of(options.model)}
        says |= {
            name: words_of(path) for name, path in (m.split("=") for m in options.lora_modules)
        }
    except BreaksError:
        print("ValueError: base_model.model.x is unsupported LoRA weight")
        return 1

    if any("loads slowly" in text for text in says.values()):
        time.sleep(1)
    gpu = os.environ.get("CUDA_VISIBLE_DEVICES")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            if self.path == "/health" or self.allowed():
                self.answer(200, {"data": [{"id": name} for name in says]})

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if not self.allowed():
                return
            if self.path == "/v1/load_lora_adapter" and options.enable_lora:
                self.load(body["lora_name"], body["lora_path"])
            elif self.path == "/tokenize":
                self.answer(200, {"tokens": body["prompt"].split()})
            elif self.path == "/v1/chat/completions" and body["model"] in says:
                text = body["messages"][-1]["content"]
                if text == "fall over":
                    os._exit(3)
                first, more = (
                    (float(t) for t in (*text.split(), 0, 0)[1:3])
                    if (text.startswith("write"))
                    else (0.0, 0.0)
                )
                message = {"content": says[body["model"]]}
                if body.get("stream"):
                    self.stream(message, first, more)
                    return
                time.sleep(first + more)
                said = {"pid": os.getpid(), "gpu": gpu, "choices": [{"message": message}]}
                self.answer(200, said)
            else:
                self.answer(404, {"error": {"message": "not here"}})

        def stream(self, delta: object, first: float, more: float) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for wait, piece in (
                (first, {"gpu": gpu, "choices": [{"delta": delta}]}),
                (more, "[DONE]"),
            ):
                time.sleep(wait)
                line = f"data: {json.dumps(piece)}\n\n".encode()
                self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")

        def load(self, name: str, path: str) -> None:
            try:
                text = words_of(path)
            except BreaksError:
                os._exit(3)
            if text == "does not fit":
                self.answer(400, {"error": {"message": "made-up trouble"}})
                return
            says[name] = text
            self.answer(200, {})

        def allowed(self) -> bool:
            if self.headers.get("Authorization") == f"Bearer {os.environ['VLLM_API_KEY']}":
                return True
            self.answer(401, {"error": {"message": "Unauthorized"}})
            return False

        def answer(self, status: int, body: object) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    class Server(ThreadingHTTPServer):
        request_queue_size = 256
        daemon_threads = True

        def server_bind(self) -> None:
            """Without the name of this computer, which a Mac can look for half a minute."""
            TCPServer.server_bind(self)

    with Server((options.host, options.port), Handler) as server:
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
