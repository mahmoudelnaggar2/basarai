"""Serve the MCP server from inside the FastAPI app."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import httpx
from mcp.server.auth.routes import create_protected_resource_routes
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from app.mcp.auth import ClerkTokenVerifier
from app.mcp.requests import RequestMiddleware, configure_logging
from app.mcp.server import BasarMCPServer
from app.mcp.tools import register_tools

MCP_PATH = "/mcp"


class McpEndpoint:
    """The ASGI app at /mcp. It answers only while `run()` is active."""

    def __init__(self, *, server_url: str, clerk_secret_key: str, clerk_issuer: str):
        self._server_url = server_url
        self._clerk_secret_key = clerk_secret_key
        self._auth = AuthSettings(
            issuer_url=clerk_issuer,
            resource_server_url=server_url,
            # ClerkTokenVerifier checks the audience itself, as an exact match.
            validate_token_resource=False,
        )
        self._app: ASGIApp | None = None

    def routes(self) -> list[Route]:
        return [
            Route(MCP_PATH, endpoint=self),
            # Outside the token check, so it answers whatever the caller sends.
            *create_protected_resource_routes(
                resource_url=self._auth.resource_server_url,
                authorization_servers=[self._auth.issuer_url],
                resource_name="Basar",
            ),
        ]

    @asynccontextmanager
    async def run(self) -> AsyncIterator[None]:
        """Build the server and keep it running. The SDK allows one run per build."""
        configure_logging()
        async with httpx.AsyncClient() as http:
            app = self._build(http)
            async with app.router.lifespan_context(app):
                self._app = app
                try:
                    yield
                finally:
                    self._app = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._app is None:
            raise RuntimeError("The MCP server is not running")
        await self._app(scope, receive, send)

    def _build(self, http: httpx.AsyncClient):
        server = BasarMCPServer(
            name="basar",
            title="Basar",
            instructions="Basar makes on-brand social images for the User's Brands.",
            # Otherwise the SDK shows every library's INFO logs, and ours twice.
            log_level=None,
            auth=self._auth,
            token_verifier=ClerkTokenVerifier(
                http, self._clerk_secret_key, self._server_url
            ),
        )
        register_tools(server)

        public = urlsplit(self._server_url)
        app = server.streamable_http_app(
            streamable_http_path=MCP_PATH,
            stateless_http=True,
            json_response=True,
            transport_security=TransportSecuritySettings(
                # Next.js forwards requests with the backend's internal host.
                allowed_hosts=[public.netloc, "127.0.0.1:*", "localhost:*"],
                allowed_origins=[f"{public.scheme}://{public.netloc}"],
            ),
        )
        # Outermost, so it sees sign-in failures before they become a 500.
        app.add_middleware(RequestMiddleware)
        return app
