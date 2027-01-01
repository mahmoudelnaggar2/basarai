"""The tools Agents can use. Each one shares its logic with the web endpoints."""

from typing import Annotated, Any, Literal
from uuid import UUID

from mcp.server import MCPServer
from mcp_types import ToolAnnotations
from pydantic import BaseModel, BeforeValidator, Field

from app.mcp.auth import current_user_id
from app.mcp.requests import tool_call
from app.models.brand import BrandListItem, BrandName, BrandResponse
from app.models.generation import ProviderEnum
from app.models.kit import (
    Audience,
    AvoidWords,
    Colors,
    KitAnswers,
    KitResponse,
    Tagline,
    ToneEnum,
)
from app.services import brands, kits
from app.services.errors import ServiceError
from app.services.kit_summary import missing_answers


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


def _refuse_blank(value: object) -> object:
    if value == [] or (isinstance(value, str) and not value.strip()):
        raise ValueError(
            "Blank. Leave it out to keep the current answer, or name it in clear to remove it"
        )
    return value


def _answer(description: str) -> tuple[BeforeValidator, Any]:
    return (
        BeforeValidator(_refuse_blank),
        Field(description=f"{description} Leave out to keep the current answer."),
    )


class BrandList(BaseModel):
    brands: list[BrandListItem]


class ProviderStatus(BaseModel):
    provider: ProviderEnum
    has_active_key: bool


class BrandDetails(BrandResponse):
    has_logo: bool
    providers: list[ProviderStatus]


class KitDetails(KitResponse):
    # The answers still needed for the Brand Kit to be complete.
    missing: list[str]


def _kit_details(kit: KitResponse) -> KitDetails:
    answers = kit.answers
    return KitDetails(
        **kit.model_dump(),
        missing=missing_answers(answers.tone, answers.audience, answers.colors),
    )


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


def get_brand_kit(brand_id: BrandId) -> KitDetails:
    """Get a Brand Kit: its answers, status, summary and what is missing.

    Answers that are null or empty were never given. `missing` names the ones
    the Brand Kit still needs to be complete; tagline and avoid_words are
    optional. Images follow the Brand Kit only once it is complete.
    """
    with tool_call("get_brand_kit"):
        return _kit_details(kits.get_kit(brand_id, current_user_id()))


def update_brand_kit(
    brand_id: BrandId,
    tagline: Annotated[
        Tagline, *_answer("The Brand's slogan, up to 160 characters. Optional.")
    ] = None,
    tone: Annotated[ToneEnum | None, *_answer("The Brand's tone of voice.")] = None,
    audience: Annotated[
        Audience, *_answer("Who the Brand is for, in 2 to 500 characters.")
    ] = None,
    colors: Annotated[
        Colors | None,
        *_answer("1 to 3 colors like #1A2B3C. They replace all the current colors."),
    ] = None,
    avoid_words: Annotated[
        AvoidWords,
        *_answer("Words or themes to avoid, up to 500 characters. Optional."),
    ] = None,
    clear: Annotated[
        list[Literal["tagline", "tone", "audience", "colors", "avoid_words"]] | None,
        Field(description="Answers to remove, only when the User asks to remove them."),
    ] = None,
) -> KitDetails:
    """Save the User's answers to a Brand Kit.

    Answers you leave out, or send as null, stay as they are. To remove one,
    name it in clear.

    Interview the User to get the answers: ask about one thing at a time, and
    save what they said or agreed to. Never invent answers. You may suggest
    some, but save them only after the User agrees. The result shows what is
    still missing.
    """
    with tool_call("update_brand_kit"):
        given = {
            "tagline": tagline,
            "tone": tone,
            "audience": audience,
            "colors": colors,
            "avoid_words": avoid_words,
        }
        changes = {name: answer for name, answer in given.items() if answer is not None}
        cleared = clear or []
        if not changes and not cleared:
            raise ServiceError(
                "NO_ANSWERS",
                "No answers were given, so nothing was done. "
                "Give at least one answer, or name one in clear.",
            )
        if both := [name for name in changes if name in cleared]:
            raise ServiceError(
                "GIVEN_AND_CLEARED",
                "An answer can't be both given and cleared, so nothing was done. "
                f"Check: {', '.join(both)}.",
            )
        empty = KitAnswers()
        changes |= {name: getattr(empty, name) for name in cleared}
        return _kit_details(kits.change_answers(brand_id, current_user_id(), changes))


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
    server.tool(title="Get Brand Kit", annotations=reads)(get_brand_kit)
    server.tool(title="Update Brand Kit", annotations=replaces)(update_brand_kit)
