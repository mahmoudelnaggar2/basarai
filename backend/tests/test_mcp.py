"""The /mcp address, as an Agent sees it.

Real MCP requests go through the FastAPI app. Only Clerk's token check (at the
HTTP level) and Supabase are faked.
"""

import functools
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.core.auth as auth_module
from app.config import Settings, settings
from app.core.auth import User, get_current_user
from app.main import app
from tests.conftest import (
    CLERK_USER_ID,
    MISSING_BRAND_ID,
    NEW_BRAND_ID,
    OLD_BRAND_ID,
    OTHER_BRAND_ID,
    OTHER_CLERK_USER_ID,
    USER_ID,
)

MCP_URL = "https://basar.example.com/mcp"
METADATA_PATH = "/.well-known/oauth-protected-resource/mcp"
METADATA_URL = f"https://basar.example.com{METADATA_PATH}"
TOKEN = "oat_owner-token-value"
OTHER_TOKEN = "oat_other-token-value"

# Pinned on purpose: a new tool must be added here deliberately, so a delete,
# Provider Key or admin tool can't slip in unnoticed.
EXPECTED_TOOLS = [
    "list_brands",
    "get_brand",
    "create_brand",
    "rename_brand",
    "get_brand_kit",
    "update_brand_kit",
]


def clerk_token(subject=CLERK_USER_ID, **overrides):
    """What Clerk's Backend API returns for a valid opaque OAuth access token."""
    now = int(time.time())
    return {
        "object": "clerk_idp_oauth_access_token",
        "id": "oat_0ef5a7a33d87ed87ee7954c845d80450",
        "client_id": "https://claude.example.com/client.json",
        "subject": subject,
        "scopes": ["profile"],
        "aud": [MCP_URL],
        "revoked": False,
        "revocation_reason": None,
        "expired": False,
        "expiration": now + 3600,
        "created_at": now,
        "updated_at": now,
        **overrides,
    }


class FakeClerk:
    def __init__(self):
        self.requests = []
        self.tokens = {
            TOKEN: clerk_token(),
            OTHER_TOKEN: clerk_token(subject=OTHER_CLERK_USER_ID),
        }
        self.failure = None

    def handle(self, request):
        self.requests.append(request)
        assert request.method == "POST"
        assert str(request.url) == (
            "https://api.clerk.com/v1/oauth_applications/access_tokens/verify"
        )
        assert request.headers["authorization"] == "Bearer test-clerk-secret"
        if isinstance(self.failure, Exception):
            raise self.failure
        if self.failure is not None:
            return self.failure
        token = self.tokens.get(json.loads(request.content)["access_token"])
        if token is None:
            return httpx.Response(404, json={"errors": [{"code": "resource_not_found"}]})
        return httpx.Response(200, json=token)


@pytest.fixture
def clerk(monkeypatch):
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


def send(client, method, params=None, token=TOKEN, headers=None):
    return client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers={
            "Accept": "application/json, text/event-stream",
            **({"Authorization": f"Bearer {token}"} if token is not None else {}),
            **(headers or {}),
        },
    )


def call_tool(client, name, arguments=None, token=TOKEN):
    response = send(client, "tools/call", {"name": name, "arguments": arguments or {}}, token)
    assert response.status_code == 200, response.text
    return response.json()["result"]


def tool_error(result):
    """The text the Agent reads after a refused call."""
    assert result["isError"]
    [content] = result["content"]
    assert "structuredContent" not in result
    return content["text"].removeprefix("Error executing tool ").partition(": ")[2]


def published_tool(client, name):
    tools = send(client, "tools/list").json()["result"]["tools"]
    return next(tool for tool in tools if tool["name"] == name)


def assert_sign_in_required(response):
    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert challenge.startswith("Bearer ")
    assert f'resource_metadata="{METADATA_URL}"' in challenge


# --- The server --------------------------------------------------------------


def test_an_agent_can_initialize(agent):
    response = send(
        agent,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test-agent", "version": "1"},
        },
    )

    assert response.status_code == 200
    assert response.json()["result"]["serverInfo"]["name"] == "basar"
    # Stateless: nothing ties the Agent to this process.
    assert "mcp-session-id" not in response.headers


def test_the_exact_list_of_tools(agent):
    tools = send(agent, "tools/list").json()["result"]["tools"]

    assert [tool["name"] for tool in tools] == EXPECTED_TOOLS


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("list_brands", {"readOnlyHint": True, "openWorldHint": False}),
        ("get_brand", {"readOnlyHint": True, "openWorldHint": False}),
        (
            "create_brand",
            {
                "readOnlyHint": False,
                "destructiveHint": False,
                "idempotentHint": False,
                "openWorldHint": False,
            },
        ),
        (
            # It replaces the old name, which MCP counts as destructive.
            "rename_brand",
            {
                "readOnlyHint": False,
                "destructiveHint": True,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        ),
        ("get_brand_kit", {"readOnlyHint": True, "openWorldHint": False}),
        (
            "update_brand_kit",
            {
                "readOnlyHint": False,
                "destructiveHint": True,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        ),
    ],
)
def test_tools_say_what_they_can_change(agent, name, expected):
    assert published_tool(agent, name)["annotations"] == expected


def test_the_app_can_start_more_than_once(clerk, supabase):
    for _ in range(2):
        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            assert send(client, "tools/list").status_code == 200


@pytest.mark.parametrize(
    ("header", "value", "status"),
    [("Host", "evil.example.com", 421), ("Origin", "https://evil.example.com", 403)],
)
def test_foreign_hosts_and_origins_are_refused(agent, header, value, status):
    assert send(agent, "tools/list", headers={header: value}).status_code == status


def test_the_public_host_is_accepted(agent):
    response = send(agent, "tools/list", headers={"Host": "basar.example.com"})

    assert response.status_code == 200


# --- List Brands -------------------------------------------------------------


def test_list_brands_returns_what_the_web_returns(agent, monkeypatch):
    monkeypatch.setitem(
        app.dependency_overrides,
        get_current_user,
        lambda: User(id=USER_ID, email="user@example.com"),
    )
    web = agent.get("/brands").json()

    result = call_tool(agent, "list_brands")

    assert not result["isError"]
    assert [brand["name"] for brand in web] == ["New Brand", "Old Brand"]
    assert result["structuredContent"] == {"brands": web}


def test_each_user_gets_only_their_own_brands(agent):
    result = call_tool(agent, "list_brands", token=OTHER_TOKEN)

    names = [brand["name"] for brand in result["structuredContent"]["brands"]]
    assert names == ["Other Brand"]


def test_an_agent_cannot_choose_whose_brands_to_list(agent):
    tool = published_tool(agent, "list_brands")

    assert tool["inputSchema"].get("properties", {}) == {}


def test_a_user_who_never_opened_basar_has_no_brands(agent, clerk, supabase):
    """Handled like a first web sign-in: they get their own empty profile."""
    clerk.tokens["oat_new"] = clerk_token(subject="user_new")

    result = call_tool(agent, "list_brands", token="oat_new")

    assert result["structuredContent"] == {"brands": []}
    assert [p["clerk_user_id"] for p in supabase.tables["profiles"]] == [
        CLERK_USER_ID,
        OTHER_CLERK_USER_ID,
        "user_new",
    ]


def test_a_failing_tool_hides_internal_details(agent, supabase):
    supabase.broken_tables.add("brands")

    result = call_tool(agent, "list_brands")

    assert result["isError"]
    [content] = result["content"]
    assert "try again" in content["text"]
    assert "internal detail" not in json.dumps(result)


# --- Get, create and rename a Brand ------------------------------------------


@pytest.fixture
def web(agent, signed_in_as):
    """The web app, signed in as the User who connected the Agent."""
    signed_in_as(USER_ID)
    return agent


def provider_key(brand_id, provider, is_active):
    return {
        "id": f"key-{provider}-{is_active}",
        "brand_id": brand_id,
        "provider": provider,
        "is_active": is_active,
        "vault_secret_id": "vault-private-id",
        "key_hint": "hint-private",
        "label": "label-private",
    }


def test_get_brand_returns_what_the_web_returns_and_more(agent, web, supabase):
    supabase.tables["provider_keys"] = [
        provider_key(OLD_BRAND_ID, "openai", True),
        provider_key(OLD_BRAND_ID, "openai", False),
        provider_key(OLD_BRAND_ID, "gemini", False),
        provider_key(NEW_BRAND_ID, "gemini", True),
    ]

    result = call_tool(agent, "get_brand", {"brand_id": OLD_BRAND_ID})

    assert not result["isError"]
    brand = web.get(f"/brands/{OLD_BRAND_ID}").json()
    assert brand["kit_status"] == "complete"
    assert result["structuredContent"] == {
        **brand,
        "has_logo": True,
        "providers": [
            {"provider": "openai", "has_active_key": True},
            {"provider": "gemini", "has_active_key": False},
        ],
    }
    # The key, its hint, its label and its place in the Vault stay in Basar.
    assert "private" not in json.dumps(result)


def test_get_a_brand_with_nothing_set_up(agent):
    brand = call_tool(agent, "get_brand", {"brand_id": NEW_BRAND_ID})["structuredContent"]

    assert (brand["has_logo"], brand["logo_url"]) == (False, None)
    assert brand["kit_status"] == "not_started"
    assert [p["has_active_key"] for p in brand["providers"]] == [False, False]


def test_create_brand(agent, web, supabase):
    result = call_tool(agent, "create_brand", {"name": "  Fresh Brand "})

    assert not result["isError"]
    brand = result["structuredContent"]
    assert (brand["name"], brand["kit_status"]) == ("Fresh Brand", "not_started")
    assert web.get(f"/brands/{brand['id']}").json() == brand
    assert supabase.tables["brands"][-1]["owner_user_id"] == USER_ID


def test_rename_brand(agent, web):
    result = call_tool(
        agent, "rename_brand", {"brand_id": OLD_BRAND_ID, "name": " Better Brand "}
    )

    assert not result["isError"]
    brand = result["structuredContent"]
    assert (brand["id"], brand["name"]) == (OLD_BRAND_ID, "Better Brand")
    assert web.get(f"/brands/{OLD_BRAND_ID}").json() == brand


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [("create_brand", {}), ("rename_brand", {"brand_id": OLD_BRAND_ID})],
)
def test_a_name_in_use_asks_for_another(agent, supabase, tool, arguments):
    before = json.dumps(supabase.tables["brands"])

    result = call_tool(agent, tool, {**arguments, "name": "NEW brand"})

    assert tool_error(result) == (
        "A brand with this name already exists. "
        "Ask the User for another name, or suggest one."
    )
    assert json.dumps(supabase.tables["brands"]) == before


@pytest.mark.parametrize("name", ["", " a ", "x" * 121])
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [("create_brand", {}), ("rename_brand", {"brand_id": OLD_BRAND_ID})],
)
def test_an_invalid_name_changes_nothing(agent, supabase, tool, arguments, name):
    result = call_tool(agent, tool, {**arguments, "name": name})

    assert tool_error(result) == (
        "Nothing was done. Fix this and try again: "
        "name: Brand name must be between 2 and 120 characters"
    )
    assert supabase.writes == []


# --- Brand Kit ----------------------------------------------------------------

EMPTY_ANSWERS = {
    "tagline": None, "tone": None, "audience": None, "colors": [], "avoid_words": None,
}
OLD_ANSWERS = {
    "tagline": "Old but gold",
    "tone": "friendly",
    "audience": "Tea lovers",
    "colors": ["#112233"],
    "avoid_words": "cheap",
}


def get_kit(client, brand_id):
    result = call_tool(client, "get_brand_kit", {"brand_id": brand_id})
    assert not result["isError"]
    return result["structuredContent"]


def update_kit(client, brand_id, **arguments):
    result = call_tool(client, "update_brand_kit", {"brand_id": brand_id, **arguments})
    assert not result["isError"], result
    return result["structuredContent"]


def test_get_brand_kit_returns_what_the_web_returns_and_whats_missing(agent, web):
    kit = get_kit(agent, OLD_BRAND_ID)

    assert kit["answers"] == OLD_ANSWERS
    assert kit == {**web.get(f"/brands/{OLD_BRAND_ID}/kit").json(), "missing": []}


def test_get_brand_kit_before_there_is_one(agent, supabase):
    kit = get_kit(agent, NEW_BRAND_ID)

    assert (kit["answers"], kit["status"]) == (EMPTY_ANSWERS, "not_started")
    assert kit["missing"] == ["tone", "audience", "colors"]
    assert supabase.writes == []


def test_update_changes_only_the_given_answers(agent, web):
    kit = update_kit(agent, OLD_BRAND_ID, tone="playful", colors=["#abcdef", "#000000"])

    assert kit["answers"] == {**OLD_ANSWERS, "tone": "playful", "colors": ["#ABCDEF", "#000000"]}
    assert (kit["status"], kit["completed_at"]) == ("complete", "2026-01-02T00:00:00Z")
    assert kit["summary"] == (
        "Brand: Old Brand\nTagline: Old but gold\nTone: playful\n"
        "Audience: Tea lovers\nColors: #ABCDEF, #000000\nAvoid: cheap"
    )
    assert kit == {**web.get(f"/brands/{OLD_BRAND_ID}/kit").json(), "missing": []}


def test_answers_can_arrive_one_at_a_time(agent):
    first = update_kit(agent, NEW_BRAND_ID, audience=" Lawyers ")
    second = update_kit(agent, NEW_BRAND_ID, tone="formal")
    last = update_kit(agent, NEW_BRAND_ID, colors=["#abcdef"])

    assert (first["status"], first["missing"]) == ("in_progress", ["tone", "colors"])
    assert (second["status"], second["missing"]) == ("in_progress", ["colors"])
    assert (last["status"], last["missing"]) == ("complete", [])
    assert last["completed_at"] is not None
    assert last["answers"] == {
        **EMPTY_ANSWERS, "audience": "Lawyers", "tone": "formal", "colors": ["#ABCDEF"],
    }


def test_clearing_is_explicit(agent):
    kit = update_kit(agent, OLD_BRAND_ID, tagline="New line", clear=["colors", "avoid_words"])

    assert kit["answers"] == {
        **OLD_ANSWERS, "tagline": "New line", "colors": [], "avoid_words": None,
    }
    assert (kit["status"], kit["completed_at"]) == ("in_progress", None)
    assert kit["missing"] == ["colors"]


def test_clearing_everything(agent):
    kit = update_kit(agent, OLD_BRAND_ID, clear=list(OLD_ANSWERS))

    assert (kit["answers"], kit["status"], kit["summary"]) == (EMPTY_ANSWERS, "not_started", None)


def test_null_means_left_out(agent):
    """Some Agents send null for every argument they don't use."""
    kit = update_kit(
        agent, OLD_BRAND_ID, tagline="New line",
        tone=None, audience=None, colors=None, avoid_words=None, clear=None,
    )

    assert kit["answers"] == {**OLD_ANSWERS, "tagline": "New line"}


def test_an_update_that_changes_nothing_writes_nothing(agent, supabase):
    before = get_kit(agent, OLD_BRAND_ID)

    assert update_kit(agent, OLD_BRAND_ID, tone="friendly") == before
    update_kit(agent, NEW_BRAND_ID, clear=["tone"])
    assert supabase.writes == []


BLANK = "Blank. Leave it out to keep the current answer, or name it in clear to remove it"


@pytest.mark.parametrize(
    ("arguments", "problem"),
    [
        ({"tagline": "x" * 161}, "tagline: Tagline must be 160 characters or less"),
        (
            {"tone": "angry"},
            "tone: Input should be 'formal', 'casual', 'playful', 'professional' or 'friendly'",
        ),
        ({"audience": "x"}, "audience: Audience must be at least 2 characters"),
        ({"audience": "x" * 501}, "audience: Audience must be 500 characters or less"),
        (
            {"colors": ["#112233", "red"]},
            "colors: Invalid hex color: red. Write colors like #1A2B3C",
        ),
        ({"colors": ["#112233"] * 4}, "colors: At most 3 colors are allowed"),
        ({"avoid_words": "x" * 501}, "avoid_words: Avoid words must be 500 characters or less"),
        ({"tagline": " "}, f"tagline: {BLANK}"),
        ({"tone": ""}, f"tone: {BLANK}"),
        ({"audience": ""}, f"audience: {BLANK}"),
        ({"colors": []}, f"colors: {BLANK}"),
        ({"avoid_words": ""}, f"avoid_words: {BLANK}"),
    ],
)
def test_an_invalid_answer_changes_nothing(agent, supabase, arguments, problem):
    # The valid answer beside it must not be saved either.
    result = call_tool(
        agent, "update_brand_kit",
        {"brand_id": OLD_BRAND_ID, "tagline": "Fine", "audience": "Fine", **arguments},
    )

    assert tool_error(result) == f"Nothing was done. Fix this and try again: {problem}"
    assert supabase.writes == []


def test_an_unknown_answer_to_clear(agent, supabase):
    result = call_tool(
        agent, "update_brand_kit", {"brand_id": OLD_BRAND_ID, "clear": ["everything"]}
    )

    assert "Input should be 'tagline', 'tone'" in tool_error(result)
    assert supabase.writes == []


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({}, "No answers were given, so nothing was done. Give at least one answer, or name one in clear."),
        ({"clear": []}, "No answers were given, so nothing was done. Give at least one answer, or name one in clear."),
        (
            {"tone": "formal", "clear": ["tone"]},
            "An answer can't be both given and cleared, so nothing was done. Check: tone.",
        ),
    ],
)
def test_an_update_that_makes_no_sense(agent, supabase, arguments, message):
    result = call_tool(agent, "update_brand_kit", {"brand_id": OLD_BRAND_ID, **arguments})

    assert tool_error(result) == message
    assert supabase.writes == []


def test_the_input_definition_tells_left_out_from_cleared(agent):
    schema = published_tool(agent, "update_brand_kit")["inputSchema"]

    assert schema["required"] == ["brand_id"]
    properties = schema["properties"]
    assert set(properties) == {"brand_id", *OLD_ANSWERS, "clear"}
    for answer in OLD_ANSWERS:
        assert properties[answer]["default"] is None
        assert "Leave out to keep" in properties[answer]["description"]
    assert "only when the User asks" in properties["clear"]["description"]
    assert json.dumps(list(OLD_ANSWERS)) in json.dumps(schema)


def test_the_agent_is_told_to_ask_the_user(agent):
    description = published_tool(agent, "update_brand_kit")["description"]

    assert "Interview the User" in description
    assert "Never invent answers" in description


def interfere(supabase, times, change):
    """Run `change` just before each of the next writes, like another Agent would."""
    left = [times]

    def hook():
        if left[0]:
            left[0] -= 1
            supabase.before_write = None
            change()
            supabase.before_write = hook

    supabase.before_write = hook


def test_simultaneous_updates_keep_each_others_answers(agent, supabase):
    interfere(supabase, 1, lambda: update_kit(agent, OLD_BRAND_ID, tone="playful", clear=["colors"]))

    kit = update_kit(agent, OLD_BRAND_ID, audience="Coffee lovers")

    assert kit["answers"] == {
        **OLD_ANSWERS, "tone": "playful", "colors": [], "audience": "Coffee lovers",
    }
    assert (kit["status"], kit["missing"]) == ("in_progress", ["colors"])
    assert "Tone: playful" in kit["summary"]
    assert kit == get_kit(agent, OLD_BRAND_ID)


def test_simultaneous_first_updates_keep_each_others_answers(agent, supabase):
    interfere(supabase, 1, lambda: update_kit(agent, NEW_BRAND_ID, tone="formal"))

    kit = update_kit(agent, NEW_BRAND_ID, audience="Lawyers")

    assert (kit["answers"]["tone"], kit["answers"]["audience"]) == ("formal", "Lawyers")


def test_a_kit_that_never_stops_changing(agent, supabase):
    def change():
        supabase.tables["brand_kits"][0]["updated_at"] = supabase.now()

    interfere(supabase, 1000, change)

    result = call_tool(
        agent, "update_brand_kit", {"brand_id": OLD_BRAND_ID, "audience": "Coffee lovers"}
    )

    assert tool_error(result) == (
        "This Brand Kit is being changed somewhere else, so nothing was done. "
        "Wait a moment, then try again."
    )
    assert supabase.tables["brand_kits"][0]["audience"] == "Tea lovers"


# Every tool that takes a Brand, with arguments that would otherwise work.
BRAND_TOOLS = [
    pytest.param("get_brand", {}, id="get_brand"),
    pytest.param("rename_brand", {"name": "Taken Over"}, id="rename_brand"),
    pytest.param("get_brand_kit", {}, id="get_brand_kit"),
    pytest.param("update_brand_kit", {"tagline": "Mine now"}, id="update_brand_kit"),
]


def test_every_tool_that_takes_a_brand_is_in_the_ownership_tests(agent):
    tools = send(agent, "tools/list").json()["result"]["tools"]

    taking_a_brand = [t["name"] for t in tools if "brand_id" in t["inputSchema"]["properties"]]
    assert taking_a_brand == [param.id for param in BRAND_TOOLS]


@pytest.mark.parametrize(("tool", "arguments"), BRAND_TOOLS)
def test_someone_elses_brand_looks_exactly_like_a_missing_one(agent, supabase, tool, arguments):
    before = json.dumps(supabase.tables)

    others = call_tool(agent, tool, {**arguments, "brand_id": OTHER_BRAND_ID})
    missing = call_tool(agent, tool, {**arguments, "brand_id": MISSING_BRAND_ID})

    assert others == missing
    assert tool_error(others) == "Brand not found. Use list_brands to see the User's Brands."
    assert json.dumps(supabase.tables) == before


@pytest.mark.parametrize("brand_id", ["Old Brand", "", 7, None])
@pytest.mark.parametrize(("tool", "arguments"), BRAND_TOOLS)
def test_an_invalid_brand_id(agent, supabase, tool, arguments, brand_id):
    result = call_tool(agent, tool, {**arguments, "brand_id": brand_id})

    assert tool_error(result) == (
        "Nothing was done. Fix this and try again: "
        "brand_id: Not a Brand ID. Use list_brands to find it"
    )
    assert ("select", "brands") not in supabase.queries


def test_missing_and_mistyped_arguments(agent):
    result = call_tool(agent, "rename_brand", {"name": ["private-value"]})

    assert tool_error(result) == (
        "Nothing was done. Fix this and try again: "
        "brand_id: Field required; name: Input should be a valid string"
    )


def test_refused_calls_leave_no_user_data_in_any_log(agent, caplog):
    caplog.set_level(logging.INFO)

    call_tool(agent, "create_brand", {"name": "private-value" * 20})
    call_tool(agent, "create_brand", {"name": ["private-value"]})
    call_tool(agent, "create_brand", {"name": "New Brand"})
    call_tool(agent, "get_brand", {"brand_id": "private-value"})
    call_tool(agent, "get_brand", {"brand_id": OTHER_BRAND_ID})
    for arguments in ({"colors": ["private-value"]}, {"tagline": "private-value" * 20}, {}):
        call_tool(agent, "update_brand_kit", {"brand_id": OLD_BRAND_ID, **arguments})
    call_tool(agent, "update_brand_kit", {"brand_id": OLD_BRAND_ID, "tagline": "private-value"})

    logged = [record.getMessage() for record in caplog.records]
    refused = [line for line in logged if "outcome=refused" in line]
    assert len(refused) == 8
    assert all("request_id=" in line and "request_id=-" not in line for line in refused)
    for private in ("private-value", "New Brand", USER_ID, TOKEN):
        assert private not in "\n".join(logged)


# --- Sign-in: refused tokens -------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="missing"),
        pytest.param({"Authorization": "Bearer "}, id="empty"),
        pytest.param({"Authorization": f"Basic {TOKEN}"}, id="not-bearer"),
        pytest.param({"Authorization": "Bearer eyJhbGciOiJSUzI1NiJ9.e30.c2ln"}, id="web-session"),
        pytest.param({"Authorization": "Bearer ak_something"}, id="clerk-api-key"),
        pytest.param({"Authorization": "Bearer m2m_something"}, id="clerk-machine-token"),
    ],
)
def test_anything_but_an_agent_token_is_refused_without_asking_clerk(
    agent, clerk, supabase, headers
):
    assert_sign_in_required(send(agent, "tools/list", token=None, headers=headers))
    assert clerk.requests == []
    assert supabase.queries == []


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param({"revoked": True, "revocation_reason": "Revoked by user"}, id="revoked"),
        pytest.param({"expired": True}, id="expired"),
        pytest.param({"expiration": 1_000_000_000}, id="expiry-passed"),
        pytest.param({"aud": None}, id="no-audience"),
        pytest.param({"aud": []}, id="empty-audience"),
        pytest.param({"aud": ["https://other.example.com/mcp"]}, id="another-server"),
        pytest.param({"aud": ["https://basar.example.com"]}, id="site-not-server"),
        pytest.param({"aud": [f"{MCP_URL}/"]}, id="trailing-slash"),
        pytest.param({"object": "clerk_m2m_token"}, id="another-token-type"),
        pytest.param({"subject": "mch_machine"}, id="not-a-user"),
    ],
)
def test_a_token_clerk_knows_but_basar_must_refuse(agent, clerk, supabase, answer):
    token = clerk_token(**answer)
    if token["aud"] is None:
        del token["aud"]
    clerk.tokens[TOKEN] = token

    assert_sign_in_required(send(agent, "tools/list"))
    assert supabase.queries == []


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(httpx.Response(404, json={"errors": []}), id="unknown"),
        pytest.param(httpx.Response(400, json={"errors": []}), id="malformed"),
        pytest.param(httpx.Response(200, json={"active": False}), id="inactive"),
    ],
)
def test_a_token_clerk_rejects(agent, clerk, supabase, answer):
    clerk.failure = answer

    assert_sign_in_required(send(agent, "tools/list"))
    assert supabase.queries == []


def test_basar_among_several_audiences_is_enough(agent, clerk):
    clerk.tokens[TOKEN]["aud"] = ["https://other.example.com", MCP_URL]

    assert send(agent, "tools/list").status_code == 200


def test_every_request_is_checked_so_disconnecting_is_immediate(agent, clerk):
    assert send(agent, "tools/list").status_code == 200
    assert send(agent, "tools/list").status_code == 200
    assert len(clerk.requests) == 2

    clerk.tokens[TOKEN]["revoked"] = True

    assert_sign_in_required(send(agent, "tools/list"))


# --- Sign-in: outages --------------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(httpx.ConnectError("no route"), id="unreachable"),
        pytest.param(httpx.ReadTimeout("slow"), id="timeout"),
        pytest.param(httpx.Response(429), id="rate-limited"),
        pytest.param(httpx.Response(500), id="server-error"),
        pytest.param(httpx.Response(503), id="unavailable"),
        pytest.param(httpx.Response(401), id="basars-own-key-refused"),
        pytest.param(httpx.Response(200, text="<html>"), id="not-json"),
        pytest.param(httpx.Response(200, json={"object": "x"}), id="unexpected-shape"),
    ],
)
def test_when_clerk_cannot_answer_nobody_gets_in(agent, clerk, supabase, failure):
    clerk.failure = failure

    response = send(agent, "tools/list")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
    assert "www-authenticate" not in response.headers
    assert supabase.queries == []


def test_when_the_user_lookup_fails_nobody_gets_in(agent, supabase):
    supabase.broken_tables.add("profiles")

    response = send(agent, "tools/list")

    assert response.status_code == 503
    assert "internal detail" not in response.text


# --- Resource metadata -------------------------------------------------------


def test_resource_metadata_says_where_to_sign_in(agent, clerk):
    # A stale token on this request must not matter, nor a Clerk outage.
    clerk.failure = httpx.ConnectError("no route")

    response = agent.get(METADATA_PATH, headers={"Authorization": f"Bearer {TOKEN}"})

    assert response.status_code == 200
    metadata = response.json()
    assert metadata["resource"] == MCP_URL
    assert metadata["authorization_servers"] == [settings.CLERK_ISSUER]
    assert metadata["bearer_methods_supported"] == ["header"]


# --- The web app -------------------------------------------------------------


def test_web_endpoints_refuse_an_opaque_agent_token(agent, supabase):
    response = agent.get("/brands", headers={"Authorization": f"Bearer {TOKEN}"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_TOKEN"
    assert supabase.queries == []


def test_web_endpoints_refuse_a_jwt_agent_token(agent, supabase, monkeypatch):
    """In case Clerk is ever set to issue JWTs: they share the web's signing key."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(
        auth_module._jwks_client,
        "get_signing_key_from_jwt",
        lambda _token: type("Key", (), {"key": key.public_key()}),
    )
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": settings.CLERK_ISSUER,
            "sub": CLERK_USER_ID,
            "aud": MCP_URL,
            "client_id": "https://claude.example.com/client.json",
            "scope": "profile email",
            "iat": now,
            "nbf": now - 1,
            "exp": now + 3600,
        },
        key,
        algorithm="RS256",
        headers={"typ": "at+jwt"},
    )

    response = agent.get("/brands", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert supabase.queries == []


def test_existing_routes_and_cors_still_work(agent):
    response = agent.get("/health", headers={"Origin": "http://localhost:3001"})

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:3001"
    assert agent.get("/no-such-page").json() == {"detail": "Not Found"}


# --- Logs --------------------------------------------------------------------


def test_logs_name_the_tool_and_outcome_but_nothing_private(agent, clerk, supabase, caplog):
    caplog.set_level(logging.INFO)

    call_tool(agent, "list_brands")
    supabase.broken_tables.add("brands")
    call_tool(agent, "list_brands")
    clerk.tokens[TOKEN]["revoked"] = True
    send(agent, "tools/list")
    clerk.failure = httpx.ConnectError("no route")
    send(agent, "tools/list")

    logged = [r.getMessage() for r in caplog.records if r.name.startswith("app.mcp")]
    assert any("tool=list_brands outcome=ok" in line for line in logged)
    assert any("tool=list_brands outcome=error" in line for line in logged)
    assert any("status=401" in line for line in logged)
    assert any("status=503" in line for line in logged)
    assert all("request_id=" in line for line in logged if "outcome=" in line)
    everything = caplog.text
    for private in (
        TOKEN, "test-clerk-secret", CLERK_USER_ID, USER_ID, "Old Brand", "internal detail",
    ):
        assert private not in everything


# --- Settings ----------------------------------------------------------------

VALID_SETTINGS = {
    "SUPABASE_URL": "http://127.0.0.1:54321",
    "SUPABASE_SECRET_KEY": "supabase-private-value",
    "CLERK_ISSUER": "https://clerk.example.com",
    "CLERK_AUTHORIZED_PARTIES": "http://localhost:3000",
    "CLERK_SECRET_KEY": "clerk-private-value",
}


@pytest.mark.parametrize(
    "url", [MCP_URL, "http://localhost:3001/mcp", "http://127.0.0.1:3000/mcp"]
)
def test_valid_server_addresses(url):
    assert Settings(_env_file=None, **VALID_SETTINGS, MCP_SERVER_URL=url).MCP_SERVER_URL == url


@pytest.mark.parametrize(
    "url",
    [
        "basar.example.com/mcp",
        "http://basar.example.com/mcp",
        "https://basar.example.com",
        "https://basar.example.com/mcp/",
        "https://basar.example.com/mcp?x=1",
        "https://Basar.example.com/mcp",
        "https://basar.example.com:443/mcp",
    ],
)
def test_a_server_address_that_could_never_match_stops_startup(url):
    with pytest.raises(ValidationError, match="MCP_SERVER_URL") as error:
        Settings(_env_file=None, **VALID_SETTINGS, MCP_SERVER_URL=url)
    assert "private-value" not in str(error.value)


def test_agent_access_needs_the_clerk_secret_key():
    with pytest.raises(ValidationError, match="CLERK_SECRET_KEY") as error:
        Settings(
            _env_file=None,
            **{**VALID_SETTINGS, "CLERK_SECRET_KEY": ""},
            MCP_SERVER_URL=MCP_URL,
        )
    assert "private-value" not in str(error.value)


def test_without_the_new_settings_only_agent_access_is_off():
    script = (
        "from fastapi.testclient import TestClient\n"
        "from app.main import app\n"
        "with TestClient(app) as client:\n"
        f"    paths = ['/health', '/brands', '/mcp', '{METADATA_PATH}']\n"
        "    print([client.get(path).status_code for path in paths])\n"
    )
    env = {**os.environ, "MCP_SERVER_URL": "", "CLERK_SECRET_KEY": ""}

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )

    assert result.stdout.strip() == "[200, 401, 404, 404]"
