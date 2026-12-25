import asyncio
import logging
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from storage3.exceptions import StorageException

from app.config import settings
from app.core.auth import User, get_current_user
from app.core.supabase import get_service_client
from app.models.generation import (
    GenerateRequest,
    GenerationDetailResponse,
    GenerationHistoryItem,
    GenerationHistoryPage,
    GenerationHistoryStatusEnum,
    GenerationResponse,
    ProviderEnum,
)
from app.routers.errors import error_response as _error_response
from app.routers.errors import get_brand_or_404 as _get_brand_or_404
from app.services.brands import BrandNotFoundError
from app.services.errors import ServiceError
from app.services.generation import build_image_url as _build_public_image_url
from app.services.generation import (
    GenerationInternalError,
    GenerationRefusedError,
    ProviderFailedError,
    create_generation,
    prepare_generation,
    run_generation,
)
from app.services.history import PAGE_SIZE, InvalidCursorError, list_history
from app.services.presets import build_download_filename

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/brands/{brand_id}", tags=["generations"])


_STATUS_FOR_ERROR: dict[type[ServiceError], int] = {
    BrandNotFoundError: 404,
    GenerationRefusedError: 400,
    ProviderFailedError: 502,
    GenerationInternalError: 500,
}


def _to_http_error(error: ServiceError) -> HTTPException:
    return _error_response(_STATUS_FOR_ERROR[type(error)], error.code, error.message)


def _derive_download_filename(image_url: str | None, row: dict, brand_name: str) -> str | None:
    if not image_url or not row.get("completed_at"):
        return None
    completed_at = row["completed_at"]
    if isinstance(completed_at, str):
        completed_at = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
    return build_download_filename(
        brand_name=brand_name,
        preset_identifier=row["platform_preset"],
        completed_at=completed_at,
    )


def _build_response(row: dict, brand_name: str) -> GenerationResponse:
    image_url = _build_public_image_url(row.get("image_path"))
    return GenerationResponse(
        id=row["id"],
        prompt=row["prompt"],
        provider=row["provider"],
        model=row["model"],
        platform_preset=row["platform_preset"],
        width=row["width"],
        height=row["height"],
        logo_mode=row["logo_mode"],
        status=row["status"],
        image_url=image_url,
        download_filename=_derive_download_filename(image_url, row, brand_name),
        error_code=row.get("error_code"),
        error_message=row.get("error_message"),
        created_at=row["created_at"],
        completed_at=row.get("completed_at"),
    )


PROMPT_EXCERPT_LENGTH = 120


def _build_prompt_excerpt(prompt: str) -> str:
    if len(prompt) <= PROMPT_EXCERPT_LENGTH:
        return prompt
    return prompt[: PROMPT_EXCERPT_LENGTH - 1].rstrip() + "…"


def _is_already_missing_storage_error(exc: Exception) -> bool:
    status_code = str(getattr(exc, "status", ""))
    error_code = str(getattr(exc, "code", "")).lower()
    message = str(getattr(exc, "message", str(exc))).lower()
    return (
        status_code == "404"
        or error_code in {"not_found", "notfound", "object_not_found", "objectnotfound"}
        or "not found" in message
        or "does not exist" in message
    )


def _origin(row: dict) -> str:
    # Missing only before the migration that adds it, when all were made on the web.
    return row.get("origin", "web")


def _build_history_item(row: dict) -> GenerationHistoryItem:
    image_url = _build_public_image_url(row.get("image_path"))
    error_message = row.get("error_message") if row.get("status") == "failed" else None
    return GenerationHistoryItem(
        id=row["id"],
        prompt_excerpt=_build_prompt_excerpt(row["prompt"]),
        provider=row["provider"],
        model=row["model"],
        platform_preset=row["platform_preset"],
        width=row["width"],
        height=row["height"],
        logo_mode=row["logo_mode"],
        status=row["status"],
        image_url=image_url,
        error_message=error_message,
        created_at=row["created_at"],
        completed_at=row.get("completed_at"),
        origin=_origin(row),
    )


def _build_detail_response(row: dict, brand_name: str) -> GenerationDetailResponse:
    image_url = _build_public_image_url(row.get("image_path"))
    return GenerationDetailResponse(
        id=row["id"],
        prompt=row["prompt"],
        provider=row["provider"],
        model=row["model"],
        platform_preset=row["platform_preset"],
        width=row["width"],
        height=row["height"],
        logo_mode=row["logo_mode"],
        status=row["status"],
        provider_request_id=row.get("provider_request_id"),
        image_url=image_url,
        download_filename=_derive_download_filename(image_url, row, brand_name),
        error_code=row.get("error_code"),
        error_message=row.get("error_message"),
        created_at=row["created_at"],
        completed_at=row.get("completed_at"),
        origin=_origin(row),
    )


@router.post("/generate", response_model=GenerationResponse)
async def generate_image(
    brand_id: UUID,
    body: GenerateRequest,
    current_user: User = Depends(get_current_user),
) -> GenerationResponse:
    try:
        prepared = await asyncio.to_thread(prepare_generation, brand_id, current_user.id, body)
        generation_id = await asyncio.to_thread(create_generation, prepared)
        row = await run_generation(generation_id, prepared)
    except ServiceError as exc:
        raise _to_http_error(exc) from exc
    return _build_response(row, prepared.brand["name"])


_VALID_HISTORY_STATUSES = {s.value for s in GenerationHistoryStatusEnum}
_VALID_HISTORY_PROVIDERS = {p.value for p in ProviderEnum}


@router.get("/generations", response_model=GenerationHistoryPage)
async def list_generation_history(
    brand_id: UUID,
    current_user: User = Depends(get_current_user),
    provider: str | None = Query(None),
    status: str | None = Query(None),
    cursor: str | None = Query(None),
) -> GenerationHistoryPage:
    # Before the filters, so an unknown Brand is always "not found".
    await asyncio.to_thread(_get_brand_or_404, brand_id, current_user.id)

    if provider is not None and provider not in _VALID_HISTORY_PROVIDERS:
        raise _error_response(400, "VALIDATION_ERROR", f"Invalid provider filter: {provider}")
    if status is not None and status not in _VALID_HISTORY_STATUSES:
        raise _error_response(400, "VALIDATION_ERROR", f"Invalid status filter: {status}")

    try:
        rows, next_cursor = await asyncio.to_thread(
            list_history,
            brand_id,
            current_user.id,
            ProviderEnum(provider) if provider else None,
            GenerationHistoryStatusEnum(status) if status else None,
            cursor,
        )
    except BrandNotFoundError as exc:
        raise _to_http_error(exc) from exc
    except InvalidCursorError as exc:
        raise _error_response(400, "VALIDATION_ERROR", exc.message) from exc

    return GenerationHistoryPage(
        items=[_build_history_item(row) for row in rows],
        next_cursor=next_cursor,
        page_size=PAGE_SIZE,
    )


@router.get("/generations/{generation_id}", response_model=GenerationDetailResponse)
async def get_generation_detail(
    brand_id: UUID,
    generation_id: UUID,
    current_user: User = Depends(get_current_user),
) -> GenerationDetailResponse:
    brand = _get_brand_or_404(brand_id, current_user.id)

    client = get_service_client()
    row = _find_generation_or_404(client, brand_id, generation_id)

    # History exposes only terminal generations. A non-terminal row (pending/
    # processing — e.g. an in-flight run or one left stuck by a crash) would fail
    # GenerationDetailResponse's status enum, so treat it as not-found here.
    if row["status"] not in ("succeeded", "failed"):
        raise _error_response(404, "GENERATION_NOT_FOUND", "Generation not found")

    logger.info(
        "history detail brand_id=%s generation_id=%s status=%s",
        brand_id, generation_id, row.get("status"),
    )
    return _build_detail_response(row, brand["name"])


def _find_generation_or_404(client, brand_id: UUID, generation_id: UUID) -> dict:
    result = (
        client.table("generations")
        .select("*")
        .eq("id", str(generation_id))
        .eq("brand_id", str(brand_id))
        .maybe_single()
        .execute()
    )
    if result is None or result.data is None:
        raise _error_response(404, "GENERATION_NOT_FOUND", "Generation not found")
    return result.data


@router.delete("/generations/{generation_id}", status_code=204)
async def delete_generation(
    brand_id: UUID,
    generation_id: UUID,
    current_user: User = Depends(get_current_user),
) -> None:
    _get_brand_or_404(brand_id, current_user.id)

    client = get_service_client()
    row = _find_generation_or_404(client, brand_id, generation_id)

    image_path = row.get("image_path")
    if image_path:
        try:
            client.storage.from_(settings.STORAGE_BUCKET).remove([image_path])
        except StorageException as exc:
            if _is_already_missing_storage_error(exc):
                pass
            else:
                logger.warning(
                    "storage delete failed brand_id=%s generation_id=%s path=%s error=%s",
                    brand_id, generation_id, image_path, exc,
                )
                raise _error_response(
                    502, "STORAGE_DELETE_FAILED",
                    "Failed to delete stored image. Please try again.",
                )

    # Storage is removed first (above) so a "deleted" image is never left publicly
    # reachable. If the DB delete fails after that, surface a clean retryable error:
    # the row briefly points at a now-missing object, and a retry heals it (the
    # storage remove tolerates an already-missing object via _is_already_missing_storage_error).
    try:
        client.table("generations").delete().eq("id", str(generation_id)).eq(
            "brand_id", str(brand_id)
        ).execute()
    except Exception as exc:
        logger.error(
            "db delete failed after storage removal brand_id=%s generation_id=%s path=%s error=%s",
            brand_id, generation_id, image_path, exc,
        )
        raise _error_response(
            502, "DELETE_FAILED",
            "Failed to delete the generation. Please try again.",
        )

    logger.info(
        "generation deleted brand_id=%s generation_id=%s",
        brand_id, generation_id,
    )
