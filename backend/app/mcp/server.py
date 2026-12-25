"""The SDK's server, with its answers to invalid arguments made fit for Agents."""

from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

from app.mcp.requests import log_refused


class BasarMCPServer(MCPServer):
    async def call_tool(self, name: str, arguments: dict[str, Any], context=None):
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as exc:
            if not isinstance(exc.__cause__, ValidationError):
                raise
            # The SDK's text names internal classes and the Pydantic version.
            log_refused(name)
            raise ToolError(
                f"Error executing tool {name}: Nothing was done. "
                f"Fix this and try again: {_describe(exc.__cause__)}"
                # Keeping the cause makes the SDK log only the argument names.
            ) from exc.__cause__


def _describe(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in problem['loc'])}: "
        f"{problem['msg'].removeprefix('Value error, ')}"
        for problem in error.errors(include_input=False, include_url=False)
    )
