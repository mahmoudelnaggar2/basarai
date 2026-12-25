"""Brand logic shared by the web endpoints and the Agent tools."""

from urllib.parse import urlencode
from uuid import UUID

from postgrest.exceptions import APIError

from app.config import settings
from app.core.supabase import get_service_client
from app.models.brand import BrandListItem, BrandResponse
from app.services.errors import ServiceError


class BrandNotFoundError(ServiceError):
    """The Brand doesn't exist, or belongs to another User."""

    def __init__(self):
        super().__init__("BRAND_NOT_FOUND", "Brand not found")


class DuplicateBrandNameError(ServiceError):
    """The User already has a Brand with this name, ignoring capitals."""

    def __init__(self):
        super().__init__("DUPLICATE_BRAND_NAME", "A brand with this name already exists")


def build_logo_url(logo_path: str | None, updated_at: str | None = None) -> str | None:
    if logo_path is None:
        return None
    logo_url = f"{settings.SUPABASE_URL}/storage/v1/object/public/{settings.STORAGE_BUCKET}/{logo_path}"
    if updated_at:
        return f"{logo_url}?{urlencode({'v': updated_at})}"
    return logo_url


def list_brands(user_id: str) -> list[BrandListItem]:
    """Every Brand the User owns, newest first."""
    client = get_service_client()
    result = (
        client.table("brands")
        .select("*")
        .eq("owner_user_id", user_id)
        .order("created_at", desc=True)
        .execute()
    )
    rows = result.data or []
    brand_ids = [row["id"] for row in rows]
    kit_statuses: dict[str, str] = {}
    if brand_ids:
        kit_result = (
            client.table("brand_kits")
            .select("brand_id, status")
            .in_("brand_id", brand_ids)
            .execute()
        )
        kit_statuses = {k["brand_id"]: k["status"] for k in kit_result.data or []}

    return [
        BrandListItem(
            id=row["id"],
            name=row["name"],
            logo_url=build_logo_url(row.get("logo_path"), row.get("updated_at")),
            kit_status=kit_statuses.get(row["id"], "not_started"),
            created_at=row["created_at"],
        )
        for row in rows
    ]


def get_owned_brand(brand_id: UUID, user_id: str) -> dict:
    """The Brand's row. Every use of a Brand must start here."""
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


def get_brand(brand_id: UUID, user_id: str) -> BrandResponse:
    return _with_kit_status(get_owned_brand(brand_id, user_id))


def create_brand(user_id: str, name: str) -> BrandResponse:
    """Create a Brand. The name must already have passed the BrandName rules."""
    query = get_service_client().table("brands").insert({"owner_user_id": user_id, "name": name})
    return _with_kit_status(_save_name(query))


def rename_brand(brand_id: UUID, user_id: str, name: str) -> BrandResponse:
    """Rename a Brand. The name must already have passed the BrandName rules."""
    brand = get_owned_brand(brand_id, user_id)
    if name != brand["name"]:
        query = get_service_client().table("brands").update({"name": name})
        brand = _save_name(query.eq("id", str(brand_id)))
    return _with_kit_status(brand)


def providers_with_active_key(brand_id: UUID) -> set[str]:
    """The Providers a Brand can use now. Reads nothing about the keys themselves."""
    result = (
        get_service_client()
        .table("provider_keys")
        .select("provider")
        .eq("brand_id", str(brand_id))
        .eq("is_active", True)
        .execute()
    )
    return {row["provider"] for row in result.data or []}


def _save_name(query) -> dict:
    try:
        return query.execute().data[0]
    except APIError as exc:
        if "uq_brands_owner_name_ci" in str(exc) or "duplicate key" in str(exc):
            raise DuplicateBrandNameError from exc
        raise


def _with_kit_status(row: dict) -> BrandResponse:
    result = (
        get_service_client()
        .table("brand_kits")
        .select("status")
        .eq("brand_id", row["id"])
        .maybe_single()
        .execute()
    )
    has_kit = result is not None and result.data is not None
    return BrandResponse(
        id=row["id"],
        name=row["name"],
        logo_url=build_logo_url(row.get("logo_path"), row.get("updated_at")),
        kit_status=result.data["status"] if has_kit else "not_started",
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
