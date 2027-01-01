"""Brand Kit logic shared by the web endpoints and the Agent tools."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from postgrest.exceptions import APIError

from app.core.supabase import get_service_client
from app.models.kit import KitAnswers, KitResponse, KitStatusEnum
from app.services.brands import get_owned_brand
from app.services.errors import ServiceError
from app.services.kit_summary import derive_status, derive_summary

CHANGE_ATTEMPTS = 5


class KitBusyError(ServiceError):
    """Other changes kept getting in first. Nothing was saved."""

    def __init__(self):
        super().__init__(
            "KIT_BUSY", "This Brand Kit is being changed somewhere else, so nothing was done"
        )


def get_kit(brand_id: UUID, user_id: str) -> KitResponse:
    brand = get_owned_brand(brand_id, user_id)
    return _to_response(brand, _read_row(brand_id))


def replace_answers(brand_id: UUID, user_id: str, answers: KitAnswers) -> KitResponse:
    """Save the whole Brand Kit, whatever was there before. The last save wins."""
    brand = get_owned_brand(brand_id, user_id)
    values = _kit_values(brand, answers, _read_row(brand_id))
    result = (
        get_service_client()
        .table("brand_kits")
        .upsert({"brand_id": str(brand_id), **values}, on_conflict="brand_id")
        .execute()
    )
    return _to_response(brand, result.data[0] if result.data else None)


def change_answers(brand_id: UUID, user_id: str, changes: dict[str, Any]) -> KitResponse:
    """Change only the given answers, which must already have passed KitAnswers' rules.

    The status and summary depend on every answer, so a change is saved only if
    the Brand Kit is still the one it was worked out from. Otherwise it starts
    again from the newer one, and simultaneous changes all survive.
    """
    brand = get_owned_brand(brand_id, user_id)
    for _ in range(CHANGE_ATTEMPTS):
        row = _read_row(brand_id)
        current = _answers(row)
        answers = current.model_copy(update=changes)
        if answers == current:
            return _to_response(brand, row)
        saved = _save_if_unchanged(brand_id, _kit_values(brand, answers, row), row)
        if saved is not None:
            return _to_response(brand, saved)
    raise KitBusyError


def _read_row(brand_id: UUID) -> dict | None:
    result = (
        get_service_client()
        .table("brand_kits")
        .select("*")
        .eq("brand_id", str(brand_id))
        .maybe_single()
        .execute()
    )
    return result.data if result is not None else None


def _save_if_unchanged(brand_id: UUID, values: dict, row: dict | None) -> dict | None:
    """Save over `row`, or return None if the Brand Kit is no longer that row."""
    table = get_service_client().table("brand_kits")
    if row is None:
        try:
            return table.insert({"brand_id": str(brand_id), **values}).execute().data[0]
        except APIError as exc:
            if "duplicate key" in str(exc):
                return None
            raise
    # The database sets updated_at on every write.
    result = (
        table.update(values)
        .eq("brand_id", str(brand_id))
        .eq("updated_at", row["updated_at"])
        .execute()
    )
    return result.data[0] if result.data else None


def _kit_values(brand: dict, answers: KitAnswers, existing: dict | None) -> dict:
    """The columns to save: the answers, and what is worked out from them."""
    values = answers.model_dump(mode="json")
    status = derive_status(**values)
    completed_at = None
    if status == KitStatusEnum.complete:
        was_complete = existing and existing.get("status") == KitStatusEnum.complete.value
        completed_at = (was_complete and existing.get("completed_at")) or datetime.now(
            UTC
        ).isoformat()
    return {
        **values,
        "summary": derive_summary(brand_name=brand["name"], **values),
        "status": status.value,
        "completed_at": completed_at,
    }


def _answers(row: dict | None) -> KitAnswers:
    if row is None:
        return KitAnswers()
    return KitAnswers(
        tagline=row.get("tagline"),
        tone=row.get("tone"),
        audience=row.get("audience"),
        colors=row.get("colors") or [],
        avoid_words=row.get("avoid_words"),
    )


def _to_response(brand: dict, row: dict | None) -> KitResponse:
    saved = row or {}
    return KitResponse(
        brand_id=brand["id"],
        brand_name=brand["name"],
        answers=_answers(row),
        summary=saved.get("summary"),
        status=saved.get("status", KitStatusEnum.not_started),
        completed_at=saved.get("completed_at"),
        updated_at=saved.get("updated_at"),
    )
