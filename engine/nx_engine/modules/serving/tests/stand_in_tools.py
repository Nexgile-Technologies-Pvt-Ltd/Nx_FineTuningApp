"""Stands in for the converters of llama.cpp. It writes a few made-up bytes.

What it does is in a file `behaviour.txt` beside it in the work folder's parent, or it just
works. So the tests need no add-on pack."""

import os
import sys
import time
from pathlib import Path


def main() -> int:
    arguments = sys.argv[1:]
    wish = ""
    if behaviour := os.environ.get("NX_STAND_IN"):
        wish = Path(behaviour).read_text() if Path(behaviour).is_file() else ""
        with Path(behaviour).with_name("calls.txt").open("a") as calls:
            calls.write(" ".join(arguments) + "\n")
    if wish == "hang":
        time.sleep(60)
    if wish:
        print(wish)
        return 1
    if "--outfile" in arguments:
        source = Path(arguments[arguments.index("--outfile") - 1])
        if "--base" in arguments:
            source = Path(arguments[arguments.index("--base") - 1])
        names = ",".join(sorted(p.name for p in source.iterdir()))
        target = Path(arguments[arguments.index("--outfile") + 1])
        said = b"".join(p.read_bytes() for p in sorted(source.glob("*.safetensors")))
        said = said[said.rfind(b" says: ") :] if b" says: " in said else b""
        newer = " by a newer tool" if arguments[0] == "newer" else ""
        target.write_text(f"GGUF made up{newer} from {names}{said.decode()}")
    else:
        source, target = Path(arguments[-3]), Path(arguments[-2])
        target.write_text(f"{source.read_text()} as {arguments[-1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
