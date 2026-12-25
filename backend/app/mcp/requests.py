"""Request IDs, outcome logs and safe errors for everything under /mcp."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import INVALID_REQUEST
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.services.errors import ServiceError

logger = logging.getLogger("app.mcp")

request_id_var: ContextVar[str] = ContextVar("mcp_request_id", default="-")


def configure_logging() -> None:
    """Make the outcome logs visible without turning on other libraries' logs.

    uvicorn sets up only its own loggers, so INFO lines would be dropped.
    """
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s %(message)s"))
    # A background Generation reports its outcome only in the second one.
    for source in (logger, logging.getLogger("app.services.generation")):
        source.setLevel(logging.INFO)
        if not source.hasHandlers():
            source.addHandler(handler)
    # Supabase requests carry Clerk user IDs in their URLs, which the HTTP
    # clients log at INFO.
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)


class SignInUnavailableError(Exception):
    """The token could not be checked, so the request can't be let through."""


class AgentAccessOffError(Exception):
    """The User has turned off access for all their Agents."""


class RequestMiddleware:
    """Give each request an ID, log its outcome, and answer when sign-in stops it."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = str(uuid4())
        reset_token = request_id_var.set(request_id)

        async def send_and_log(message: Message) -> None:
            if message["type"] == "http.response.start":
                logger.info(
                    "mcp request request_id=%s status=%s", request_id, message["status"]
                )
            await send(message)

        try:
            await self.app(scope, receive, send_and_log)
        except SignInUnavailableError:
            response = JSONResponse(
                {
                    "error": {
                        "code": "SERVICE_UNAVAILABLE",
                        "message": "Basar can't check your sign-in right now. Please try again shortly.",
                        "request_id": request_id,
                    }
                },
                status_code=503,
            )
            await response(scope, receive, send_and_log)
        except AgentAccessOffError:
            # Not a 401, which sends Agents to sign in again for nothing. Agents
            # show the message only from a JSON-RPC error.
            response = JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {
                        "code": INVALID_REQUEST,
                        "message": (
                            "The User has turned off Agent access in Basar. Signing in again "
                            "won't help. Only they can turn it back on, on Basar's Account page."
                        ),
                        "data": {"request_id": request_id},
                    },
                },
                status_code=403,
            )
            await response(scope, receive, send_and_log)
        finally:
            request_id_var.reset(reset_token)


# What the Agent should do about an error, after the message the web also shows.
_NEXT_STEP = {
    "BRAND_NOT_FOUND": "Use list_brands to see the User's Brands.",
    "KIT_BUSY": "Wait a moment, then try again.",
    "GENERATION_NOT_FOUND": "Use the generation_id that start_generation returned.",
    "INVALID_CURSOR": (
        "Use next_cursor from the last page, with the same filters, or leave it out to start again."
    ),
    "PROVIDER_REQUIRED": "Ask the User which one to use, then give it as provider.",
    "DAILY_LIMIT": "Tell the User. They can still generate on Basar's web app.",
    "AGENT_GENERATIONS_OFF": "Tell the User. They can still generate on Basar's web app.",
    "DUPLICATE_BRAND_NAME": "Ask the User for another name, or suggest one.",
}


def log_refused(name: str) -> None:
    logger.info("mcp tool=%s outcome=refused request_id=%s", name, request_id_var.get())


@contextmanager
def tool_call(name: str, next_steps: dict[str, str] | None = None) -> Iterator[None]:
    """Log a tool's outcome, and keep unexpected errors away from the Agent.

    A ServiceError raised inside is safe to show, so the Agent gets its message.
    `next_steps` adds advice, by error code, that depends on this call.
    """
    request_id = request_id_var.get()
    try:
        yield
    except ServiceError as exc:
        log_refused(name)
        next_step = {**_NEXT_STEP, **(next_steps or {})}.get(exc.code, "")
        message = exc.message.removesuffix(".") + "."
        raise ToolError(f"{message} {next_step}".strip()) from None
    except Exception as exc:
        # Only the type: messages from the database can hold a User's data.
        logger.error(
            "mcp tool=%s outcome=error request_id=%s error=%s",
            name, request_id, type(exc).__name__,
        )
        raise ToolError(
            f"Something went wrong in Basar. Please try again. (Request ID: {request_id})"
        ) from None
    logger.info("mcp tool=%s outcome=ok request_id=%s", name, request_id)
