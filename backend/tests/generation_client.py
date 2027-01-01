"""An Agent that makes Generations, for tests, with only the Providers' own APIs faked."""

import asyncio
import threading
import time

from tests.conftest import OLD_BRAND_ID
from tests.mcp_client import call_tool
from tests.test_generate_endpoint import FakeProviders

PROMPT = "A quiet reading corner"
SITE = "https://basar.example.com"
LOGO_PATH = f"brands/{OLD_BRAND_ID}/logo.png"


class HeldProviders(FakeProviders):
    """The fake Providers, able to wait until the test lets them answer."""

    def __init__(self, supabase):
        super().__init__(supabase)
        self.answer = threading.Event()
        self.answer.set()

    async def handle_openai(self, request):
        async with asyncio.timeout(10):
            while not self.answer.is_set():
                await asyncio.sleep(0.01)
        return await super().handle_openai(request)

    def gemini_client(self, **options):
        assert self.answer.wait(10)
        return super().gemini_client(**options)


def provider_key(provider, brand_id=OLD_BRAND_ID):
    return {
        "id": f"key-{provider}-{brand_id}",
        "brand_id": brand_id,
        "provider": provider,
        "is_active": True,
        "vault_secret_id": f"vault-{provider}",
        "last_used_at": None,
    }


def start(client, brand_id=OLD_BRAND_ID, **overrides):
    arguments = {
        "brand_id": brand_id,
        "prompt": PROMPT,
        "platform_preset": "instagram_story",
        "provider": "openai",
        **overrides,
    }
    given = {name: value for name, value in arguments.items() if value is not None}
    return call_tool(client, "start_generation", given)


def started(client, **overrides):
    result = start(client, **overrides)
    assert not result["isError"], result
    return result["structuredContent"]["generation_id"]


def check(client, generation_id, **options):
    return call_tool(client, "check_generation", {"generation_id": generation_id}, **options)


def finished(client, generation_id):
    """Check until the Generation is over, as an Agent would."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = check(client, generation_id)
        if result["structuredContent"]["status"] in ("succeeded", "failed"):
            return result
        time.sleep(0.02)
    raise AssertionError("The Generation never finished")


def images(result):
    return [block for block in result["content"] if block["type"] == "image"]
