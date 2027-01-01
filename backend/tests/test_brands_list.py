"""Behaviour of GET /brands, seen from outside."""

from app.config import settings
from tests.conftest import (
    NEW_BRAND_ID,
    OLD_BRAND_ID,
    OTHER_BRAND_ID,
    OTHER_USER_ID,
    USER_ID,
)


def test_lists_only_the_users_brands_newest_first(client, supabase, signed_in_as):
    signed_in_as(USER_ID)

    response = client.get("/brands")

    assert response.status_code == 200
    assert response.json() == [
        {
            "id": NEW_BRAND_ID,
            "name": "New Brand",
            "logo_url": None,
            "kit_status": "not_started",
            "created_at": "2026-02-01T00:00:00Z",
        },
        {
            "id": OLD_BRAND_ID,
            "name": "Old Brand",
            "logo_url": (
                f"{settings.SUPABASE_URL}/storage/v1/object/public/brand-assets/"
                f"brands/{OLD_BRAND_ID}/logo.png?v=2026-03-01T00%3A00%3A00%2B00%3A00"
            ),
            "kit_status": "complete",
            "created_at": "2026-01-01T00:00:00Z",
        },
    ]


def test_another_user_sees_only_their_own(client, supabase, signed_in_as):
    signed_in_as(OTHER_USER_ID)

    assert [brand["id"] for brand in client.get("/brands").json()] == [OTHER_BRAND_ID]


def test_no_brands(client, supabase, signed_in_as):
    signed_in_as("nobody")

    response = client.get("/brands")

    assert (response.status_code, response.json()) == (200, [])
