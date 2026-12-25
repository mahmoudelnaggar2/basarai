"""A Brand's history, on the web and over /mcp."""

from itertools import chain

import pytest

from app.config import settings
from app.services.error_mapping import ERROR_USER_MESSAGES
from tests.conftest import MISSING_BRAND_ID, NEW_BRAND_ID, OLD_BRAND_ID, OTHER_BRAND_ID
from tests.mcp_client import call_tool, published_tool, tool_error

STORAGE = f"{settings.SUPABASE_URL}/storage/v1/object/public/brand-assets"


def make_id(number):
    return f"cccccccc-0000-0000-0000-{number:012}"


@pytest.fixture
def add(supabase):
    """Add a finished Generation, each one newer than the last."""

    def add(**overrides):
        number = len(supabase.generations) + 1
        brand_id = overrides.get("brand_id", OLD_BRAND_ID)
        failed = overrides.get("status") == "failed"
        time = f"2026-05-01T{number // 60:02}:{number % 60:02}"
        row = {
            "id": make_id(number),
            "brand_id": brand_id,
            "prompt": f"A red bike, take {number}",
            "provider": "openai",
            "model": "gpt-image-2",
            "platform_preset": "instagram_post",
            "width": 1080,
            "height": 1080,
            "logo_mode": "none",
            "status": "succeeded",
            "origin": "web",
            "image_path": None if failed else f"brands/{brand_id}/generations/{make_id(number)}.png",
            "provider_request_id": "req-private",
            "error_code": "TIMEOUT" if failed else None,
            "error_message": "Stored text" if failed else None,
            "created_at": f"{time}:00+00:00",
            "completed_at": f"{time}:30+00:00",
            **overrides,
        }
        supabase.generations.append(row)
        return row["id"]

    return add


def web_history(client, brand_id=OLD_BRAND_ID, **params):
    response = client.get(f"/brands/{brand_id}/generations", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def ids(items):
    return [item.get("id") or item["generation_id"] for item in items]


# --- The web -----------------------------------------------------------------


def test_the_web_response(web, add):
    good = add(prompt="x" * 200)
    bad = add(status="failed", provider="gemini", model="gemini-3-pro-image-preview")

    page = web_history(web)

    shared = {
        "platform_preset": "instagram_post",
        "width": 1080,
        "height": 1080,
        "logo_mode": "none",
        "origin": "web",
    }
    assert page == {
        "items": [
            {
                "id": bad,
                "prompt_excerpt": "A red bike, take 2",
                "provider": "gemini",
                "model": "gemini-3-pro-image-preview",
                "status": "failed",
                "image_url": None,
                "error_message": "Stored text",
                "created_at": "2026-05-01T00:02:00Z",
                "completed_at": "2026-05-01T00:02:30Z",
                **shared,
            },
            {
                "id": good,
                "prompt_excerpt": "x" * 119 + "…",
                "provider": "openai",
                "model": "gpt-image-2",
                "status": "succeeded",
                "image_url": f"{STORAGE}/brands/{OLD_BRAND_ID}/generations/{good}.png",
                "error_message": None,
                "created_at": "2026-05-01T00:01:00Z",
                "completed_at": "2026-05-01T00:01:30Z",
                **shared,
            },
        ],
        "next_cursor": None,
        "page_size": 24,
    }


def walk_pages(get_page):
    """Every page's IDs, following the cursors to the end."""
    pages, cursor = [], None
    while True:
        items, cursor = get_page(cursor)
        pages.append(ids(items))
        if cursor is None:
            return pages
        assert len(pages) < 10


def web_pages(client, **filters):
    def get_page(cursor):
        page = web_history(client, **filters, **({"cursor": cursor} if cursor else {}))
        return page["items"], page["next_cursor"]

    return walk_pages(get_page)


def test_web_pages_cover_everything_once_newest_first(web, add):
    everything = [add() for _ in range(23)]
    # Made at the same moment, across the end of the first page.
    everything += [add(created_at="2026-04-01T00:00:00+00:00") for _ in range(5)]
    everything += [add(created_at="2026-03-01T00:00:00+00:00") for _ in range(22)]

    pages = web_pages(web)

    assert [len(page) for page in pages] == [24, 24, 2]
    same_moment = everything[23:28]
    oldest = everything[28:]
    assert list(chain.from_iterable(pages)) == everything[:23][::-1] + same_moment[::-1] + oldest[::-1]


def test_a_full_last_page_has_no_next(web, add):
    for _ in range(24):
        add()

    assert [len(page) for page in web_pages(web)] == [24]


def add_a_mix(add):
    """Failed and succeeded, for both Providers, 30 of each pair."""
    added = {}
    for _ in range(30):
        for provider in ("openai", "gemini"):
            for status in ("succeeded", "failed"):
                added.setdefault((provider, status), []).append(
                    add(provider=provider, status=status)
                )
    return added


FILTERS = [
    {"provider": "gemini"},
    {"status": "failed"},
    {"provider": "openai", "status": "succeeded"},
]


def expected_ids(added, provider=None, status=None):
    matching = [
        generation_id
        for (its_provider, its_status), generation_ids in added.items()
        if provider in (None, its_provider) and status in (None, its_status)
        for generation_id in generation_ids
    ]
    return sorted(matching, reverse=True)


@pytest.mark.parametrize("filters", FILTERS)
def test_web_filters_hold_on_every_page(web, add, filters):
    added = add_a_mix(add)

    pages = web_pages(web, **filters)

    assert len(pages) > 1
    assert list(chain.from_iterable(pages)) == expected_ids(added, **filters)


def test_web_history_has_only_the_brands_finished_generations(web, add):
    mine = add()
    add(brand_id=NEW_BRAND_ID)
    add(status="pending", image_path=None, completed_at=None)
    add(status="processing", image_path=None, completed_at=None)

    assert ids(web_history(web)["items"]) == [mine]


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"provider": "midjourney"}, "Invalid provider filter: midjourney"),
        ({"status": "pending"}, "Invalid status filter: pending"),
        ({"cursor": "nonsense"}, "Invalid cursor"),
    ],
)
def test_the_web_refuses_unknown_filters_and_cursors(web, add, params, message):
    response = web.get(f"/brands/{OLD_BRAND_ID}/generations", params=params)

    assert response.status_code == 400
    error = response.json()["error"]
    assert (error["code"], error["message"]) == ("VALIDATION_ERROR", message)


def test_the_web_never_shows_another_users_history(web, add):
    add(brand_id=OTHER_BRAND_ID)

    answers = [
        web.get(f"/brands/{brand_id}/generations") for brand_id in (OTHER_BRAND_ID, MISSING_BRAND_ID)
    ]

    assert [answer.status_code for answer in answers] == [404, 404]
    assert {answer.json()["error"]["code"] for answer in answers} == {"BRAND_NOT_FOUND"}


def test_the_web_says_which_generations_an_agent_made(web, add):
    by_agent = add(origin="agent")
    by_web = add()

    assert [item["origin"] for item in web_history(web)["items"]] == ["web", "agent"]
    for generation_id, origin in ((by_agent, "agent"), (by_web, "web")):
        detail = web.get(f"/brands/{OLD_BRAND_ID}/generations/{generation_id}").json()
        assert detail["origin"] == origin


def test_history_works_before_the_origin_migration(web, supabase, add):
    generation_id = add()
    del supabase.generations[0]["origin"]

    assert [item["origin"] for item in web_history(web)["items"]] == ["web"]
    detail = web.get(f"/brands/{OLD_BRAND_ID}/generations/{generation_id}")
    assert (detail.status_code, detail.json()["origin"]) == (200, "web")
    assert [item["origin"] for item in agent_history(web)["generations"]] == ["web"]


# --- Agents ------------------------------------------------------------------


def agent_history(client, brand_id=OLD_BRAND_ID, **arguments):
    result = call_tool(client, "list_history", {"brand_id": brand_id, **arguments})
    assert not result["isError"], result
    return result["structuredContent"]


def test_what_an_agent_sees(agent, add):
    prompt = "x" * 200
    good = add(prompt=prompt, origin="agent")
    bad = add(status="failed", provider="gemini")

    result = call_tool(agent, "list_history", {"brand_id": OLD_BRAND_ID})

    shared = {"platform_preset": "instagram_post", "width": 1080, "height": 1080}
    assert result["structuredContent"] == {
        "generations": [
            {
                "generation_id": bad,
                "prompt": "A red bike, take 2",
                "provider": "gemini",
                "logo_mode": "none",
                "status": "failed",
                "image_url": None,
                "failure_reason": ERROR_USER_MESSAGES["TIMEOUT"],
                "origin": "web",
                "created_at": "2026-05-01T00:02:00Z",
                "completed_at": "2026-05-01T00:02:30Z",
                **shared,
            },
            {
                "generation_id": good,
                # Whole, unlike the web's excerpt, so an Agent can build on it.
                "prompt": prompt,
                "provider": "openai",
                "logo_mode": "none",
                "status": "succeeded",
                "image_url": f"{STORAGE}/brands/{OLD_BRAND_ID}/generations/{good}.png",
                "failure_reason": None,
                "origin": "agent",
                "created_at": "2026-05-01T00:01:00Z",
                "completed_at": "2026-05-01T00:01:30Z",
                **shared,
            },
        ],
        "next_cursor": None,
    }
    assert [block["type"] for block in result["content"]] == ["text"]
    assert "Stored text" not in str(result)
    assert "req-private" not in str(result)


def test_an_unknown_failure_has_a_safe_reason(agent, add):
    add(status="failed", error_code="INTERNAL_ERROR", error_message="secret detail")

    [item] = agent_history(agent)["generations"]

    assert item["failure_reason"] == "Something went wrong in Basar."


@pytest.mark.parametrize("filters", [{}, *FILTERS])
def test_agents_and_the_web_see_the_same_history(web, add, filters):
    added = add_a_mix(add)

    def get_page(cursor):
        page = agent_history(web, **filters, **({"cursor": cursor} if cursor else {}))
        return page["generations"], page["next_cursor"]

    pages = walk_pages(get_page)

    assert pages == web_pages(web, **filters)
    assert list(chain.from_iterable(pages)) == expected_ids(added, **filters)


def test_agents_see_only_finished_generations(agent, add):
    mine = add()
    add(brand_id=NEW_BRAND_ID)
    add(status="processing", image_path=None, completed_at=None)

    assert ids(agent_history(agent)["generations"]) == [mine]


def test_agents_see_interrupted_generations_as_failed(agent, supabase, add):
    """Created in May, so long past the five minutes."""
    interrupted = add(status="processing", origin="agent", image_path=None, completed_at=None)

    [item] = agent_history(agent, status="failed")["generations"]

    assert (item["generation_id"], item["status"]) == (interrupted, "failed")
    assert item["failure_reason"] == ERROR_USER_MESSAGES["INTERRUPTED"]


def test_an_empty_history(agent):
    assert agent_history(agent) == {"generations": [], "next_cursor": None}


@pytest.mark.parametrize("cursor", ["nonsense", "é", "bnVsbA=="])
def test_an_unknown_cursor_tells_the_agent_what_to_do(agent, add, cursor):
    result = call_tool(agent, "list_history", {"brand_id": OLD_BRAND_ID, "cursor": cursor})

    assert tool_error(result) == (
        "Invalid cursor. Use next_cursor from the last page, with the same filters, "
        "or leave it out to start again."
    )


@pytest.mark.parametrize("arguments", [{"provider": "midjourney"}, {"status": "pending"}])
def test_agents_can_only_use_known_filters(agent, supabase, arguments):
    result = call_tool(agent, "list_history", {"brand_id": OLD_BRAND_ID, **arguments})

    assert "Nothing was done. Fix this and try again" in tool_error(result)
    assert set(supabase.queries) == {("select", "profiles")}


def test_the_input_definition_lists_the_filters(agent):
    schema = published_tool(agent, "list_history")["inputSchema"]

    assert schema["required"] == ["brand_id"]
    text = str(schema)
    for choice in ("openai", "gemini", "succeeded", "failed"):
        assert choice in text
    assert "pending" not in text


def test_reading_history_never_holds_up_other_requests(web, supabase, add):
    add()
    supabase.calls_on_event_loop.clear()

    web_history(web)
    agent_history(web)

    assert supabase.calls_on_event_loop
    assert not any(supabase.calls_on_event_loop)
