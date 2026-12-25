import functools
import os

import httpx
import pytest
from fastapi.testclient import TestClient
from google import genai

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
from app.core.auth import User, get_current_user
from app.main import app
from tests.fake_supabase import FakeSupabase

USER_ID = "aaaaaaaa-0000-0000-0000-000000000001"
OTHER_USER_ID = "aaaaaaaa-0000-0000-0000-000000000002"
CLERK_USER_ID = "user_owner"
OTHER_CLERK_USER_ID = "user_other"
OLD_BRAND_ID = "bbbbbbbb-0000-0000-0000-000000000001"
NEW_BRAND_ID = "bbbbbbbb-0000-0000-0000-000000000002"
OTHER_BRAND_ID = "bbbbbbbb-0000-0000-0000-000000000003"
MISSING_BRAND_ID = "bbbbbbbb-0000-0000-0000-00000000dead"


def _brand(brand_id, owner, name, created_at, logo_path=None):
    return {
        "id": brand_id,
        "owner_user_id": owner,
        "name": name,
        "logo_path": logo_path,
        "created_at": created_at,
        "updated_at": "2026-03-01T00:00:00+00:00",
    }


def _profile(user_id, clerk_user_id):
    return {
        "user_id": user_id,
        "clerk_user_id": clerk_user_id,
        "agent_access_enabled": True,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def signed_in_as(monkeypatch):
    def sign_in(user_id):
        monkeypatch.setitem(
            app.dependency_overrides,
            get_current_user,
            lambda: User(id=user_id, email="user@example.com"),
        )

    return sign_in


@pytest.fixture
def supabase(monkeypatch):
    """Two Users with Brands, behind the client every part of the app shares."""
    fake = FakeSupabase(
        profiles=[
            _profile(USER_ID, CLERK_USER_ID),
            _profile(OTHER_USER_ID, OTHER_CLERK_USER_ID),
        ],
        brands=[
            _brand(
                OLD_BRAND_ID, USER_ID, "Old Brand", "2026-01-01T00:00:00+00:00",
                logo_path=f"brands/{OLD_BRAND_ID}/logo.png",
            ),
            _brand(OTHER_BRAND_ID, OTHER_USER_ID, "Other Brand", "2026-01-15T00:00:00+00:00"),
            _brand(NEW_BRAND_ID, USER_ID, "New Brand", "2026-02-01T00:00:00+00:00"),
        ],
        brand_kits=[
            {
                "brand_id": OLD_BRAND_ID,
                "tagline": "Old but gold",
                "tone": "friendly",
                "audience": "Tea lovers",
                "colors": ["#112233"],
                "avoid_words": "cheap",
                "summary": (
                    "Brand: Old Brand\nTagline: Old but gold\nTone: friendly\n"
                    "Audience: Tea lovers\nColors: #112233\nAvoid: cheap"
                ),
                "status": "complete",
                "completed_at": "2026-01-02T00:00:00+00:00",
                "updated_at": "2026-01-03T00:00:00+00:00",
            }
        ],
        provider_keys=[],
        generations=[],
        agent_generation_usage=[],
    )
    monkeypatch.setattr(supabase_module, "create_client", lambda *args, **kwargs: fake)
    supabase_module.get_service_client.cache_clear()
    yield fake
    supabase_module.get_service_client.cache_clear()


@pytest.fixture
def clerk(monkeypatch):
    from tests.mcp_client import FakeClerk

    fake = FakeClerk()
    transport = httpx.MockTransport(fake.handle)
    monkeypatch.setattr(
        httpx, "AsyncClient", functools.partial(httpx.AsyncClient, transport=transport)
    )
    return fake


@pytest.fixture
def agent(clerk, supabase):
    """The app as Next.js reaches it: started up, on the internal address."""
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        yield client


@pytest.fixture
def web(agent, signed_in_as):
    """The web app, signed in as the User who connected the Agent."""
    signed_in_as(USER_ID)
    return agent


@pytest.fixture
def providers(clerk, supabase, monkeypatch):
    """Both Providers, with an active key for each on the Old Brand."""
    from tests.generation_client import LOGO_PATH, HeldProviders, provider_key
    from tests.test_generate_endpoint import png

    fake = HeldProviders(supabase)

    async def handle(request):
        if request.url.host == "api.clerk.com":
            return clerk.handle(request)
        return await fake.handle_openai(request)

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(handle)),
    )
    monkeypatch.setattr(genai, "Client", fake.gemini_client)
    supabase.tables["provider_keys"] = [provider_key("openai"), provider_key("gemini")]
    supabase.vault = {"vault-openai": "openai-test-secret", "vault-gemini": "gemini-test-secret"}
    supabase.files[LOGO_PATH] = png((40, 40), (0, 0, 255))
    yield fake
    fake.answer.set()
