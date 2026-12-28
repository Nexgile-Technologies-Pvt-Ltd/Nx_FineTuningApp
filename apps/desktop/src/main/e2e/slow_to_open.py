"""The real engine, which takes some seconds to open a workspace. Then it writes the file `NX_TEST_OPENING`."""

import asyncio
import os
import runpy
from pathlib import Path
from typing import Any

import fastapi

ask = fastapi.FastAPI.__call__


async def slowly(self: fastapi.FastAPI, scope: Any, receive: Any, send: Any) -> None:
    if scope["type"] == "http" and scope["method"] == "POST" and scope["path"].endswith("/open"):
        Path(os.environ["NX_TEST_OPENING"]).touch()
        await asyncio.sleep(5)
    await ask(self, scope, receive, send)


fastapi.FastAPI.__call__ = slowly  # type: ignore[method-assign]
runpy.run_module("nx_engine", run_name="__main__", alter_sys=True)
