"""The daily limit on Agent Generations, over /mcp and the web endpoints."""

import re
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings, settings
from tests.conftest import NEW_BRAND_ID, OLD_BRAND_ID, OTHER_BRAND_ID
from tests.generation_client import finished, provider_key, start, started
from tests.mcp_client import OTHER_TOKEN, call_tool, tool_error

MIGRATIONS = Path(__file__).resolve().parents[2] / "supabase" / "migrations"


@pytest.fixture(autouse=True)
def limit_of_two(monkeypatch):
    monkeypatch.setattr(settings, "AGENT_DAILY_GENERATION_LIMIT", 2, raising=False)


@pytest.fixture(autouse=True)
def every_brand_has_a_key(supabase, providers):
    supabase.tables["provider_keys"] += [
        provider_key("openai", NEW_BRAND_ID),
        provider_key("openai", OTHER_BRAND_ID),
    ]


def use_up_the_limit(client, supabase):
    ids = [started(client), started(client)]
    for generation_id in ids:
        finished(client, generation_id)
    assert len(supabase.usage) == 2
    return ids


def refusal(client, **overrides):
    result = start(client, **overrides)
    assert result["isError"], result
    return tool_error(result)


def test_at_the_limit_the_agent_is_told_when_it_can_generate_again(agent, supabase, providers):
    use_up_the_limit(agent, supabase)
    first_use = min(row["used_at"] for row in supabase.usage)
    calls = len(providers.calls)

    message = refusal(agent)

    assert "limit of 2 Agent Generations in 24 hours" in message
    stated = re.search(r"again from (\d{4}-\d\d-\d\d \d\d:\d\d) UTC", message)
    again = datetime.strptime(stated[1] + " +0000", "%Y-%m-%d %H:%M %z")
    # Rounded up, so an Agent that waits until then isn't refused again.
    assert timedelta(0) <= again - (first_use + timedelta(hours=24)) < timedelta(minutes=1)
    assert "web" in message
    assert len(supabase.generations) == 2
    assert len(supabase.usage) == 2
    assert len(providers.calls) == calls


def test_the_limit_covers_all_the_users_brands(agent, supabase, providers):
    started(agent, brand_id=OLD_BRAND_ID)
    started(agent, brand_id=NEW_BRAND_ID)

    for brand_id in (OLD_BRAND_ID, NEW_BRAND_ID):
        assert "limit" in refusal(agent, brand_id=brand_id)


def test_each_user_has_their_own_limit(agent, supabase, providers):
    use_up_the_limit(agent, supabase)

    result = call_tool(
        agent,
        "start_generation",
        {
            "brand_id": OTHER_BRAND_ID,
            "prompt": "A red bike",
            "platform_preset": "instagram_post",
            "provider": "openai",
        },
        token=OTHER_TOKEN,
    )

    assert not result["isError"], result


def test_allowance_comes_back_one_use_at_a_time(agent, supabase, providers):
    started(agent)
    supabase.pass_time(hours=12)
    started(agent)
    supabase.pass_time(hours=11, minutes=55)
    assert "limit" in refusal(agent)

    supabase.pass_time(minutes=5)

    started(agent)
    assert "limit" in refusal(agent)


def test_failed_generations_count(agent, supabase, providers):
    providers.openai_response = httpx.Response(500, json={})
    ids = [started(agent), started(agent)]
    for generation_id in ids:
        assert finished(agent, generation_id)["structuredContent"]["status"] == "failed"

    assert "limit" in refusal(agent)


def test_refused_requests_do_not_count(agent, supabase, providers):
    refused = [
        {"platform_preset": None},
        {"provider": None},
        {"brand_id": OTHER_BRAND_ID},
        {"brand_id": NEW_BRAND_ID, "logo_mode": "watermark"},
        {"brand_id": NEW_BRAND_ID, "provider": "gemini"},
    ]
    for overrides in refused:
        assert "limit" not in refusal(agent, **overrides)

    assert supabase.usage == []
    use_up_the_limit(agent, supabase)


def test_deleting_generations_or_the_brand_frees_nothing(web, supabase, providers):
    for generation_id in use_up_the_limit(web, supabase):
        deleted = web.delete(f"/brands/{OLD_BRAND_ID}/generations/{generation_id}")
        assert deleted.status_code == 204
    assert supabase.generations == []
    assert "limit" in refusal(web)

    deleted = web.request(
        "DELETE", f"/brands/{OLD_BRAND_ID}", json={"confirm_name": "Old Brand"}
    )

    assert deleted.status_code == 204
    assert "limit" in refusal(web, brand_id=NEW_BRAND_ID)


def web_generate(client):
    return client.post(
        f"/brands/{OLD_BRAND_ID}/generate",
        json={
            "prompt": "A red bike",
            "provider": "openai",
            "platform_preset": "instagram_post",
        },
    ).status_code


def test_the_web_neither_counts_nor_is_blocked(web, supabase, providers):
    assert [web_generate(web) for _ in range(3)] == [200, 200, 200]
    assert supabase.usage == []

    use_up_the_limit(web, supabase)

    assert web_generate(web) == 200


def test_the_web_works_before_the_migration_and_agents_fail_safely(web, supabase, providers):
    supabase.has_agent_limit = False

    assert web_generate(web) == 200
    calls = len(providers.calls)
    assert "Something went wrong in Basar" in refusal(web)
    assert len(providers.calls) == calls


def test_a_limit_of_zero_stops_agents_only(web, supabase, providers, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_DAILY_GENERATION_LIMIT", 0)

    message = refusal(web)

    assert "turned off" in message
    assert supabase.generations == []
    assert web_generate(web) == 200


def make_settings(**values):
    return Settings(
        _env_file=None,
        SUPABASE_URL="https://db.example.com",
        SUPABASE_SECRET_KEY="private-value",
        CLERK_ISSUER="https://clerk.example.com",
        CLERK_AUTHORIZED_PARTIES="https://basar.example.com",
        **values,
    )


def test_the_limit_is_50_unless_set(monkeypatch):
    monkeypatch.delenv("AGENT_DAILY_GENERATION_LIMIT", raising=False)
    assert make_settings().AGENT_DAILY_GENERATION_LIMIT == 50
    monkeypatch.setenv("AGENT_DAILY_GENERATION_LIMIT", "7")
    assert make_settings().AGENT_DAILY_GENERATION_LIMIT == 7


@pytest.mark.parametrize("value", ["-1", "", "many", "2.5", "99999999999"])
def test_an_unusable_limit_stops_startup(value):
    with pytest.raises(ValidationError, match="AGENT_DAILY_GENERATION_LIMIT") as error:
        make_settings(AGENT_DAILY_GENERATION_LIMIT=value)
    assert "private-value" not in str(error.value)


def test_every_table_has_rls_enabled():
    sql = "\n".join(path.read_text(encoding="utf-8") for path in MIGRATIONS.glob("*.sql"))
    created = set(re.findall(r"CREATE TABLE (?:IF NOT EXISTS )?(?:public\.)?(\w+)", sql))
    secured = set(re.findall(r"ALTER TABLE (?:public\.)?(\w+) ENABLE ROW LEVEL SECURITY", sql))

    assert "agent_generation_usage" in created
    assert created <= secured


def test_only_the_backend_can_call_the_limit_function():
    sql = (MIGRATIONS / "00019_agent_generation_limit.sql").read_text(encoding="utf-8")

    assert (
        "REVOKE EXECUTE ON FUNCTION public.create_agent_generation "
        "FROM public, anon, authenticated;"
    ) in sql
    assert "SET search_path = ''" in sql
