"""The steps that make a Generation, shared by every way of asking for one.

A Generation is made in three steps, so the slow part can run on its own:

1. prepare_generation: every check that can refuse the request. Writes nothing.
2. create_generation: saves the pending Generation and returns its ID.
3. run_generation: calls the Provider, stores the image and saves the outcome.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID, uuid4

from app.config import settings
from app.core.supabase import get_service_client
from app.core.vault import read_secret
from app.models.generation import GenerateRequest, LogoModeEnum, ProviderEnum
from app.services.error_mapping import classify_provider_error
from app.services.postprocess import resize_to_preset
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


class GenerationError(Exception):
    """A Generation that was refused or failed. The message is safe to show the User."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class BrandNotFoundError(GenerationError):
    """The Brand doesn't exist, or belongs to another User."""

    def __init__(self):
        super().__init__("BRAND_NOT_FOUND", "Brand not found")


class GenerationRefusedError(GenerationError):
    """The Brand isn't ready for this request. No Generation was created."""


class ProviderFailedError(GenerationError):
    """The Provider failed. The Generation is saved as failed."""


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

    @property
    def brand_has_logo(self) -> bool:
        return bool(self.brand.get("logo_path"))


def get_owned_brand(brand_id: UUID, user_id: str) -> dict:
    client = get_service_client()
    result = (
        client.table("brands")
        .select("*")
        .eq("id", str(brand_id))
        .eq("owner_user_id", user_id)
        .maybe_single()
        .execute()
    )
    if result is None or result.data is None:
        raise BrandNotFoundError
    return result.data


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
    """Save the Generation as pending and return its ID."""
    generation_id = uuid4()
    request = prepared.request
    brand_id = prepared.brand_id
    get_service_client().table("generations").insert(
        {
            "id": str(generation_id),
            "brand_id": str(brand_id),
            "status": "pending",
            **_request_columns(prepared),
        }
    ).execute()

    logger.info(
        "generate start generation_id=%s brand_id=%s provider=%s preset=%s logo_mode=%s",
        generation_id, brand_id, request.provider.value,
        request.platform_preset.value, request.logo_mode.value,
    )
    return generation_id


async def run_generation(generation_id: UUID, prepared: PreparedGeneration) -> dict:
    """Make and store the image, then return the succeeded Generation's row.

    On failure the Generation is saved as failed before the error is raised.
    """
    brand_id = prepared.brand_id
    try:
        row = await _make_image(generation_id, prepared)
    except ProviderError as exc:
        _mark_failed(generation_id, exc.code, exc.user_message)
        logger.info(
            "generate failed code=%s generation_id=%s brand_id=%s",
            exc.code, generation_id, brand_id,
        )
        raise ProviderFailedError(exc.code, exc.user_message) from exc
    except Exception as exc:
        logger.exception(
            "generate pipeline unexpected error generation_id=%s brand_id=%s",
            generation_id, brand_id,
        )
        _mark_failed(generation_id, "INTERNAL_ERROR", "Internal error")
        raise GenerationInternalError(
            "INTERNAL_ERROR", "Something went wrong. Please try again."
        ) from exc

    logger.info(
        "generate success generation_id=%s brand_id=%s",
        generation_id, brand_id,
    )
    return row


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
    client = get_service_client()
    client.table("generations").update({"status": "processing"}).eq(
        "id", str(generation_id)
    ).execute()

    full_prompt = compose_full_prompt(
        user_prompt=prepared.request.prompt,
        brand_context=prepared.brand_context,
        platform=prepared.platform,
        logo_mode=prepared.request.logo_mode.value,
        brand_has_logo=prepared.brand_has_logo,
    )
    api_key = read_secret(prepared.provider_key["vault_secret_id"])
    result = await _call_provider(prepared, full_prompt, api_key)

    image_bytes = resize_to_preset(result.image_bytes, prepared.platform.width, prepared.platform.height)
    bucket = client.storage.from_(settings.STORAGE_BUCKET)
    if _needs_watermark(prepared.request):
        image_bytes = apply_watermark(
            image_bytes, bucket.download(prepared.brand["logo_path"])
        )

    image_path = f"brands/{prepared.brand_id}/generations/{generation_id}.png"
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
    updated = (
        client.table("generations")
        .update(
            {
                "status": "succeeded",
                "image_path": image_path,
                "provider_request_id": provider_request_id,
                "completed_at": now_iso,
            }
        )
        .eq("id", str(generation_id))
        .execute()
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

    row = updated.data[0] if updated.data else None
    if row is None:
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


def _mark_failed(generation_id: UUID, code: str, message: str) -> None:
    client = get_service_client()
    now = datetime.now(UTC).isoformat()
    client.table("generations").update(
        {
            "status": "failed",
            "error_code": code,
            "error_message": (message or "")[:1000],
            "completed_at": now,
        }
    ).eq("id", str(generation_id)).execute()
