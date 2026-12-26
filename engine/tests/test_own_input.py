"""The standard input of the engine belongs to the engine alone (`nx_engine/core/own_input.py`)."""

import subprocess
import sys

# Reads orders the whole time, as the engine does, and starts another program as a library would: it says nothing
# about the input. The other program tries to read one line.
PROGRAM = """
import subprocess, sys, threading, time
from nx_engine.core import own_input

orders = own_input.take()
reader = threading.Thread(target=lambda: print("order:", orders.readline().decode().strip(), flush=True))
reader.start()
time.sleep(0.5)  # until it waits for the first order
other = [sys.executable, "-c", "import sys; print('other:', repr(sys.stdin.readline()))"]
print(subprocess.run(other, stdout=subprocess.PIPE, text=True, timeout=30).stdout.strip(), flush=True)
reader.join()
"""


def test_another_program_neither_waits_for_our_orders_nor_takes_them() -> None:
    pipe = subprocess.PIPE
    with subprocess.Popen(
        [sys.executable, "-c", PROGRAM], stdin=pipe, stdout=pipe, text=True
    ) as program:
        assert program.stdin and program.stdout
        assert program.stdout.readline() == "other: ''\n"
        program.stdin.write("stop\n")
        program.stdin.flush()
        assert program.stdout.readline() == "order: stop\n"
    assert program.returncode == 0
