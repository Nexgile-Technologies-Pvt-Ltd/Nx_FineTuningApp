"""Stands in for the llama.cpp server, with the few routes and habits that matter here.

It answers with made-up text that says which adapter was on. What it does wrong is in the
files that it loads ("breaks the server"), or in the messages ("fall over")."""

import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("-m", dest="model", required=True)
    parser.add_argument("--lora-scaled", default="")
    parser.add_argument("-np", type=int, default=1)
    parser.add_argument("-c", type=int, default=0)
    options, _ = parser.parse_known_args()
    files = [pair.rsplit(":", 1)[0] for pair in options.lora_scaled.split(",") if pair]
    for name in [options.model, *files]:
        if "breaks the server" in Path(name).read_text(encoding="utf-8"):
            print("llama_model_load: error loading model: made-up trouble")
            return 1

    def words_of(name: str) -> str:
        return Path(name).read_text(encoding="utf-8").partition(" says: ")[2]

    def chances(said: str) -> object:
        return {"content": [{"token": said, "logprob": None if "broken numbers" in said else -0.1}]}

    slots = threading.Semaphore(options.np)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            if self.path == "/health":
                self.answer(200, {"status": "ok"})
            elif self.allowed():
                self.answer(200, [{"id": n, "path": name} for n, name in enumerate(files)])

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if not self.allowed():
                return
            if self.path == "/tokenize":
                self.answer(200, {"tokens": [len(word) for word in body["content"].split()]})
                return
            if self.path != "/v1/chat/completions":
                self.answer(200, {"path": self.path})
                return
            text = body["messages"][-1]["content"]
            if text == "fall over":
                os._exit(3)
            on = [files[one["id"]] for one in body.get("lora", []) if one["scale"]]
            said = " + ".join(words_of(name) for name in on or [options.model]) or "the base"
            with slots:
                if body.get("ignore_eos"):
                    self.stream(said, "without end", body["max_tokens"])
                    return
                if body.get("stream"):
                    self.stream(said, text, body.get("max_tokens"))
                    return
                if text.startswith("think"):
                    time.sleep(float(text.split()[1]))
            self.answer(
                200,
                {
                    "model": body["model"],
                    "pid": os.getpid(),
                    "choices": [{"message": {"content": said}, "logprobs": chances(said)}],
                    "lora": body.get("lora"),
                },
            )

        def allowed(self) -> bool:
            if self.headers.get("Authorization") == f"Bearer {os.environ['LLAMA_API_KEY']}":
                return True
            self.answer(401, {"error": {"message": "Invalid API Key"}})
            return False

        def answer(self, status: int, body: object) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def stream(self, said: str, text: str, longest: int | None) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            words = said.split() * (1000 if text in ("on and on", "without end") else 1)
            # "delay 0.2 0.3": so many seconds before the first word, and before the end.
            first, last = map(float, text.split()[1:]) if text.startswith("delay") else (0, 0)
            time.sleep(first)
            is_cut = longest is not None and longest < len(words)
            end = json.dumps(
                {"choices": [{"delta": {}, "finish_reason": "length" if is_cut else "stop"}]}
            )
            bits = [f"{word} " for word in words[:longest]]
            if text.startswith("in small pieces"):
                bits = [said[at : at + 2] for at in range(0, len(said), 2)]
            pieces = [json.dumps({"choices": [{"delta": {"content": bit}}]}) for bit in bits]
            if text == "without end":
                pieces.append(
                    json.dumps({"choices": [], "usage": {"completion_tokens": len(bits)}})
                )
            try:
                for piece in [*pieces, end, "[DONE]"]:
                    if piece == end:
                        time.sleep(last)
                    line = f"data: {piece}\n\n".encode()
                    self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
                    if text == "on and on":
                        time.sleep(0.03)
                self.wfile.write(b"0\r\n\r\n")
            except OSError:
                Path("hung-up.txt").write_text("the caller has gone")

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = False

        def server_bind(self) -> None:
            """Without the name of this computer, which a Mac can look for half a minute."""
            TCPServer.server_bind(self)

    try:
        server = Server((options.host, options.port), Handler)
    except OSError:
        print(f"couldn't bind HTTP server socket, hostname: {options.host}, port: {options.port}")
        return 1
    print("ready", flush=True)
    with server:
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
