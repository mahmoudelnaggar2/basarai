"""The tools Agents can use. Each one shares its logic with the web endpoints."""

from mcp.server import MCPServer
from mcp_types import ToolAnnotations
from pydantic import BaseModel

from app.mcp.auth import current_user_id
from app.mcp.requests import tool_call
from app.models.brand import BrandListItem
from app.services import brands


class BrandList(BaseModel):
    brands: list[BrandListItem]


def list_brands() -> BrandList:
    """List every Brand the User owns, newest first.

    Each Brand has its ID, name, logo link and Brand Kit status (not_started,
    in_progress or complete). Use the ID to refer to the Brand in other tools.
    """
    with tool_call("list_brands"):
        return BrandList(brands=brands.list_brands(current_user_id()))


def register_tools(server: MCPServer) -> None:
    server.tool(
        title="List Brands",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )(list_brands)
