"""Turn an Agent's token into the Basar User it acts for."""

import asyncio
import logging

import httpx
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken

from app.core.auth import resolve_profile
from app.core.clerk_oauth import (
    ClerkUnavailableError,
    TokenRefusedError,
    verify_agent_token,
)
from app.mcp.requests import (
    AgentAccessOffError,
    SignInUnavailableError,
    request_id_var,
)
from app.services.agent_access import is_agent_access_enabled

logger = logging.getLogger("app.mcp.auth")


class ClerkTokenVerifier:
    """The MCP SDK calls this for every request that carries a bearer token.

    Returning None makes the SDK answer 401 and point to the resource metadata.
    """

    def __init__(self, http: httpx.AsyncClient, secret_key: str, server_url: str):
        self._http = http
        self._secret_key = secret_key
        self._server_url = server_url

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            verified = await verify_agent_token(
                self._http,
                token=token,
                secret_key=self._secret_key,
                audience=self._server_url,
            )
        except TokenRefusedError as exc:
            logger.info(
                "mcp sign-in outcome=refused reason=%s request_id=%s",
                exc.reason, request_id_var.get(),
            )
            return None
        except ClerkUnavailableError as exc:
            logger.error(
                "mcp sign-in outcome=unavailable reason=clerk_%s request_id=%s",
                exc.reason, request_id_var.get(),
            )
            raise SignInUnavailableError from None

        try:
            # The same lookup the web uses, which creates a missing profile.
            user_id = await asyncio.to_thread(resolve_profile, verified.subject)
            access_enabled = await asyncio.to_thread(is_agent_access_enabled, user_id)
        except Exception as exc:
            logger.error(
                "mcp sign-in outcome=unavailable reason=profile_%s request_id=%s",
                type(exc).__name__, request_id_var.get(),
            )
            raise SignInUnavailableError from None

        if not access_enabled:
            logger.info(
                "mcp sign-in outcome=refused reason=access_off request_id=%s",
                request_id_var.get(),
            )
            raise AgentAccessOffError

        return AccessToken(
            # Nothing needs the token after this point, so don't carry it along.
            token="",
            client_id=verified.client_id,
            scopes=verified.scopes,
            resource=self._server_url,
            subject=user_id,
        )


def current_user_id() -> str:
    """The Basar User the current tool call acts for."""
    access_token = get_access_token()
    if access_token is None or not access_token.subject:
        raise RuntimeError("Tool called without a signed-in User")
    return access_token.subject
