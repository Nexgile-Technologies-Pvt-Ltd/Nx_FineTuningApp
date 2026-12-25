"""Offers the tools of `agent.py` over the Model Context Protocol, to the program that has started this one.

    nxft mcp --files FOLDER

It needs the official package `mcp` (https://github.com/modelcontextprotocol/python-sdk). Nothing listens on the
network: the program and this one talk through the standard input and output.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from ._http import NxError
from ._version import __version__
from .agent import ABOUT, TOOLS, Tool, Toolbox

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer


class PackageMissing(NxError):
    """The package `mcp` is not installed."""

    def __init__(self) -> None:
        super().__init__(
            "The package “mcp” is missing.",
            next_step="Install it with: pip install 'nx-finetuning[mcp]'. It needs Python 3.11 or newer.",
        )


def server(box: Toolbox) -> MCPServer[Any]:
    """The server with all tools. `run()` answers until the other program closes the connection."""
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp_types import ToolAnnotations
    except ImportError:
        raise PackageMissing from None
    made: MCPServer[Any] = MCPServer(
        "nx-finetuning",
        title="Nx FineTuningApp",
        version=__version__,
        instructions=ABOUT,
        log_level="WARNING",
    )
    for tool in TOOLS:
        made.add_tool(
            _callable(box, tool),
            name=tool.name,
            title=tool.title,
            annotations=ToolAnnotations(
                title=tool.title,
                read_only_hint=tool.reads_only,
                destructive_hint=tool.deletes,
                open_world_hint=False,
            ),
            structured_output=False,  # only as text can the data stand between its marks
        )
    return made


def _callable(box: Toolbox, tool: Tool) -> Callable[..., Any]:
    """A function with the name, the text and the values of the method, which goes through `Toolbox.use`."""
    from mcp_types import CallToolResult, TextContent

    method = getattr(box, tool.name)

    @functools.wraps(method)
    def use(**values: Any) -> CallToolResult:
        answer = box.use(tool.name, **values)
        return CallToolResult(
            content=[TextContent(type="text", text=answer.text)], is_error=answer.is_error
        )

    signature = inspect.signature(method, eval_str=True)
    use.__signature__ = signature.replace(return_annotation=CallToolResult)  # type: ignore[attr-defined]
    use.__annotations__ = {name: one.annotation for name, one in signature.parameters.items()}
    use.__doc__ = inspect.getdoc(method)
    del use.__wrapped__  # type: ignore[attr-defined]
    return use
