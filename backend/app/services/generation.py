"""The steps that make a Generation, shared by every way of asking for one.

A Generation is made in three steps, so the slow part can run on its own:

1. prepare_generation: every check that can refuse the request. Writes nothing.
2. create_generation, or create_agent_generation with its daily limit: saves the
   pending Generation and returns its ID.
3. run_generation: calls the Provider, stores the image and saves the outcome.

The web waits for all three. For Agents, start_agent_generation runs the third in the
background (ADR-0002). Steps 1 and 2 block, and so does everything step 3 does
besides calling the Provider, so all of it runs in threads: on the event loop
it would freeze every other request.

A restart ends the third step. An Agent's Generation that is still unfinished
after INTERRUPTED_AFTER is marked as failed when it is checked or its Brand's
history is listed. From then on it is over: if it was only slow, its late
outcome is dropped and its image is removed. It is never retried, because the
Provider may already have charged for it.
"""

import asyncio
import logging
import traceback
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from app.config import settings
from app.core.supabase import get_service_client
from app.core.vault import read_secret
from app.models.generation import (
    GenerateRequest,
    GenerationOriginEnum,
    LogoModeEnum,
    ProviderEnum,
)
from app.services import background
from app.services.brands import (
    BrandNotFoundError,
    get_owned_brand,
    providers_with_active_key,
)
from app.services.error_mapping import ERROR_USER_MESSAGES, classify_provider_error
from app.services.errors import ServiceError
from app.services.postprocess import make_preview, resize_to_preset
from app.services.presets import (
    MODEL_FOR_PROVIDER,
    PLATFORM_PRESETS,
    PRESET_TO_ASPECT_RATIO,
)
from app.services.prompt_composer import (
    BrandContext,
    PlatformContext,
    build_platform_context,
    compose_full_prompt,
)
from app.services.providers.base import ProviderError, ProviderResult
from app.services.providers.gemini_image import gemini_generate
from app.services.providers.openai_image import openai_generate
from app.services.watermark import apply_watermark

logger = logging.getLogger(__name__)

PROVIDER_TIMEOUT_SECONDS = 120.0
# Well above the Provider's limit plus the time to store the image.
INTERRUPTED_AFTER = timedelta(minutes=5)
_UNFINISHED = ("pending", "processing")


class GenerationError(ServiceError):
    """A Generation that was refused or failed."""


class GenerationRefusedError(GenerationError):
    """The Brand isn't ready for this request. No Generation was created."""


class GenerationNotFoundError(GenerationError):
    """The Generation doesn't exist, or belongs to another User."""

    def __init__(self):
        super().__init__("GENERATION_NOT_FOUND", "Generation not found")


class ProviderFailedError(GenerationError):
    """The Provider failed. The Generation is saved as failed."""


class GenerationOverError(GenerationError):
    """An Agent's Generation was marked as interrupted, or deleted, while it ran."""

    def __init__(self):
        super().__init__("GENERATION_OVER", "This Generation is already over.")


class GenerationInternalError(GenerationError):
    """Something in Basar failed. The Generation is saved as failed."""


@dataclass(frozen=True)
class PreparedGeneration:
    """A request that passed every check, with what is needed to run it."""

    request: GenerateRequest = field(repr=False)
    brand_id: UUID
    brand: dict = field(repr=False)
    provider_key: dict = field(repr=False)
    model: str
    platform: PlatformContext
    brand_context: BrandContext | None = field(repr=False)
    origin: GenerationOriginEnum = GenerationOriginEnum.web

    @property
    def is_from_agent(self) -> bool:
        return self.origin is GenerationOriginEnum.agent

    @property
    def brand_has_logo(self) -> bool:
        return bool(self.brand.get("logo_path"))


def choose_provider(brand_id: UUID, user_id: str) -> ProviderEnum:
    """The Provider to use when none was asked for: the only one with an active key."""
    get_owned_brand(brand_id, user_id)
    active = sorted(providers_with_active_key(brand_id))
    if not active:
        raise GenerationRefusedError("NO_ACTIVE_KEY", "This Brand has no active Provider Key.")
    if len(active) > 1:
        raise GenerationRefusedError(
            "PROVIDER_REQUIRED", f"This Brand can use both {' and '.join(reversed(active))}."
        )
    return ProviderEnum(active[0])


def prepare_generation(
    brand_id: UUID, user_id: str, request: GenerateRequest
) -> PreparedGeneration:
    """Check everything that can fail early. Creates nothing if it raises."""
    brand = get_owned_brand(brand_id, user_id)

    if _needs_watermark(request) and not brand.get("logo_path"):
        raise GenerationRefusedError(
            "LOGO_REQUIRED",
            "This logo mode requires an uploaded brand logo. Please upload a logo on the Settings page.",
        )

    provider_key = _get_active_key(brand_id, request.provider.value)

    preset = request.platform_preset.value
    width, height, _label = PLATFORM_PRESETS[preset]
    return PreparedGeneration(
        request=request,
        brand_id=brand_id,
        brand=brand,
        provider_key=provider_key,
        model=MODEL_FOR_PROVIDER[request.provider.value],
        platform=build_platform_context(
            preset_id=preset,
            width=width,
            height=height,
            aspect_ratio=PRESET_TO_ASPECT_RATIO[preset],
        ),
        brand_context=_get_brand_kit_context(brand_id, brand["name"]),
    )


def create_generation(prepared: PreparedGeneration) -> UUID:
    """Save a web Generation as pending and return its ID.

    Doesn't name the origin, whose default is web, so the web keeps working if
    this code is deployed before the migrations.
    """
    generation_id = uuid4()
    get_service_client().table("generations").insert(
        {
            "id": str(generation_id),
            "brand_id": str(prepared.brand_id),
            "status": "pending",
            **_request_columns(prepared),
        }
    ).execute()
    _log_start(generation_id, prepared)
    return generation_id


def create_agent_generation(prepared: PreparedGeneration) -> UUID:
    """Save an Agent's Generation as pending, unless its User is at the daily limit.

    One database function checks the limit, creates the Generation and counts
    it, so simultaneous requests can't exceed the limit.
    """
    limit = settings.AGENT_DAILY_GENERATION_LIMIT
    if limit == 0:
        raise GenerationRefusedError(
            "AGENT_GENERATIONS_OFF", "Generations by Agents are turned off in Basar."
        )
    generation_id = uuid4()
    available_at = (
        get_service_client()
        .rpc(
            "create_agent_generation",
            {
                "p_id": str(generation_id),
                "p_brand_id": str(prepared.brand_id),
                "p_daily_limit": limit,
                **{f"p_{name}": value for name, value in _request_columns(prepared).items()},
            },
        )
        .execute()
        .data
    )
    if available_at:
        raise GenerationRefusedError(
            "DAILY_LIMIT",
            f"The User has reached the limit of {limit} Agent Generations in 24 hours, "
            "across all their Brands. "
            f"Agents can generate again from {_next_minute(available_at)}.",
        )
    _log_start(generation_id, prepared)
    return generation_id


def _next_minute(timestamp: str) -> str:
    """The time in UTC, rounded up so that it is never too early."""
    time = datetime.fromisoformat(timestamp).astimezone(UTC) + timedelta(
        seconds=59, microseconds=999_999
    )
    return f"{time:%Y-%m-%d %H:%M} UTC"


def _log_start(generation_id: UUID, prepared: PreparedGeneration) -> None:
    request = prepared.request
    logger.info(
        "generate start generation_id=%s brand_id=%s provider=%s preset=%s logo_mode=%s",
        generation_id, prepared.brand_id, request.provider.value,
        request.platform_preset.value, request.logo_mode.value,
    )


async def run_generation(generation_id: UUID, prepared: PreparedGeneration) -> dict:
    """Make and store the image, then return the succeeded Generation's row.

    On failure the Generation is saved as failed before the error is raised.
    """
    brand_id = prepared.brand_id
    try:
        row = await _make_image(generation_id, prepared)
    except ProviderError as exc:
        await asyncio.to_thread(
            _mark_failed, generation_id, prepared, exc.code, exc.user_message
        )
        logger.info(
            "generate failed code=%s generation_id=%s brand_id=%s",
            exc.code, generation_id, brand_id,
        )
        raise ProviderFailedError(exc.code, exc.user_message) from exc
    except GenerationOverError:
        logger.info(
            "generate finished too late generation_id=%s brand_id=%s", generation_id, brand_id
        )
        await asyncio.to_thread(_remove_unused_image, generation_id, brand_id)
        raise
    except Exception as exc:
        # Not the message: a database error can quote the row, prompt included.
        logger.error(
            "generate pipeline unexpected error generation_id=%s brand_id=%s error=%s\n%s",
            generation_id, brand_id, type(exc).__name__,
            "".join(traceback.format_tb(exc.__traceback__)),
        )
        await asyncio.to_thread(
            _mark_failed, generation_id, prepared, "INTERNAL_ERROR", "Internal error"
        )
        if prepared.is_from_agent:
            await asyncio.to_thread(_remove_unused_image, generation_id, brand_id)
        raise GenerationInternalError(
            "INTERNAL_ERROR", "Something went wrong. Please try again."
        ) from exc

    logger.info(
        "generate success generation_id=%s brand_id=%s",
        generation_id, brand_id,
    )
    return row


async def start_agent_generation(prepared: PreparedGeneration) -> UUID:
    """Create the Generation and run it in the background. Returns its ID at once."""
    prepared = replace(prepared, origin=GenerationOriginEnum.agent)

    async def create_and_run() -> UUID:
        generation_id = await asyncio.to_thread(create_agent_generation, prepared)
        background.start(
            _run_in_background(generation_id, prepared), name=f"generation {generation_id}"
        )
        return generation_id

    # Shielded, so an Agent that disconnects here can't leave a Generation that
    # was created but never runs.
    return await asyncio.shield(background.start(create_and_run(), name="new generation"))


async def _run_in_background(generation_id: UUID, prepared: PreparedGeneration) -> None:
    try:
        await run_generation(generation_id, prepared)
    except GenerationError:
        pass  # Already logged and saved, for check_generation to report.
    except Exception as exc:
        logger.error(
            "generate outcome not saved generation_id=%s error=%s",
            generation_id, type(exc).__name__,
        )


def check_owned_generation(generation_id: UUID, user_id: str) -> dict:
    """The Generation as it is now, marked as failed if it was interrupted."""
    row = get_owned_generation(generation_id, user_id)
    if row["status"] in _UNFINISHED:
        mark_interrupted("id", generation_id)
        # Read again: it may have finished, or been deleted, in the meantime.
        row = get_owned_generation(generation_id, user_id)
    return row


def mark_interrupted(column: Literal["id", "brand_id"], value: UUID) -> None:
    """Mark one Generation, or a Brand's, as failed if it was interrupted.

    The database decides which ones match as it changes them, so one that has
    just finished keeps its outcome. If this fails nothing changes, and the next
    check tries again.
    """
    now = datetime.now(UTC)
    try:
        rows = (
            get_service_client()
            .table("generations")
            .update(
                {
                    "status": "failed",
                    "error_code": "INTERRUPTED",
                    "error_message": ERROR_USER_MESSAGES["INTERRUPTED"],
                    "completed_at": now.isoformat(),
                }
            )
            .eq(column, str(value))
            .eq("origin", GenerationOriginEnum.agent.value)
            .in_("status", _UNFINISHED)
            .lt("created_at", (now - INTERRUPTED_AFTER).isoformat())
            .execute()
            .data
        ) or []
    except Exception as exc:
        logger.warning(
            "interrupted generations not marked %s=%s error=%s", column, value, type(exc).__name__
        )
        return
    for row in rows:
        logger.info("generate interrupted generation_id=%s brand_id=%s", row["id"], row["brand_id"])
        # The restart may have come after the image was stored.
        _remove_unused_image(row["id"], row["brand_id"])


def _remove_unused_image(generation_id: UUID | str, brand_id: UUID | str) -> None:
    """Remove a Generation's stored image, unless the Generation succeeded."""
    client = get_service_client()
    try:
        result = (
            client.table("generations")
            .select("status")
            .eq("id", str(generation_id))
            .maybe_single()
            .execute()
        )
        if result is not None and result.data and result.data["status"] == "succeeded":
            return
        client.storage.from_(settings.STORAGE_BUCKET).remove(
            [_image_path(brand_id, generation_id)]
        )
    except Exception as exc:
        logger.error(
            "unused image not removed generation_id=%s brand_id=%s error=%s",
            generation_id, brand_id, type(exc).__name__,
        )


def _image_path(brand_id: UUID | str, generation_id: UUID | str) -> str:
    return f"brands/{brand_id}/generations/{generation_id}.png"


def get_owned_generation(generation_id: UUID, user_id: str) -> dict:
    result = (
        get_service_client()
        .table("generations")
        .select("*")
        .eq("id", str(generation_id))
        .maybe_single()
        .execute()
    )
    if result is None or result.data is None:
        raise GenerationNotFoundError
    try:
        get_owned_brand(result.data["brand_id"], user_id)
    except BrandNotFoundError:
        raise GenerationNotFoundError from None
    return result.data


def failure_reason(row: dict) -> str | None:
    """Why a Generation failed, in words that are safe to show anyone."""
    if row["status"] != "failed":
        return None
    return ERROR_USER_MESSAGES.get(row["error_code"], "Something went wrong in Basar.")


def build_image_url(image_path: str | None) -> str | None:
    if not image_path:
        return None
    return (
        f"{settings.SUPABASE_URL}/storage/v1/object/public/"
        f"{settings.STORAGE_BUCKET}/{image_path}"
    )


def load_preview(row: dict) -> bytes | None:
    """A small JPEG of the image, or None if there isn't one or it can't be made."""
    if not row.get("image_path"):
        return None
    try:
        bucket = get_service_client().storage.from_(settings.STORAGE_BUCKET)
        return make_preview(bucket.download(row["image_path"]))
    except Exception as exc:
        logger.warning(
            "preview failed generation_id=%s error=%s", row["id"], type(exc).__name__
        )
        return None


def _needs_watermark(request: GenerateRequest) -> bool:
    return request.logo_mode in (LogoModeEnum.watermark, LogoModeEnum.both)


def _get_active_key(brand_id: UUID, provider: str) -> dict:
    client = get_service_client()
    result = (
        client.table("provider_keys")
        .select("*")
        .eq("brand_id", str(brand_id))
        .eq("provider", provider)
        .eq("is_active", True)
        .maybe_single()
        .execute()
    )
    if result is None or result.data is None:
        raise GenerationRefusedError(
            "NO_ACTIVE_KEY",
            f"No active {provider} key for this brand. Add or activate a key on the Keys page.",
        )
    return result.data


def _get_brand_kit_context(brand_id: UUID, brand_name: str) -> BrandContext | None:
    """Fetch raw brand kit fields for a complete kit, or None."""
    client = get_service_client()
    result = (
        client.table("brand_kits")
        .select("tagline, tone, audience, colors, avoid_words, status")
        .eq("brand_id", str(brand_id))
        .maybe_single()
        .execute()
    )
    if result is None or result.data is None:
        return None
    row = result.data
    if row.get("status") != "complete":
        return None
    return BrandContext(
        name=brand_name,
        tagline=row.get("tagline"),
        tone=row.get("tone"),
        audience=row.get("audience"),
        colors=row.get("colors") or [],
        avoid_words=row.get("avoid_words"),
    )


def _request_columns(prepared: PreparedGeneration) -> dict:
    request = prepared.request
    return {
        "prompt": request.prompt,
        "provider": request.provider.value,
        "model": prepared.model,
        "platform_preset": request.platform_preset.value,
        "width": prepared.platform.width,
        "height": prepared.platform.height,
        "logo_mode": request.logo_mode.value,
    }


async def _make_image(generation_id: UUID, prepared: PreparedGeneration) -> dict:
    full_prompt, api_key = await asyncio.to_thread(_begin, generation_id, prepared)
    result = await _call_provider(prepared, full_prompt, api_key)
    return await asyncio.to_thread(_store_image, generation_id, prepared, result)


def _begin(generation_id: UUID, prepared: PreparedGeneration) -> tuple[str, str]:
    if not _save_status(generation_id, prepared, {"status": "processing"}):
        _stop_if_over(prepared)

    full_prompt = compose_full_prompt(
        user_prompt=prepared.request.prompt,
        brand_context=prepared.brand_context,
        platform=prepared.platform,
        logo_mode=prepared.request.logo_mode.value,
        brand_has_logo=prepared.brand_has_logo,
    )
    return full_prompt, read_secret(prepared.provider_key["vault_secret_id"])


def _store_image(
    generation_id: UUID, prepared: PreparedGeneration, result: ProviderResult
) -> dict:
    image_bytes = resize_to_preset(result.image_bytes, prepared.platform.width, prepared.platform.height)
    bucket = get_service_client().storage.from_(settings.STORAGE_BUCKET)
    if _needs_watermark(prepared.request):
        image_bytes = apply_watermark(
            image_bytes, bucket.download(prepared.brand["logo_path"])
        )

    image_path = _image_path(prepared.brand_id, generation_id)
    bucket.upload(
        image_path,
        image_bytes,
        {"content-type": "image/png", "upsert": "false"},
    )
    return _mark_succeeded(generation_id, prepared, image_path, result.request_id)


async def _call_provider(
    prepared: PreparedGeneration, full_prompt: str, api_key: str
) -> ProviderResult:
    if prepared.request.provider is ProviderEnum.openai:
        call = openai_generate(
            api_key=api_key,
            prompt=full_prompt,
            width=prepared.platform.width,
            height=prepared.platform.height,
            model=prepared.model,
        )
    else:
        call = asyncio.to_thread(
            gemini_generate,
            api_key=api_key,
            prompt=full_prompt,
            aspect_ratio=prepared.platform.aspect_ratio,
            model=prepared.model,
        )
    try:
        return await asyncio.wait_for(call, timeout=PROVIDER_TIMEOUT_SECONDS)
    except TimeoutError as exc:
        raise ProviderError(
            "TIMEOUT",
            "The request took too long to complete. Please try again.",
        ) from exc
    except ProviderError:
        raise
    except Exception as exc:
        code, user_msg = classify_provider_error(exc)
        raise ProviderError(code, user_msg) from exc


def _mark_succeeded(
    generation_id: UUID,
    prepared: PreparedGeneration,
    image_path: str,
    provider_request_id: str | None,
) -> dict:
    client = get_service_client()
    now_iso = datetime.now(UTC).isoformat()
    updated_rows = _save_status(
        generation_id,
        prepared,
        {
            "status": "succeeded",
            "image_path": image_path,
            "provider_request_id": provider_request_id,
            "completed_at": now_iso,
        },
    )

    key_id = prepared.provider_key["id"]
    try:
        client.table("provider_keys").update({"last_used_at": now_iso}).eq(
            "id", key_id
        ).execute()
    except Exception:
        logger.warning(
            "Failed to update last_used_at for key %s (non-critical)", key_id
        )

    row = updated_rows[0] if updated_rows else None
    if row is None:
        _stop_if_over(prepared)
        try:
            row = (
                client.table("generations")
                .select("*")
                .eq("id", str(generation_id))
                .single()
                .execute()
                .data
            )
        except Exception:
            logger.warning(
                "Failed to re-fetch generation %s after success update",
                generation_id,
            )
    if row is None:
        logger.error(
            "No row data for succeeded generation %s brand_id=%s; constructing minimal row",
            generation_id, prepared.brand_id,
        )
        row = {
            "id": str(generation_id),
            **_request_columns(prepared),
            "status": "succeeded",
            "image_path": image_path,
            "error_code": None,
            "error_message": None,
            "created_at": now_iso,
            "completed_at": now_iso,
        }
    return row


def _stop_if_over(prepared: PreparedGeneration) -> None:
    """Called when a change matched no row, which for an Agent's means it is over."""
    if prepared.is_from_agent:
        raise GenerationOverError


def _mark_failed(
    generation_id: UUID, prepared: PreparedGeneration, code: str, message: str
) -> None:
    _save_status(
        generation_id,
        prepared,
        {
            "status": "failed",
            "error_code": code,
            "error_message": (message or "")[:1000],
            "completed_at": datetime.now(UTC).isoformat(),
        },
    )


def _save_status(
    generation_id: UUID, prepared: PreparedGeneration, values: dict
) -> list[dict]:
    """Save how a running Generation is doing. Returns the updated rows.

    An Agent's Generation changes only while it is unfinished, so a late outcome
    can't replace the one from mark_interrupted.
    """
    query = (
        get_service_client().table("generations").update(values).eq("id", str(generation_id))
    )
    if prepared.is_from_agent:
        query = query.in_("status", _UNFINISHED)
    return query.execute().data or []
