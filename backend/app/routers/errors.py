"""Error answers shared by the web endpoints."""

from uuid import UUID, uuid4

from fastapi import HTTPException

from app.services.brands import BrandNotFoundError, get_owned_brand


def error_response(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"error": {"code": code, "message": message, "request_id": str(uuid4())}},
    )


def get_brand_or_404(brand_id: UUID, user_id: str) -> dict:
    try:
        return get_owned_brand(brand_id, user_id)
    except BrandNotFoundError as exc:
        raise error_response(404, exc.code, exc.message) from exc
