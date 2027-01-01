"""Check an Agent's OAuth access token with Clerk (ADR-0001).

Clerk is asked every time and answers are never cached, so disconnecting an
Agent stops it at once.
"""

import time

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

VERIFY_URL = "https://api.clerk.com/v1/oauth_applications/access_tokens/verify"
VERIFY_TIMEOUT_SECONDS = 5.0

# Clerk's opaque OAuth access tokens start with this. Web session tokens are
# JWTs, and Clerk's other machine tokens have other prefixes.
OAUTH_TOKEN_PREFIX = "oat_"


class TokenRefusedError(Exception):
    """The token must not be accepted. The reason is safe to log."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class ClerkUnavailableError(Exception):
    """Clerk gave no usable answer, so the token is neither good nor bad."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class ClerkAccessToken(BaseModel):
    """The parts of Clerk's answer that decide whether a token is accepted."""

    model_config = ConfigDict(strict=True)

    object: str
    client_id: str
    subject: str
    scopes: list[str]
    aud: list[str] = []
    revoked: bool
    expired: bool
    # Seconds since the epoch. Clerk documents it as nullable.
    expiration: float | None


async def verify_agent_token(
    http: httpx.AsyncClient, *, token: str, secret_key: str, audience: str
) -> ClerkAccessToken:
    """Return the token's details if Clerk vouches for it and it is for `audience`."""
    if not token.startswith(OAUTH_TOKEN_PREFIX):
        raise TokenRefusedError("not_an_agent_token")

    verified = _parse(await _ask_clerk(http, token, secret_key))

    if verified.object != "clerk_idp_oauth_access_token":
        raise TokenRefusedError("wrong_token_type")
    if verified.revoked:
        raise TokenRefusedError("revoked")
    if verified.expired or (
        verified.expiration is not None and verified.expiration <= time.time()
    ):
        raise TokenRefusedError("expired")
    # Clerk doesn't compare the audience, so a token meant for another server
    # would pass every check above.
    if audience not in verified.aud:
        raise TokenRefusedError("wrong_audience")
    if not verified.subject.startswith("user_"):
        raise TokenRefusedError("not_a_user")
    return verified


async def _ask_clerk(
    http: httpx.AsyncClient, token: str, secret_key: str
) -> httpx.Response:
    try:
        response = await http.post(
            VERIFY_URL,
            headers={"Authorization": f"Bearer {secret_key}"},
            json={"access_token": token},
            timeout=VERIFY_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        raise ClerkUnavailableError(type(exc).__name__) from exc

    if response.status_code in (400, 404):
        raise TokenRefusedError("unknown_to_clerk")
    if response.status_code != 200:
        # Includes 401 and 403, which are about Basar's own key, not the token.
        raise ClerkUnavailableError(f"http_{response.status_code}")
    return response


def _parse(response: httpx.Response) -> ClerkAccessToken:
    try:
        body = response.json()
    except ValueError:
        raise ClerkUnavailableError("not_json") from None
    if isinstance(body, dict) and body.get("active") is False:
        raise TokenRefusedError("inactive")
    try:
        return ClerkAccessToken.model_validate(body)
    except ValidationError:
        # The validation error quotes the answer, so it must not be chained.
        raise ClerkUnavailableError("unexpected_answer") from None
