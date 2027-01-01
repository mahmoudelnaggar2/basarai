"""Request IDs, outcome logs and safe errors for everything under /mcp."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from mcp.server.mcpserver.exceptions import ToolError
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.services.errors import ServiceError

logger = logging.getLogger("app.mcp")

request_id_var: ContextVar[str] = ContextVar("mcp_request_id", default="-")


def configure_logging() -> None:
    """Make the outcome logs visible without turning on other libraries' logs.

    uvicorn sets up only its own loggers, so INFO lines would be dropped.
    """
    logger.setLevel(logging.INFO)
    if not logger.hasHandlers():
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s %(message)s"))
        logger.addHandler(handler)
    # Supabase requests carry Clerk user IDs in their URLs, which the HTTP
    # clients log at INFO.
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)


class SignInUnavailableError(Exception):
    """The token could not be checked, so the request can't be let through."""


class RequestMiddleware:
    """Give each request an ID, log its outcome, and answer 503 when sign-in is down."""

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
        finally:
            request_id_var.reset(reset_token)


# What the Agent should do about an error, after the message the web also shows.
_NEXT_STEP = {
    "BRAND_NOT_FOUND": "Use list_brands to see the User's Brands.",
    "KIT_BUSY": "Wait a moment, then try again.",
    "DUPLICATE_BRAND_NAME": "Ask the User for another name, or suggest one.",
}


def log_refused(name: str) -> None:
    logger.info("mcp tool=%s outcome=refused request_id=%s", name, request_id_var.get())


@contextmanager
def tool_call(name: str) -> Iterator[None]:
    """Log a tool's outcome, and keep unexpected errors away from the Agent.

    A ServiceError raised inside is safe to show, so the Agent gets its message.
    """
    request_id = request_id_var.get()
    try:
        yield
    except ServiceError as exc:
        log_refused(name)
        message = exc.message.removesuffix(".") + "."
        raise ToolError(f"{message} {_NEXT_STEP.get(exc.code, '')}".strip()) from None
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
