from uuid import UUID

from fastapi import APIRouter, Depends

from app.core.auth import User, get_current_user
from app.models.kit import KitResponse, UpsertKitRequest
from app.routers.errors import error_response
from app.services import kits
from app.services.brands import BrandNotFoundError

router = APIRouter(prefix="/brands/{brand_id}/kit", tags=["brand-kit"])


@router.get("", response_model=KitResponse)
async def get_kit(brand_id: UUID, current_user: User = Depends(get_current_user)):
    try:
        return kits.get_kit(brand_id, current_user.id)
    except BrandNotFoundError as exc:
        raise error_response(404, exc.code, exc.message) from exc


@router.put("", response_model=KitResponse)
async def upsert_kit(
    brand_id: UUID,
    body: UpsertKitRequest,
    current_user: User = Depends(get_current_user),
):
    try:
        return kits.replace_answers(brand_id, current_user.id, body.answers)
    except BrandNotFoundError as exc:
        raise error_response(404, exc.code, exc.message) from exc
