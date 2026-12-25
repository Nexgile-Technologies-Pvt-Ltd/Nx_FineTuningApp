"""Stands in for the llama.cpp server. Every answer is made up: it is the name of the version, so
that a test can see who answered. The app starts it like the real one, with the same arguments.

Files in the folder `NX_SCENARIO_7` say how it behaves, and each request looks at them:

    broken v2    Every request for the version v2 fails with an error 500.
    slow         A streamed answer has a pause of 0.5 seconds after each of its words.
"""

import argparse
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WORDS = 6
WISHES = Path(os.environ["NX_SCENARIO_7"])


def main() -> None:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--lora-scaled", default="")
    options, _ = parser.parse_known_args()
    adapters = [pair.rsplit(":", 1)[0] for pair in options.lora_scaled.split(",") if pair]
    # `engine.py` writes the name of the version to the end of its made-up weights.
    names = [Path(it).read_text("utf-8").partition(" says: ")[2] for it in adapters]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            if self.path == "/health":
                self.answer(200, {"status": "ok"})
            else:
                self.answer(200, [{"id": n, "path": path} for n, path in enumerate(adapters)])

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            on = [names[one["id"]] for one in body.get("lora", []) if one["scale"]]
            name = " ".join(on) or "base"
            if (WISHES / f"broken {name}").exists():
                self.answer(500, {"error": {"message": "Made-up failure for this test"}})
            elif body.get("stream"):
                self.stream(name)
            else:
                chances = {"content": [{"token": name, "logprob": -0.1}]}
                message = {"role": "assistant", "content": name}
                choice = {"index": 0, "message": message, "finish_reason": "stop"}
                self.answer(
                    200,
                    {
                        **self.base(name),
                        "object": "chat.completion",
                        "choices": [choice | {"logprobs": chances}],
                    },
                )

        def base(self, name: str) -> dict[str, object]:
            usage = {"prompt_tokens": 12, "completion_tokens": WORDS, "total_tokens": 12 + WORDS}
            return {"id": "made-up", "created": 0, "model": name, "usage": usage}

        def answer(self, status: int, body: object) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def stream(self, name: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for word in range(1, WORDS + 1):
                end = "stop" if word == WORDS else None
                choice = {"index": 0, "delta": {"content": f"{name} "}, "finish_reason": end}
                self.piece(
                    json.dumps(
                        {
                            **self.base(name),
                            "object": "chat.completion.chunk",
                            "choices": [choice],
                        }
                    )
                )
                if (WISHES / "slow").exists():
                    time.sleep(0.5)
            self.piece("[DONE]")
            self.wfile.write(b"0\r\n\r\n")

        def piece(self, data: str) -> None:
            line = f"data: {data}\n\n".encode()
            self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
            self.wfile.flush()

    class Server(ThreadingHTTPServer):
        daemon_threads = True

    with Server((options.host, options.port), Handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
