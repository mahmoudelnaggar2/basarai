"""Brand logic shared by the web endpoints and the Agent tools."""

from urllib.parse import urlencode

from app.config import settings
from app.core.supabase import get_service_client
from app.models.brand import BrandListItem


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
