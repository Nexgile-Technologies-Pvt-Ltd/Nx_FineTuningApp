"""Stands in for vLLM, with the few routes and habits that matter here.

It is started like the Python of the pack. It answers with made-up text that says which
adapter was on. What goes wrong is in the files that it loads: "breaks the server",
"does not fit"."""

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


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
                message = {"content": says[body["model"]]}
                self.answer(200, {"pid": os.getpid(), "choices": [{"message": message}]})
            else:
                self.answer(404, {"error": {"message": "not here"}})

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

    with ThreadingHTTPServer((options.host, options.port), Handler) as server:
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
