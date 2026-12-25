"""Behaviour of the web's Brand endpoints, and of ownership on every Brand route."""

from uuid import UUID

import pytest

from app.config import settings
from tests.conftest import (
    MISSING_BRAND_ID,
    NEW_BRAND_ID,
    OLD_BRAND_ID,
    OTHER_BRAND_ID,
    OTHER_USER_ID,
    USER_ID,
)

SOME_ID = "cccccccc-0000-0000-0000-000000000001"

OLD_BRAND = {
    "id": OLD_BRAND_ID,
    "name": "Old Brand",
    "logo_url": (
        f"{settings.SUPABASE_URL}/storage/v1/object/public/brand-assets/"
        f"brands/{OLD_BRAND_ID}/logo.png?v=2026-03-01T00%3A00%3A00%2B00%3A00"
    ),
    "kit_status": "complete",
    "created_at": "2026-01-01T00:00:00Z",
    "updated_at": "2026-03-01T00:00:00Z",
}


@pytest.fixture(autouse=True)
def signed_in(signed_in_as, supabase):
    signed_in_as(USER_ID)


def assert_error(response, status, code, message):
    assert response.status_code == status
    error = response.json()["error"]
    assert UUID(error.pop("request_id"))
    assert error == {"code": code, "message": message}


def brand_names(supabase, owner=USER_ID):
    return [b["name"] for b in supabase.tables["brands"] if b["owner_user_id"] == owner]


# --- Get ---------------------------------------------------------------------


def test_get_a_brand(client):
    response = client.get(f"/brands/{OLD_BRAND_ID}")

    assert (response.status_code, response.json()) == (200, OLD_BRAND)


def test_a_brand_without_logo_or_kit(client):
    brand = client.get(f"/brands/{NEW_BRAND_ID}").json()

    assert (brand["logo_url"], brand["kit_status"]) == (None, "not_started")


# --- Create ------------------------------------------------------------------


def test_create_a_brand(client, supabase):
    response = client.post("/brands", json={"name": "  Fresh Brand "})

    assert response.status_code == 201
    row = supabase.tables["brands"][-1]
    assert (row["owner_user_id"], row["name"]) == (USER_ID, "Fresh Brand")
    brand = response.json()
    assert set(brand) == set(OLD_BRAND)
    assert (brand["id"], brand["name"]) == (row["id"], "Fresh Brand")
    assert (brand["logo_url"], brand["kit_status"]) == (None, "not_started")


@pytest.mark.parametrize("name", ["Old Brand", " old brand "])
def test_create_with_a_name_in_use(client, supabase, name):
    response = client.post("/brands", json={"name": name})

    assert_error(
        response, 409, "DUPLICATE_BRAND_NAME", "A brand with this name already exists"
    )
    assert brand_names(supabase) == ["Old Brand", "New Brand"]


def test_another_users_brand_name_is_free(client):
    assert client.post("/brands", json={"name": "Other Brand"}).status_code == 201


INVALID_NAMES = ["", " a ", "x" * 121]


@pytest.mark.parametrize("name", INVALID_NAMES)
def test_create_with_an_invalid_name(client, supabase, name):
    response = client.post("/brands", json={"name": name})

    assert_error(
        response,
        400,
        "VALIDATION_ERROR",
        "Value error, Brand name must be between 2 and 120 characters",
    )
    assert supabase.writes == []


@pytest.mark.parametrize("name", ["ab", "x" * 120])
def test_the_shortest_and_longest_names(client, name):
    assert client.post("/brands", json={"name": name}).json()["name"] == name


# --- Rename ------------------------------------------------------------------


def test_rename_a_brand(client, supabase):
    response = client.patch(f"/brands/{OLD_BRAND_ID}", json={"name": " Better Brand "})

    assert response.status_code == 200
    brand = response.json()
    assert (brand["id"], brand["name"]) == (OLD_BRAND_ID, "Better Brand")
    assert brand["kit_status"] == "complete"
    assert brand["updated_at"] > OLD_BRAND["updated_at"]
    assert brand_names(supabase) == ["Better Brand", "New Brand"]
    assert brand_names(supabase, OTHER_USER_ID) == ["Other Brand"]


def test_rename_to_the_same_name_writes_nothing(client, supabase):
    response = client.patch(f"/brands/{OLD_BRAND_ID}", json={"name": "Old Brand "})

    assert (response.status_code, response.json()) == (200, OLD_BRAND)
    assert supabase.writes == []


def test_rename_can_change_only_the_capitals(client):
    response = client.patch(f"/brands/{OLD_BRAND_ID}", json={"name": "OLD brand"})

    assert response.json()["name"] == "OLD brand"


def test_rename_to_a_name_in_use(client, supabase):
    response = client.patch(f"/brands/{OLD_BRAND_ID}", json={"name": "new brand"})

    assert_error(
        response, 409, "DUPLICATE_BRAND_NAME", "A brand with this name already exists"
    )
    assert brand_names(supabase) == ["Old Brand", "New Brand"]


@pytest.mark.parametrize("name", INVALID_NAMES)
def test_rename_to_an_invalid_name(client, supabase, name):
    response = client.patch(f"/brands/{OLD_BRAND_ID}", json={"name": name})

    assert response.status_code == 400
    assert supabase.writes == []


# --- Provider Keys ------------------------------------------------------------


def test_add_a_provider_key(client, supabase, monkeypatch):
    async def valid(provider, key):
        return True, None

    monkeypatch.setattr("app.routers.keys.validate_provider_key", valid)

    response = client.post(
        f"/brands/{NEW_BRAND_ID}/keys", json={"provider": "openai", "key": "test-key-1234"}
    )

    assert response.status_code == 201
    key = response.json()
    assert (key["provider"], key["key_hint"], key["is_active"]) == ("openai", "1234", True)
    [row] = supabase.tables["provider_keys"]
    assert supabase.vault == {row["vault_secret_id"]: "test-key-1234"}


# --- Ownership ---------------------------------------------------------------

GENERATE = {
    "prompt": "A red bike",
    "provider": "openai",
    "platform_preset": "instagram_post",
}


@pytest.mark.parametrize("brand_id", [OTHER_BRAND_ID, MISSING_BRAND_ID])
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "", {}),
        ("PATCH", "", {"json": {"name": "Taken Over"}}),
        ("DELETE", "", {"json": {"confirm_name": "Other Brand"}}),
        ("POST", "/logo", {"files": {"file": ("logo.png", b"png", "image/png")}}),
        ("DELETE", "/logo", {}),
        ("GET", "/kit", {}),
        ("PUT", "/kit", {"json": {"answers": {"tagline": "Mine now"}}}),
        ("GET", "/keys", {}),
        ("POST", "/keys", {"json": {"provider": "openai", "key": "test-key"}}),
        ("POST", f"/keys/{SOME_ID}/validate", {}),
        ("PATCH", f"/keys/{SOME_ID}/activate", {}),
        ("DELETE", f"/keys/{SOME_ID}", {}),
        ("POST", "/generate", {"json": GENERATE}),
        ("GET", "/generations", {}),
        ("GET", f"/generations/{SOME_ID}", {}),
        ("DELETE", f"/generations/{SOME_ID}", {}),
    ],
)
def test_someone_elses_brand_looks_exactly_like_a_missing_one(
    client, supabase, method, path, body, brand_id
):
    response = client.request(method, f"/brands/{brand_id}{path}", **body)

    assert_error(response, 404, "BRAND_NOT_FOUND", "Brand not found")
    assert supabase.queries == [("select", "brands")]
