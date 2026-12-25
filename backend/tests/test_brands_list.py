"""Behaviour of GET /brands, seen from outside."""

import pytest

from app.config import settings
from app.core.auth import User, get_current_user
from app.main import app
from tests.conftest import OTHER_USER_ID, USER_ID


@pytest.fixture
def signed_in_as(monkeypatch):
    def sign_in(user_id):
        monkeypatch.setitem(
            app.dependency_overrides,
            get_current_user,
            lambda: User(id=user_id, email="user@example.com"),
        )

    return sign_in


def test_lists_only_the_users_brands_newest_first(client, supabase, signed_in_as):
    signed_in_as(USER_ID)

    response = client.get("/brands")

    assert response.status_code == 200
    assert response.json() == [
        {
            "id": "brand-new",
            "name": "New Brand",
            "logo_url": None,
            "kit_status": "not_started",
            "created_at": "2026-02-01T00:00:00Z",
        },
        {
            "id": "brand-old",
            "name": "Old Brand",
            "logo_url": (
                f"{settings.SUPABASE_URL}/storage/v1/object/public/brand-assets/"
                "brands/brand-old/logo.png?v=2026-03-01T00%3A00%3A00%2B00%3A00"
            ),
            "kit_status": "complete",
            "created_at": "2026-01-01T00:00:00Z",
        },
    ]


def test_another_user_sees_only_their_own(client, supabase, signed_in_as):
    signed_in_as(OTHER_USER_ID)

    assert [brand["id"] for brand in client.get("/brands").json()] == ["brand-other"]


def test_no_brands(client, supabase, signed_in_as):
    signed_in_as("nobody")

    response = client.get("/brands")

    assert (response.status_code, response.json()) == (200, [])
