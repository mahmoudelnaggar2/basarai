"""The address the Account page gives Users for their Agent."""

import pytest

from app.config import settings
from tests.conftest import USER_ID


def test_a_signed_in_user_gets_the_exact_server_address(client, signed_in_as):
    signed_in_as(USER_ID)

    response = client.get("/me/agent-access")

    assert response.status_code == 200
    assert response.json() == {"server_url": "https://basar.example.com/mcp"}


@pytest.mark.parametrize("host", ["evil.example.com", "localhost:3000"])
def test_the_address_comes_from_settings_and_not_from_the_request(client, signed_in_as, host):
    signed_in_as(USER_ID)

    response = client.get(
        "/me/agent-access", headers={"Host": host, "X-Forwarded-Host": host}
    )

    assert response.json() == {"server_url": "https://basar.example.com/mcp"}


def test_there_is_no_address_while_agent_access_is_off(client, signed_in_as, monkeypatch):
    signed_in_as(USER_ID)
    monkeypatch.setattr(settings, "MCP_SERVER_URL", "")

    response = client.get("/me/agent-access")

    assert response.status_code == 200
    assert response.json() == {"server_url": None}


def test_signed_out_visitors_are_refused(client):
    response = client.get("/me/agent-access")

    assert response.status_code == 401
    assert "basar.example.com" not in response.text
