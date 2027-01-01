"""An Agent for tests: real MCP requests, with only Clerk's token check faked."""

import json
import time

import httpx

from tests.conftest import CLERK_USER_ID, OTHER_CLERK_USER_ID

MCP_URL = "https://basar.example.com/mcp"
TOKEN = "oat_owner-token-value"
OTHER_TOKEN = "oat_other-token-value"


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
