"""The tools Agents can use. Each one shares its logic with the web endpoints."""

import asyncio
import base64
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from mcp.server import MCPServer
from mcp_types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from pydantic import BaseModel, BeforeValidator, Field

from app.config import settings
from app.mcp.auth import current_user_id
from app.mcp.requests import tool_call
from app.models.brand import BrandListItem, BrandName, BrandResponse
from app.models.generation import (
    GenerateRequest,
    GenerationHistoryStatusEnum,
    GenerationOriginEnum,
    GenerationStatusEnum,
    LogoModeEnum,
    PlatformPresetEnum,
    Prompt,
    ProviderEnum,
)
from app.models.kit import (
    Audience,
    AvoidWords,
    Colors,
    KitAnswers,
    KitResponse,
    Tagline,
    ToneEnum,
)
from app.services import brands, generation, history, kits
from app.services.errors import ServiceError
from app.services.kit_summary import missing_answers


def _id_parser(problem: str) -> BeforeValidator:
    def parse(value: object) -> UUID:
        try:
            return UUID(value)
        except (ValueError, TypeError, AttributeError):
            raise ValueError(problem) from None

    return BeforeValidator(parse)


BrandId = Annotated[
    UUID,
    _id_parser("Not a Brand ID. Use list_brands to find it"),
    Field(description="The Brand's ID, from list_brands."),
]
GenerationId = Annotated[
    UUID,
    _id_parser("Not a Generation ID. Use the one start_generation returned"),
    Field(description="The generation_id that start_generation returned."),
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


class GenerationState(BaseModel):
    generation_id: str
    status: GenerationStatusEnum
    provider: ProviderEnum
    platform_preset: PlatformPresetEnum
    width: int
    height: int


class GenerationOutcome(GenerationState):
    image_url: str | None
    failure_reason: str | None
    created_at: datetime
    completed_at: datetime | None


class PastGeneration(BaseModel):
    generation_id: str
    prompt: str
    provider: ProviderEnum
    platform_preset: PlatformPresetEnum
    width: int
    height: int
    logo_mode: LogoModeEnum
    status: GenerationHistoryStatusEnum
    image_url: str | None
    failure_reason: str | None
    # The default is for rows from before the migration that adds it.
    origin: GenerationOriginEnum = GenerationOriginEnum.web
    created_at: datetime
    completed_at: datetime | None


class HistoryPage(BaseModel):
    generations: list[PastGeneration]
    next_cursor: str | None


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


async def start_generation(
    brand_id: BrandId,
    prompt: Annotated[
        Prompt,
        Field(
            description="What the image should show. Basar adds the Brand Kit and the "
            "platform's size itself."
        ),
    ],
    platform_preset: Annotated[
        PlatformPresetEnum, Field(description="Where the image will be used, which sets its size.")
    ],
    logo_mode: Annotated[
        LogoModeEnum,
        Field(
            description="none: no logo. prompt: the Provider is asked to draw the logo in. "
            "watermark: the uploaded logo is placed in a corner. both: prompt and watermark. "
            "watermark and both need an uploaded logo."
        ),
    ] = LogoModeEnum.none,
    provider: Annotated[
        ProviderEnum | None,
        Field(description="Leave out unless the User chose one, or this tool said to ask."),
    ] = None,
) -> GenerationState:
    """Start making one image for a Brand. Returns a generation_id straight away.

    The image takes up to two minutes. Get it with check_generation. It keeps
    going if you disconnect, and each call may cost the User money, so never
    call this again for an image that is still being made. Each User has a daily
    limit on Generations by Agents, and failed ones count.

    If the User hasn't said where the image will be used, ask the User which
    platform it is for. Never guess the preset. Never ask for a Provider Key:
    the User adds keys in Basar.
    """
    brand_page = f"{settings.MCP_SERVER_URL.removesuffix('/mcp')}/{brand_id}"
    next_steps = {
        "NO_ACTIVE_KEY": (
            f"Send the User to {brand_page}/keys to add one. Never ask for the key itself."
        ),
        "LOGO_REQUIRED": (
            f"The User can do that at {brand_page}/settings, or you can use logo_mode none."
        ),
    }
    with tool_call("start_generation", next_steps):
        user_id = current_user_id()

        def check_everything() -> generation.PreparedGeneration:
            request = GenerateRequest(
                prompt=prompt,
                provider=provider or generation.choose_provider(brand_id, user_id),
                platform_preset=platform_preset,
                logo_mode=logo_mode,
            )
            return generation.prepare_generation(brand_id, user_id, request)

        prepared = await asyncio.to_thread(check_everything)
        generation_id = await generation.start_agent_generation(prepared)
        return GenerationState(
            generation_id=str(generation_id),
            status=GenerationStatusEnum.pending,
            provider=prepared.request.provider,
            platform_preset=platform_preset,
            width=prepared.platform.width,
            height=prepared.platform.height,
        )


def check_generation(
    generation_id: GenerationId,
) -> Annotated[CallToolResult, GenerationOutcome]:
    """See whether an image is ready, and get it.

    While the status is pending or processing, wait about 20 seconds before you
    check again. Once it has succeeded you get image_url, the full-size PNG to
    give the User, and usually a small preview for you to look at. If it failed,
    tell the User the failure_reason, and ask before starting another: the
    Provider may charge again.
    """
    with tool_call("check_generation"):
        row = generation.check_owned_generation(generation_id, current_user_id())
        outcome = GenerationOutcome(
            generation_id=row["id"],
            status=row["status"],
            provider=row["provider"],
            platform_preset=row["platform_preset"],
            width=row["width"],
            height=row["height"],
            image_url=generation.build_image_url(row["image_path"]),
            failure_reason=generation.failure_reason(row),
            created_at=row["created_at"],
            completed_at=row["completed_at"],
        )
        content = [TextContent(type="text", text=outcome.model_dump_json(indent=2))]
        if preview := generation.load_preview(row):
            content.append(
                ImageContent(
                    type="image",
                    data=base64.b64encode(preview).decode(),
                    mime_type="image/jpeg",
                )
            )
        return CallToolResult(
            content=content, structured_content=outcome.model_dump(mode="json")
        )


def list_history(
    brand_id: BrandId,
    provider: Annotated[
        ProviderEnum | None, Field(description="Only this Provider's. Leave out for both.")
    ] = None,
    status: Annotated[
        GenerationHistoryStatusEnum | None,
        Field(description="Only the ones that succeeded, or that failed. Leave out for both."),
    ] = None,
    cursor: Annotated[
        str | None,
        Field(
            description="next_cursor from the last page, to get the page after it. "
            "Keep the filters the same. Leave out for the newest."
        ),
    ] = None,
) -> HistoryPage:
    """Look through a Brand's finished Generations, newest first, 24 at a time.

    They include the User's own from Basar's web app: origin says which were
    made on the web and which by an Agent. Each one has its prompt, and its
    image_url or failure_reason. To see an image yourself, use check_generation.
    Ones still being made aren't listed.

    If next_cursor isn't null there are more, but get them only if you need to.
    """
    with tool_call("list_history"):
        rows, next_cursor = history.list_history(
            brand_id, current_user_id(), provider, status, cursor
        )
        return HistoryPage(
            generations=[
                PastGeneration(
                    **{name: row[name] for name in PastGeneration.model_fields if name in row},
                    generation_id=row["id"],
                    image_url=generation.build_image_url(row["image_path"]),
                    failure_reason=generation.failure_reason(row),
                )
                for row in rows
            ],
            next_cursor=next_cursor,
        )


def register_tools(server: MCPServer) -> None:
    reads = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    adds = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    )
    asks_a_provider = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=True,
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
    server.tool(title="Start Generation", annotations=asks_a_provider)(start_generation)
    server.tool(title="Check Generation", annotations=reads)(check_generation)
    server.tool(title="List History", annotations=reads)(list_history)
