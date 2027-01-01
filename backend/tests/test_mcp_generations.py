"""Making Generations over /mcp, as an Agent sees it.

Real MCP requests go through the FastAPI app. Only Clerk's token check,
Supabase and the Providers' own APIs are faked.
"""

import asyncio
import base64
import functools
import io
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from google import genai
from PIL import Image

from app.config import settings
from app.core.supabase import get_service_client
from app.main import app
from app.models.generation import (
    GenerateRequest,
    GenerationOriginEnum,
    LogoModeEnum,
    PlatformPresetEnum,
)
from app.services import background, generation
from tests.conftest import NEW_BRAND_ID, OLD_BRAND_ID, OTHER_BRAND_ID, USER_ID
from tests.mcp_client import OTHER_TOKEN, call_tool, published_tool, tool_error
from tests.test_generate_endpoint import FakeProviders, png

PROMPT = "A quiet reading corner"
SITE = "https://basar.example.com"
LOGO_PATH = f"brands/{OLD_BRAND_ID}/logo.png"
MISSING_ID = "cccccccc-0000-0000-0000-00000000dead"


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


@pytest.fixture
def providers(clerk, supabase, monkeypatch):
    """Both Providers, with an active key for each on the Old Brand."""
    fake = HeldProviders(supabase)

    async def handle(request):
        if request.url.host == "api.clerk.com":
            return clerk.handle(request)
        return await fake.handle_openai(request)

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(handle)),
    )
    monkeypatch.setattr(genai, "Client", fake.gemini_client)
    supabase.tables["provider_keys"] = [provider_key("openai"), provider_key("gemini")]
    supabase.vault = {"vault-openai": "openai-test-secret", "vault-gemini": "gemini-test-secret"}
    supabase.files[LOGO_PATH] = png((40, 40), (0, 0, 255))
    yield fake
    fake.answer.set()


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


both_providers = pytest.mark.parametrize(
    ("provider", "model"),
    [("openai", "gpt-image-2"), ("gemini", "gemini-3-pro-image-preview")],
)


# --- Success -----------------------------------------------------------------


@both_providers
def test_an_agent_gets_an_id_at_once_and_the_image_later(
    agent, supabase, providers, provider, model
):
    providers.answer.clear()

    result = start(agent, provider=provider)

    # The Provider hasn't answered, and the Agent's request is already over.
    assert not result["isError"]
    [row] = supabase.generations
    assert result["structuredContent"] == {
        "generation_id": row["id"],
        "status": "pending",
        "provider": provider,
        "platform_preset": "instagram_story",
        "width": 1080,
        "height": 1920,
    }
    waiting = check(agent, row["id"])
    assert waiting["structuredContent"]["status"] in ("pending", "processing")
    assert waiting["structuredContent"]["image_url"] is None
    assert images(waiting) == []

    providers.answer.set()
    done = finished(agent, row["id"])

    path = f"brands/{OLD_BRAND_ID}/generations/{row['id']}.png"
    outcome = done["structuredContent"]
    assert outcome["status"] == "succeeded"
    assert outcome["image_url"] == (
        f"{settings.SUPABASE_URL}/storage/v1/object/public/brand-assets/{path}"
    )
    assert outcome["failure_reason"] is None
    assert Image.open(io.BytesIO(supabase.files[path])).format == "PNG"
    [call] = providers.calls
    assert (call.provider, call.model, call.secret) == (provider, model, f"{provider}-test-secret")


def test_the_agent_sees_a_small_preview_that_is_never_stored(agent, supabase, providers):
    generation_id = started(agent)
    result = finished(agent, generation_id)
    files = set(supabase.files)
    writes = len(supabase.writes)

    for answer in (result, check(agent, generation_id)):
        [image] = images(answer)
        assert image["mimeType"] == "image/jpeg"
        preview = Image.open(io.BytesIO(base64.b64decode(image["data"])))
        assert (preview.format, preview.size) == ("JPEG", (288, 512))
        # The words come too, for Agents that read only the content.
        [text] = [block["text"] for block in answer["content"] if block["type"] == "text"]
        assert json.loads(text) == answer["structuredContent"]

    assert set(supabase.files) == files
    assert files == {LOGO_PATH, f"brands/{OLD_BRAND_ID}/generations/{generation_id}.png"}
    assert len(supabase.writes) == writes


def test_transparent_parts_of_a_preview_are_white(agent, supabase, providers):
    out = io.BytesIO()
    Image.new("RGBA", (90, 160), (0, 0, 0, 0)).save(out, format="PNG")
    providers.image = out.getvalue()

    [image] = images(finished(agent, started(agent)))

    preview = Image.open(io.BytesIO(base64.b64decode(image["data"])))
    assert min(preview.getpixel((10, 10))) > 250


@pytest.mark.parametrize("stored", [None, b"not an image"])
def test_without_a_preview_the_agent_still_gets_the_link(agent, supabase, providers, stored):
    generation_id = started(agent)
    finished(agent, generation_id)
    path = f"brands/{OLD_BRAND_ID}/generations/{generation_id}.png"
    if stored is None:
        del supabase.files[path]
    else:
        supabase.files[path] = stored

    result = check(agent, generation_id)

    assert not result["isError"]
    assert result["structuredContent"]["status"] == "succeeded"
    assert result["structuredContent"]["image_url"].endswith(path)
    assert images(result) == []
    assert supabase.generations[0]["status"] == "succeeded"


def test_one_call_makes_one_image(agent, supabase, providers):
    finished(agent, started(agent))
    finished(agent, started(agent))

    assert len(supabase.generations) == len(providers.calls) == 2
    assert [call.count for call in providers.calls] == [1, 1]


def test_the_origin_is_recorded(web, supabase, providers):
    finished(web, started(web))
    response = web.post(
        f"/brands/{OLD_BRAND_ID}/generate",
        json={"prompt": PROMPT, "provider": "openai", "platform_preset": "instagram_post"},
    )

    assert response.status_code == 200
    assert [row["origin"] for row in supabase.generations] == ["agent", "web"]


def test_an_agent_generation_matches_the_webs(web, supabase, providers):
    """Same Brand Kit, prompt, size and logo handling."""
    request = {"platform_preset": "facebook_post", "logo_mode": "both"}
    finished(web, started(web, **request))
    response = web.post(
        f"/brands/{OLD_BRAND_ID}/generate",
        json={"prompt": PROMPT, "provider": "openai", **request},
    )

    assert response.status_code == 200
    by_agent, by_web = providers.calls
    assert by_agent.prompt == by_web.prompt
    assert "Target audience: Tea lovers" in by_agent.prompt
    first, second = supabase.generations
    different = {"id", "origin", "image_path", "created_at", "updated_at", "completed_at"}
    assert {k: v for k, v in first.items() if k not in different} == {
        k: v for k, v in second.items() if k not in different
    }
    assert supabase.files[first["image_path"]] == supabase.files[second["image_path"]]


def test_an_incomplete_brand_kit_does_not_block(agent, supabase, providers):
    supabase.tables["brand_kits"][0].update(status="in_progress", colors=[])

    assert finished(agent, started(agent))["structuredContent"]["status"] == "succeeded"
    assert "Tea lovers" not in providers.calls[0].prompt


# --- Refused before anything is created ---------------------------------------


def assert_nothing_started(supabase, providers):
    assert supabase.generations == []
    assert supabase.writes == []
    assert providers.calls == []


def test_the_only_active_provider_is_used(agent, supabase, providers):
    supabase.tables["provider_keys"] = [
        {**provider_key("openai"), "is_active": False},
        provider_key("gemini"),
        provider_key("openai", NEW_BRAND_ID),
    ]

    result = start(agent, provider=None)

    assert result["structuredContent"]["provider"] == "gemini"
    finished(agent, result["structuredContent"]["generation_id"])
    assert [call.provider for call in providers.calls] == ["gemini"]


def test_with_two_active_providers_the_user_is_asked(agent, supabase, providers):
    assert tool_error(start(agent, provider=None)) == (
        "This Brand can use both openai and gemini. "
        "Ask the User which one to use, then give it as provider."
    )
    assert_nothing_started(supabase, providers)


@pytest.mark.parametrize(
    ("provider", "message"),
    [
        (None, "This Brand has no active Provider Key."),
        (
            "openai",
            "No active openai key for this brand. Add or activate a key on the Keys page.",
        ),
    ],
)
def test_without_a_key_the_agent_gets_the_keys_page(
    agent, supabase, providers, provider, message
):
    supabase.tables["provider_keys"].clear()

    assert tool_error(start(agent, provider=provider)) == (
        f"{message} Send the User to {SITE}/{OLD_BRAND_ID}/keys to add one. "
        "Never ask for the key itself."
    )
    assert_nothing_started(supabase, providers)


@pytest.mark.parametrize("logo_mode", ["watermark", "both"])
def test_a_logo_mode_that_needs_a_missing_logo(agent, supabase, providers, logo_mode):
    supabase.tables["provider_keys"] = [provider_key("openai", NEW_BRAND_ID)]

    result = start(agent, brand_id=NEW_BRAND_ID, logo_mode=logo_mode)

    assert tool_error(result) == (
        "This logo mode requires an uploaded brand logo. "
        "Please upload a logo on the Settings page. "
        f"The User can do that at {SITE}/{NEW_BRAND_ID}/settings, or you can use logo_mode none."
    )
    assert_nothing_started(supabase, providers)


@pytest.mark.parametrize("provider", ["openai", None])
def test_another_users_brand_is_refused_before_anything_else(
    agent, supabase, providers, provider
):
    result = start(agent, brand_id=OTHER_BRAND_ID, provider=provider, logo_mode="both")

    assert tool_error(result).startswith("Brand not found.")
    assert_nothing_started(supabase, providers)


@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        ({"platform_preset": None}, "platform_preset: Field required"),
        ({"platform_preset": "billboard"}, "platform_preset: Input should be 'instagram_post'"),
        ({"logo_mode": "huge"}, "logo_mode: Input should be 'none', 'prompt', 'watermark' or"),
        ({"provider": "midjourney"}, "provider: Input should be 'openai' or 'gemini'"),
        ({"prompt": "  a  "}, "prompt: Prompt must be at least 3 characters after trimming"),
        ({"prompt": "x" * 4001}, "prompt: String should have at most 4000 characters"),
    ],
)
def test_invalid_input(agent, supabase, providers, overrides, problem):
    assert problem in tool_error(start(agent, **overrides))
    assert_nothing_started(supabase, providers)


def test_the_input_definition_lists_the_choices(agent):
    tool = published_tool(agent, "start_generation")
    schema = tool["inputSchema"]
    text = json.dumps(schema)
    description = " ".join(tool["description"].split())

    assert set(schema["required"]) == {"brand_id", "prompt", "platform_preset"}
    assert "default" not in schema["properties"]["platform_preset"]
    assert json.dumps([preset.value for preset in PlatformPresetEnum]) in text
    assert json.dumps([mode.value for mode in LogoModeEnum]) in text
    assert "ask the User which platform" in description
    assert "Never ask for a Provider Key" in description


# --- Failures ----------------------------------------------------------------


def assert_failed(result, reason):
    outcome = result["structuredContent"]
    assert not result["isError"]
    assert (outcome["status"], outcome["failure_reason"]) == ("failed", reason)
    assert outcome["image_url"] is None
    assert images(result) == []


@pytest.mark.parametrize("provider", ["openai", "gemini"])
def test_a_provider_failure_gives_a_clear_reason(agent, providers, provider):
    providers.openai_response = httpx.Response(503, text="internal detail")
    providers.gemini_error = ValueError("internal detail")

    result = finished(agent, started(agent, provider=provider))

    assert_failed(result, "The provider service is temporarily unavailable. Please try again.")


@pytest.mark.parametrize("provider", ["openai", "gemini"])
def test_a_timeout_gives_a_clear_reason(agent, providers, monkeypatch, provider):
    monkeypatch.setattr(generation, "PROVIDER_TIMEOUT_SECONDS", 0.1)
    providers.hang = True

    result = finished(agent, started(agent, provider=provider))

    assert_failed(result, "The request took too long to complete. Please try again.")


def test_an_error_before_the_provider_call_is_recorded(agent, supabase, providers):
    supabase.vault.clear()

    result = finished(agent, started(agent))

    assert_failed(result, "Something went wrong in Basar.")
    assert providers.calls == []


def test_an_error_after_the_provider_call_is_recorded(agent, supabase, providers):
    def fail():
        raise RuntimeError("internal detail")

    supabase.before_upload = fail

    assert_failed(finished(agent, started(agent)), "Something went wrong in Basar.")


def test_a_stored_message_is_never_shown_as_it_is(agent, supabase, providers):
    generation_id = started(agent)
    finished(agent, generation_id)
    supabase.generations[0].update(
        status="failed", image_path=None, error_code="ODD", error_message="internal detail"
    )

    assert_failed(check(agent, generation_id), "Something went wrong in Basar.")


def test_when_the_generation_cannot_be_saved_nothing_runs(agent, supabase, providers):
    def fail():
        raise RuntimeError("internal detail")

    supabase.before_write = fail

    assert "Something went wrong in Basar" in tool_error(start(agent))
    assert providers.calls == []


# --- Not found ---------------------------------------------------------------


def test_another_users_generation_looks_exactly_like_a_missing_one(agent, providers):
    generation_id = started(agent)
    finished(agent, generation_id)

    others = check(agent, generation_id, token=OTHER_TOKEN)
    missing = check(agent, MISSING_ID)

    assert others == missing
    assert tool_error(others) == (
        "Generation not found. Use the generation_id that start_generation returned."
    )


@pytest.mark.parametrize("generation_id", ["", "latest", 7, None])
def test_an_invalid_generation_id(agent, generation_id):
    assert tool_error(check(agent, generation_id)) == (
        "Nothing was done. Fix this and try again: generation_id: "
        "Not a Generation ID. Use the one start_generation returned"
    )


# --- Running in the background -------------------------------------------------


def prepared_request():
    return generation.prepare_generation(
        UUID(OLD_BRAND_ID),
        USER_ID,
        GenerateRequest(prompt=PROMPT, provider="openai", platform_preset="instagram_post"),
    )


def test_an_agent_that_leaves_while_starting_does_not_stop_the_generation(supabase, monkeypatch):
    """Its request is cancelled just as the row is being saved."""
    supabase.tables["provider_keys"] = [provider_key("openai")]
    saving, save = threading.Event(), threading.Event()

    def hold():
        saving.set()
        assert save.wait(5)

    ran = []

    async def run(generation_id, prepared):
        ran.append(str(generation_id))

    monkeypatch.setattr(generation, "run_generation", run)
    supabase.before_write = hold

    async def leave_early():
        request = asyncio.create_task(generation.start_generation(prepared_request(), GenerationOriginEnum.agent))
        await asyncio.to_thread(saving.wait, 5)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        save.set()
        await background.finish_or_stop(5)

    asyncio.run(leave_early())

    assert ran == [row["id"] for row in supabase.generations]
    assert len(ran) == 1


def test_on_shutdown_a_generation_about_to_finish_is_saved(supabase, providers):
    providers.answer.clear()
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        started(client)
        threading.Timer(0.2, providers.answer.set).start()

    assert [row["status"] for row in supabase.generations] == ["succeeded"]


def test_shutdown_does_not_wait_for_a_slow_provider(supabase, providers, monkeypatch):
    monkeypatch.setattr("app.main.SHUTDOWN_GRACE_SECONDS", 0.2)
    providers.answer.clear()
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        started(client)
        begun = time.monotonic()

    assert time.monotonic() - begun < 3
    # Left unfinished on purpose: only the Provider knows if it was charged.
    assert supabase.generations[0]["status"] in ("pending", "processing")


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("fails", [False, True])
def test_a_running_generation_never_holds_up_the_event_loop(
    web, supabase, providers, provider, fails
):
    """Any call made on the event loop would freeze every other request meanwhile."""
    if fails:
        providers.openai_response = httpx.Response(503)
        providers.gemini_error = ValueError()
    request = {"provider": provider, "platform_preset": "instagram_post", "logo_mode": "both"}

    finished(web, started(web, **request))
    web.post(f"/brands/{OLD_BRAND_ID}/generate", json={"prompt": PROMPT, **request})

    assert len(supabase.generations) == 2
    assert len(supabase.calls_on_event_loop) > 10
    assert not any(supabase.calls_on_event_loop)


@pytest.mark.parametrize("origin", ["web", "agent"])
def test_other_requests_are_answered_while_an_image_is_stored(web, supabase, providers, origin):
    storing, store = threading.Event(), threading.Event()

    def hold():
        storing.set()
        store.wait(5)

    supabase.before_upload = hold
    request = {"prompt": PROMPT, "provider": "openai", "platform_preset": "instagram_post"}
    if origin == "agent":
        making = threading.Thread(target=started, args=(web,))
    else:
        making = threading.Thread(
            target=web.post, args=(f"/brands/{OLD_BRAND_ID}/generate",), kwargs={"json": request}
        )
    making.start()
    assert storing.wait(5)

    begun = time.monotonic()
    assert web.get("/health").status_code == 200
    waited = time.monotonic() - begun
    store.set()
    making.join()

    assert waited < 2


def test_the_shared_supabase_client_is_safe_to_use_from_many_threads():
    """httpx breaks when threads share an HTTP/2 connection, Supabase's default."""
    get_service_client.cache_clear()
    try:
        client = get_service_client()
        for session in (client.postgrest.session, client.storage.session):
            assert session._transport._pool._http2 is False
            assert session.timeout == httpx.Timeout(30)
    finally:
        get_service_client.cache_clear()


# --- Logs --------------------------------------------------------------------


def test_logs_name_the_generation_but_never_the_prompt_or_keys(
    agent, supabase, providers, caplog
):
    caplog.set_level(logging.INFO)

    good = started(agent)
    finished(agent, good)

    def fail():
        # Real database errors can quote the whole row.
        raise RuntimeError(f"Failing row contains ({PROMPT})")

    supabase.before_upload = fail
    bad = started(agent)
    finished(agent, bad)
    supabase.before_upload = None
    providers.openai_response = httpx.Response(
        401,
        json={"error": {"code": "invalid_api_key", "message": f"Bad key openai-test, {PROMPT}"}},
    )
    refused = started(agent)
    finished(agent, refused)

    for generation_id in (good, bad, refused):
        assert generation_id in caplog.text
    assert "RuntimeError" in caplog.text
    assert "invalid_api_key" in caplog.text
    for private in (PROMPT, "openai-test", "Tea lovers", USER_ID):
        assert private not in caplog.text


def test_outcomes_are_logged_once_and_other_libraries_stay_quiet():
    """In a process of its own, because pytest changes how logging is set up."""
    script = (
        "import logging\n"
        "from fastapi.testclient import TestClient\n"
        "from app.main import app\n"
        "with TestClient(app, base_url='http://127.0.0.1:8000') as client:\n"
        "    client.post('/mcp')\n"
        "    logging.getLogger('app.services.generation').info('generation outcome')\n"
        "    logging.getLogger('some.library').info('chatter')\n"
    )

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).parents[1],
        env={**os.environ},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )

    assert result.stderr.count("mcp request") == 1
    assert result.stderr.count("generation outcome") == 1
    assert "chatter" not in result.stderr
