import os

import pytest
from fastapi.testclient import TestClient

# Set required env vars before importing the app
os.environ.setdefault("SUPABASE_URL", "http://127.0.0.1:54321")
os.environ.setdefault("SUPABASE_SECRET_KEY", "test-secret-key")
os.environ.setdefault("CLERK_ISSUER", "https://clerk.example.com")
os.environ.setdefault(
    "CLERK_AUTHORIZED_PARTIES",
    "http://localhost:3000,http://localhost:3001",
)
# Not setdefault: the MCP tests need these exact values, whatever .env holds.
os.environ["CLERK_SECRET_KEY"] = "test-clerk-secret"
os.environ["MCP_SERVER_URL"] = "https://basar.example.com/mcp"

from app.core import supabase as supabase_module
from app.main import app
from tests.fake_supabase import FakeSupabase

USER_ID = "aaaaaaaa-0000-0000-0000-000000000001"
OTHER_USER_ID = "aaaaaaaa-0000-0000-0000-000000000002"
CLERK_USER_ID = "user_owner"
OTHER_CLERK_USER_ID = "user_other"


def _brand(brand_id, owner, name, created_at, logo_path=None):
    return {
        "id": brand_id,
        "owner_user_id": owner,
        "name": name,
        "logo_path": logo_path,
        "created_at": created_at,
        "updated_at": "2026-03-01T00:00:00+00:00",
    }


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def supabase(monkeypatch):
    """Two Users with Brands, behind the client every part of the app shares."""
    fake = FakeSupabase(
        profiles=[
            {"user_id": USER_ID, "clerk_user_id": CLERK_USER_ID},
            {"user_id": OTHER_USER_ID, "clerk_user_id": OTHER_CLERK_USER_ID},
        ],
        brands=[
            _brand(
                "brand-old", USER_ID, "Old Brand", "2026-01-01T00:00:00+00:00",
                logo_path="brands/brand-old/logo.png",
            ),
            _brand("brand-other", OTHER_USER_ID, "Other Brand", "2026-01-15T00:00:00+00:00"),
            _brand("brand-new", USER_ID, "New Brand", "2026-02-01T00:00:00+00:00"),
        ],
        brand_kits=[{"brand_id": "brand-old", "status": "complete"}],
    )
    monkeypatch.setattr(supabase_module, "create_client", lambda *args, **kwargs: fake)
    supabase_module.get_service_client.cache_clear()
    yield fake
    supabase_module.get_service_client.cache_clear()
