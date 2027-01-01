"""The tools Agents can use. Each one shares its logic with the web endpoints."""

from typing import Annotated
from uuid import UUID

from mcp.server import MCPServer
from mcp_types import ToolAnnotations
from pydantic import BaseModel, BeforeValidator, Field

from app.mcp.auth import current_user_id
from app.mcp.requests import tool_call
from app.models.brand import BrandListItem, BrandName, BrandResponse
from app.models.generation import ProviderEnum
from app.services import brands


def _parse_brand_id(value: object) -> UUID:
    try:
        return UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Not a Brand ID. Use list_brands to find it") from None


BrandId = Annotated[
    UUID, BeforeValidator(_parse_brand_id), Field(description="The Brand's ID, from list_brands.")
]
NewBrandName = Annotated[
    BrandName,
    Field(description="2 to 120 characters. The User can't have two Brands with the same name."),
]


class BrandList(BaseModel):
    brands: list[BrandListItem]


class ProviderStatus(BaseModel):
    provider: ProviderEnum
    has_active_key: bool


class BrandDetails(BrandResponse):
    has_logo: bool
    providers: list[ProviderStatus]


def list_brands() -> BrandList:
    """List every Brand the User owns, newest first.

    Each Brand has its ID, name, logo link and Brand Kit status (not_started,
    in_progress or complete). Use the ID to refer to the Brand in other tools.
    """
    with tool_call("list_brands"):
        return BrandList(brands=brands.list_brands(current_user_id()))


def get_brand(brand_id: BrandId) -> BrandDetails:
    """Get one Brand: its name, logo, Brand Kit status and usable Providers.

    A Provider can make images for the Brand only if has_active_key is true.
    Keys are never shown here, and only the User can add one, on the Brand's
    Keys page in Basar.
    """
    with tool_call("get_brand"):
        brand = brands.get_brand(brand_id, current_user_id())
        active = brands.providers_with_active_key(brand_id)
        return BrandDetails(
            **brand.model_dump(),
            has_logo=brand.logo_url is not None,
            providers=[
                ProviderStatus(provider=provider, has_active_key=provider.value in active)
                for provider in ProviderEnum
            ],
        )


def create_brand(name: NewBrandName) -> BrandResponse:
    """Create a Brand for the User, with an empty Brand Kit and no logo.

    Use the name the User gave or agreed to.
    """
    with tool_call("create_brand"):
        return brands.create_brand(current_user_id(), name)


def rename_brand(brand_id: BrandId, name: NewBrandName) -> BrandResponse:
    """Change a Brand's name. Everything else about the Brand stays the same."""
    with tool_call("rename_brand"):
        return brands.rename_brand(brand_id, current_user_id(), name)


def register_tools(server: MCPServer) -> None:
    reads = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    adds = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    )
    # Destructive in MCP's sense: it replaces what was there.
    replaces = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=True,
        open_world_hint=False,
    )
    server.tool(title="List Brands", annotations=reads)(list_brands)
    server.tool(title="Get Brand", annotations=reads)(get_brand)
    server.tool(title="Create Brand", annotations=adds)(create_brand)
    server.tool(title="Rename Brand", annotations=replaces)(rename_brand)
