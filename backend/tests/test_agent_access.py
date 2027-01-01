"""The Account page's address for Agents, and the User's switch that stops them all."""

import logging

import pytest

from app.config import settings
from app.services import background
from tests.conftest import CLERK_USER_ID, OLD_BRAND_ID, OTHER_USER_ID, USER_ID
from tests.mcp_client import MCP_URL, OTHER_TOKEN, TOKEN, call_tool, clerk_token, send

ACCESS = "/me/agent-access"

TOOLS = [
    "list_brands", "get_brand", "create_brand", "rename_brand", "get_brand_kit",
    "update_brand_kit", "start_generation", "check_generation", "list_history",
]


def switch(web, enabled):
    response = web.patch(ACCESS, json={"enabled": enabled})
    assert response.status_code == 200, response.text
    return response.json()


def assert_access_is_off(response):
    assert response.status_code == 403
    # Clients take a 401, or this header, as a reason to sign in again.
    assert "www-authenticate" not in response.headers
    body = response.json()
    assert (body["jsonrpc"], body["id"]) == ("2.0", None)
    assert "turned off Agent access" in body["error"]["message"]
    assert "Account page" in body["error"]["message"]


# --- The address --------------------------------------------------------------


def test_a_signed_in_user_gets_the_exact_server_address(web):
    response = web.get(ACCESS)

    assert response.status_code == 200
    assert response.json() == {"server_url": MCP_URL, "enabled": True}


@pytest.mark.parametrize("host", ["evil.example.com", "localhost:3000"])
def test_the_address_comes_from_settings_and_not_from_the_request(web, host):
    response = web.get(ACCESS, headers={"Host": host, "X-Forwarded-Host": host})

    assert response.json()["server_url"] == MCP_URL


def test_there_is_no_address_while_agent_access_is_off_for_everyone(web, monkeypatch):
    monkeypatch.setattr(settings, "MCP_SERVER_URL", "")

    response = web.get(ACCESS)

    assert response.status_code == 200
    assert response.json()["server_url"] is None


def test_signed_out_visitors_are_refused(client, supabase):
    for response in (client.get(ACCESS), client.patch(ACCESS, json={"enabled": False})):
        assert response.status_code == 401
        assert "basar.example.com" not in response.text
    assert supabase.writes == []


# --- Turning it off and on ----------------------------------------------------


def test_the_tools_below_are_all_of_them(agent):
    tools = send(agent, "tools/list").json()["result"]["tools"]
    assert [tool["name"] for tool in tools] == TOOLS


@pytest.mark.parametrize("tool", TOOLS)
def test_off_refuses_the_next_call_to_every_tool(web, supabase, tool):
    assert not call_tool(web, "list_brands")["isError"]

    assert switch(web, False) == {"server_url": MCP_URL, "enabled": False}

    writes = len(supabase.writes)
    assert_access_is_off(send(web, "tools/call", {"name": tool, "arguments": {}}))
    assert len(supabase.writes) == writes


@pytest.mark.parametrize("method", ["initialize", "tools/list", "ping", "no/such/method"])
def test_off_refuses_everything_else_too(web, method):
    switch(web, False)

    assert_access_is_off(send(web, method))


def test_off_covers_refreshed_tokens_and_newly_connected_agents(web, clerk):
    switch(web, False)
    clerk.tokens["oat_brand-new"] = clerk_token(client_id="https://codex.example.com/client.json")

    assert_access_is_off(send(web, "tools/list", token="oat_brand-new"))


def test_off_leaves_the_web_app_alone(web):
    switch(web, False)

    assert web.get("/brands").status_code == 200
    assert web.get("/me").status_code == 200
    assert web.patch("/me", json={"full_name": "New Name"}).status_code == 200
    assert web.get(ACCESS).json()["enabled"] is False


def test_one_users_switch_has_no_effect_on_another(web, supabase):
    switch(web, False)

    assert not call_tool(web, "list_brands", token=OTHER_TOKEN)["isError"]
    assert [
        row["agent_access_enabled"]
        for row in supabase.tables["profiles"] if row["user_id"] == OTHER_USER_ID
    ] == [True]


def test_on_lets_the_same_token_work_again(web):
    switch(web, False)
    assert_access_is_off(send(web, "tools/list"))

    assert switch(web, True) == {"server_url": MCP_URL, "enabled": True}

    assert not call_tool(web, "list_brands")["isError"]


def test_a_token_clerk_refuses_still_gets_401_while_access_is_off(web, clerk):
    switch(web, False)
    clerk.tokens[TOKEN]["revoked"] = True

    assert send(web, "tools/list").status_code == 401


def test_a_new_user_starts_with_access_on(agent, clerk, supabase):
    clerk.tokens[TOKEN] = clerk_token(subject="user_new")

    assert not call_tool(agent, "list_brands")["isError"]


def test_a_generation_already_running_finishes(web, providers, supabase):
    started = call_tool(
        web,
        "start_generation",
        {
            "brand_id": OLD_BRAND_ID, "prompt": "A red bike", "provider": "openai",
            "platform_preset": "instagram_post",
        },
    )["structuredContent"]

    switch(web, False)
    providers.answer.set()
    web.portal.call(background.finish_or_stop, 5)

    [row] = supabase.generations
    assert (row["id"], row["status"]) == (started["generation_id"], "succeeded")
    assert_access_is_off(send(web, "tools/list"))


@pytest.mark.parametrize("body", [{}, {"enabled": None}, {"enabled": "false"}, {"enabled": 0}])
def test_only_true_or_false_changes_the_switch(web, supabase, body):
    assert web.patch(ACCESS, json=body).status_code == 400
    assert supabase.writes == []


def test_the_user_cannot_be_chosen(web, supabase):
    web.patch(f"{ACCESS}?user_id={OTHER_USER_ID}", json={"enabled": False, "user_id": OTHER_USER_ID})

    enabled = {row["user_id"]: row["agent_access_enabled"] for row in supabase.tables["profiles"]}
    assert enabled == {USER_ID: False, OTHER_USER_ID: True}


# --- Agents can't change it ---------------------------------------------------


@pytest.mark.parametrize("enabled", [True, False])
def test_an_agents_token_cannot_change_or_read_it(agent, supabase, enabled):
    headers = {"Authorization": f"Bearer {TOKEN}"}

    assert agent.patch(ACCESS, json={"enabled": enabled}, headers=headers).status_code == 401
    assert agent.get(ACCESS, headers=headers).status_code == 401
    assert supabase.queries == []


# --- When the switch can't be read or saved -----------------------------------


@pytest.mark.parametrize("problem", ["no-column", "empty", "no-profile-row"])
def test_an_unreadable_switch_lets_no_agent_in(web, supabase, monkeypatch, problem):
    if problem == "no-column":
        supabase.missing_columns.add("agent_access_enabled")
    elif problem == "empty":
        supabase.tables["profiles"][0]["agent_access_enabled"] = None
    else:
        monkeypatch.setattr("app.mcp.auth.resolve_profile", lambda _subject: "gone")

    response = send(web, "tools/list")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
    assert "agent_access_enabled" not in response.text


def test_the_web_app_works_before_the_migration(web, supabase):
    supabase.missing_columns.add("agent_access_enabled")

    assert web.get("/me").status_code == 200
    assert web.get("/brands").status_code == 200
    for response in (web.get(ACCESS), web.patch(ACCESS, json={"enabled": False})):
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert "agent_access_enabled" not in response.text


def test_a_save_that_changes_nothing_is_not_reported_as_saved(web, supabase, signed_in_as):
    signed_in_as("aaaaaaaa-0000-0000-0000-00000000dead")

    assert web.patch(ACCESS, json={"enabled": False}).status_code == 503


def test_the_database_never_holds_up_other_requests(web, supabase):
    supabase.calls_on_event_loop.clear()

    web.get(ACCESS)
    switch(web, False)
    send(web, "tools/list")

    assert supabase.calls_on_event_loop
    assert not any(supabase.calls_on_event_loop)


def test_logs_say_why_without_private_details(web, supabase, caplog):
    caplog.set_level(logging.INFO)
    switch(web, False)
    send(web, "tools/list")
    supabase.missing_columns.add("agent_access_enabled")
    send(web, "tools/list")
    web.get(ACCESS)

    lines = [record.getMessage() for record in caplog.records]
    assert any("outcome=refused reason=access_off request_id=" in line for line in lines)
    assert any("status=403" in line for line in lines)
    for private in (TOKEN, USER_ID, CLERK_USER_ID, "user@example.com"):
        assert private not in caplog.text
