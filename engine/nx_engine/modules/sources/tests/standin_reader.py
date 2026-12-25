"""Stands in for the program of the parser pack. It has the real main loop, but no Docling.

What it does with a file depends on the first word in the file.
"""

import importlib.util
import os
import sys
import time
from pathlib import Path

WORKER = Path(__file__).parents[1] / "parsing" / "reader" / "worker.py"

if os.environ.get("STANDIN_DOES_NOT_START"):
    raise SystemExit("made-up reason")

spec = importlib.util.spec_from_file_location("worker", WORKER)
assert spec is not None
assert spec.loader is not None
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


class StandIn:
    def __init__(self, models, threads):
        assert models.name == "models"

    def read(self, name, job, folder):
        text = Path(job["file"]).read_text(encoding="utf-8")
        word = text.split()[0]
        if word == "crash":
            os._exit(3)
        if word == "wrong":
            raise ValueError("a message with words from the document")
        if word == "call":
            import socket

            socket.create_connection(("127.0.0.1", 9))
        if word == "start":
            import subprocess

            subprocess.run([sys.executable, "--version"], check=False)
        if word == "slow":
            time.sleep(60)
        if word == "pages":
            with (folder / f"{name}.pages").open("ab", buffering=0) as done:
                for _ in range(6):
                    time.sleep(0.2)
                    done.write(b".")
        images = []
        if word == "picture":
            images = [str(folder / f"{name}.pictures.1.png")]
            Path(images[0]).write_bytes(b"made-up picture")
        part = {"page": 1, "box": None, "text": f"{os.getpid()} {job['kind']} {text}"}
        item = {"kind": "paragraph", "level": None, "layer": "body", "parts": [part]}
        item |= {"joiner": " ", "confidence": None, "table": None}
        page = {"number": 1, "width": 0.0, "height": 0.0}
        return {"items": [item], "pages": [page], "notes": ["from the reader"], "images": images}


vars(worker).update(Worker=StandIn, IDLE_SECONDS=float(os.environ.get("STANDIN_IDLE", "20")))
worker.main()
