"""A Brand's finished Generations, newest first, for the web and Agents."""

import base64
import json
import logging
from binascii import Error as BinasciiError
from datetime import datetime
from uuid import UUID

from app.core.supabase import get_service_client
from app.models.generation import GenerationHistoryStatusEnum, ProviderEnum
from app.services.brands import get_owned_brand
from app.services.errors import ServiceError
from app.services.generation import mark_interrupted

logger = logging.getLogger(__name__)

PAGE_SIZE = 24


class InvalidCursorError(ServiceError):
    def __init__(self):
        super().__init__("INVALID_CURSOR", "Invalid cursor")


def list_history(
    brand_id: UUID,
    user_id: str,
    provider: ProviderEnum | None = None,
    status: GenerationHistoryStatusEnum | None = None,
    cursor: str | None = None,
) -> tuple[list[dict], str | None]:
    """One page of rows, and the cursor for the next page if there is one."""
    get_owned_brand(brand_id, user_id)
    after = decode_cursor(cursor) if cursor else None
    mark_interrupted("brand_id", brand_id)

    query = (
        get_service_client()
        .table("generations")
        .select("*")
        .eq("brand_id", str(brand_id))
        .in_("status", [finished.value for finished in GenerationHistoryStatusEnum])
    )
    if provider:
        query = query.eq("provider", provider.value)
    if status:
        query = query.eq("status", status.value)
    if after:
        created_at, generation_id = after
        query = query.or_(
            f"created_at.lt.{created_at},"
            f"and(created_at.eq.{created_at},id.lt.{generation_id})"
        )
    # One more than a page, to know whether there is a next one.
    rows = (
        query.order("created_at", desc=True).order("id", desc=True).limit(PAGE_SIZE + 1)
        .execute()
        .data
    ) or []

    has_next = len(rows) > PAGE_SIZE
    rows = rows[:PAGE_SIZE]
    logger.info(
        "history list brand_id=%s provider=%s status=%s cursor=%s returned=%d has_next=%s",
        brand_id, provider and provider.value, status and status.value, bool(cursor),
        len(rows), has_next,
    )
    return rows, encode_cursor(rows[-1]["created_at"], rows[-1]["id"]) if has_next else None


def encode_cursor(created_at: str, row_id: str) -> str:
    payload = json.dumps({"c": created_at, "i": row_id}, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode()


def decode_cursor(cursor: str) -> tuple[str, str]:
    """The creation time and ID in a cursor, checked, since they go into a filter."""
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        created_at = datetime.fromisoformat(payload["c"].replace("Z", "+00:00"))
        return created_at.isoformat(), str(UUID(payload["i"]))
    except (BinasciiError, ValueError, TypeError, KeyError, AttributeError):
        raise InvalidCursorError from None
