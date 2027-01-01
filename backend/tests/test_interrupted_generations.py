"""Agent Generations that a restart cut off, or that finish too late.

Checked over /mcp and the web's history, as Agents and Users see them.
"""

import logging
import threading
import time
from datetime import datetime, timedelta

import httpx
import pytest

from app.services import background, generation
from tests.conftest import NEW_BRAND_ID, OLD_BRAND_ID
from tests.generation_client import LOGO_PATH, check, finished, start, started
from tests.mcp_client import OTHER_TOKEN

REASON = (
    "This Generation was interrupted before it finished. "
    "The Provider may have charged for it."
)


def until(condition):
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, "It never happened"
        time.sleep(0.01)


def let_everything_finish():
    until(lambda: not background._running)


def make_older(row, **duration):
    created_at = datetime.fromisoformat(row["created_at"]) - timedelta(**duration)
    row["created_at"] = created_at.isoformat()


@pytest.fixture
def cut_off(supabase):
    """A Generation as a restart leaves it: unfinished, with nothing running it."""

    def add(minutes_ago, **overrides):
        number = len(supabase.generations) + 1
        row = {
            "id": f"cccccccc-0000-0000-0000-{number:012}",
            "brand_id": OLD_BRAND_ID,
            "prompt": "A red bike",
            "provider": "openai",
            "model": "gpt-image-2",
            "platform_preset": "instagram_post",
            "width": 1080,
            "height": 1080,
            "logo_mode": "none",
            "status": "processing",
            "origin": "agent",
            **overrides,
        }
        supabase.table("generations").insert(row).execute()
        saved = supabase.generations[-1]
        make_older(saved, minutes=minutes_ago)
        return saved

    return add


def history(client, brand_id=OLD_BRAND_ID, **filters):
    response = client.get(f"/brands/{brand_id}/generations", params=filters)
    assert response.status_code == 200, response.text
    return response.json()["items"]


# --- Marking them ------------------------------------------------------------


@pytest.mark.parametrize("status", ["pending", "processing"])
def test_checking_marks_an_interrupted_generation_as_failed(
    agent, supabase, providers, cut_off, status
):
    row = cut_off(minutes_ago=6, status=status)

    for _ in range(2):
        outcome = check(agent, row["id"])["structuredContent"]
        assert outcome["status"] == "failed"
        assert outcome["failure_reason"] == REASON
        assert outcome["completed_at"] is not None
        assert outcome["image_url"] is None

    assert (row["status"], row["error_code"], row["image_path"]) == ("failed", "INTERRUPTED", None)
    assert len(supabase.writes) == 2  # The insert, and one change.
    assert providers.calls == []


def test_history_marks_interrupted_generations_and_shows_them(web, supabase, providers, cut_off):
    old = cut_off(minutes_ago=6)
    recent = cut_off(minutes_ago=4)
    elsewhere = cut_off(minutes_ago=6, brand_id=NEW_BRAND_ID)

    [item] = history(web)

    assert (item["id"], item["status"], item["error_message"]) == (old["id"], "failed", REASON)
    assert recent["status"] == elsewhere["status"] == "processing"
    assert [item["id"] for item in history(web, status="failed")] == [old["id"]]
    assert providers.calls == []


def test_a_generation_gets_five_minutes(agent, cut_off):
    row = cut_off(minutes_ago=4)

    assert check(agent, row["id"])["structuredContent"]["status"] == "processing"
    assert row["status"] == "processing"


def test_web_generations_are_left_alone(web, cut_off):
    row = cut_off(minutes_ago=60, origin="web")

    assert history(web) == []
    assert check(web, row["id"])["structuredContent"]["status"] == "processing"
    assert row["status"] == "processing"


def test_finished_generations_are_left_alone(web, cut_off):
    failed = cut_off(minutes_ago=60, status="failed", error_code="TIMEOUT", error_message="Slow")
    path = f"brands/{OLD_BRAND_ID}/generations/x.png"
    succeeded = cut_off(minutes_ago=60, status="succeeded", image_path=path)
    before = [dict(failed), dict(succeeded)]

    history(web)
    check(web, failed["id"])
    check(web, succeeded["id"])

    assert [failed, succeeded] == before


def test_a_generation_that_finishes_during_the_check_keeps_its_image(
    agent, supabase, cut_off
):
    row = cut_off(minutes_ago=6)
    path = f"brands/{OLD_BRAND_ID}/generations/{row['id']}.png"
    supabase.files[path] = b"image"

    def finish_first():
        row.update(status="succeeded", image_path=path, completed_at=row["created_at"])

    supabase.before_write = finish_first

    outcome = check(agent, row["id"])["structuredContent"]

    assert outcome["status"] == "succeeded"
    assert outcome["image_url"].endswith(path)
    assert path in supabase.files


def test_another_users_check_changes_nothing(agent, cut_off):
    row = cut_off(minutes_ago=6)

    assert check(agent, row["id"], token=OTHER_TOKEN)["isError"]

    assert row["status"] == "processing"


def test_a_file_stored_just_before_the_restart_is_removed(agent, supabase, cut_off):
    row = cut_off(minutes_ago=6)
    path = f"brands/{OLD_BRAND_ID}/generations/{row['id']}.png"
    supabase.files[path] = b"image"
    supabase.files[LOGO_PATH] = b"logo"

    check(agent, row["id"])

    assert set(supabase.files) == {LOGO_PATH}


def test_history_still_works_when_marking_fails(web, supabase, cut_off, caplog):
    """As before the migration that records the origin."""
    cut_off(minutes_ago=60, status="failed", error_code="TIMEOUT", error_message="Slow")

    def fail():
        raise RuntimeError("column generations.origin does not exist: A red bike")

    supabase.before_write = fail

    assert len(history(web)) == 1
    assert "RuntimeError" in caplog.text
    assert "A red bike" not in caplog.text


# --- Finishing late ----------------------------------------------------------


@pytest.fixture
def interrupted(agent, supabase, providers):
    """A Generation whose Provider is so slow that it was marked as interrupted."""
    providers.answer.clear()
    generation_id = started(agent)
    until(lambda: supabase.generations[0]["status"] == "processing")
    make_older(supabase.generations[0], minutes=6)
    assert check(agent, generation_id)["structuredContent"]["failure_reason"] == REASON
    return dict(supabase.generations[0])


def test_a_late_image_changes_nothing_and_is_removed(agent, supabase, providers, interrupted):
    providers.answer.set()
    let_everything_finish()

    assert supabase.generations == [interrupted]
    assert set(supabase.files) == {LOGO_PATH}
    assert len(providers.calls) == 1


def test_a_late_failure_changes_nothing(agent, supabase, providers, interrupted):
    providers.openai_response = httpx.Response(500, json={})
    providers.answer.set()
    let_everything_finish()

    assert supabase.generations == [interrupted]


def test_a_late_image_that_cannot_be_removed_is_logged_safely(
    agent, supabase, providers, interrupted, caplog
):
    def fail():
        raise RuntimeError("internal detail")

    supabase.before_remove = fail
    providers.answer.set()
    let_everything_finish()

    assert supabase.generations == [interrupted]
    [record] = [r for r in caplog.records if "not removed" in r.getMessage()]
    assert record.levelno == logging.ERROR
    assert interrupted["id"] in record.getMessage()
    assert "internal detail" not in caplog.text


def while_storing(supabase, client, action):
    """Start a Generation, and act when its image is stored but not yet saved."""
    storing, store = threading.Event(), threading.Event()

    def hold():
        storing.set()
        assert store.wait(10)

    supabase.before_upload = hold
    generation_id = started(client)
    assert storing.wait(10)
    try:
        action(generation_id)
    finally:
        store.set()
    let_everything_finish()
    return generation_id


def test_marked_as_interrupted_while_the_image_is_being_stored(agent, supabase, providers):
    def interrupt(generation_id):
        make_older(supabase.generations[0], minutes=6)
        check(agent, generation_id)

    while_storing(supabase, agent, interrupt)

    [row] = supabase.generations
    assert (row["status"], row["error_code"]) == ("failed", "INTERRUPTED")
    assert set(supabase.files) == {LOGO_PATH}


@pytest.mark.parametrize("deleted", ["generation", "brand"])
def test_deleted_while_the_image_is_being_stored(web, supabase, providers, deleted):
    def delete(generation_id):
        if deleted == "generation":
            response = web.delete(f"/brands/{OLD_BRAND_ID}/generations/{generation_id}")
        else:
            response = web.request(
                "DELETE", f"/brands/{OLD_BRAND_ID}", json={"confirm_name": "Old Brand"}
            )
        assert response.status_code == 204

    while_storing(supabase, web, delete)

    assert supabase.generations == []
    assert set(supabase.files) - {LOGO_PATH} == set()


def test_deleted_before_it_begins_never_reaches_the_provider(agent, supabase, providers):
    def delete_once_created():
        supabase.generations.clear()

    supabase.before_write = delete_once_created

    start(agent)
    let_everything_finish()

    assert providers.calls == []
    assert set(supabase.files) == {LOGO_PATH}


def test_an_image_whose_success_cannot_be_saved_is_removed(agent, supabase, providers):
    def fail_the_next_write():
        def fail_once():
            supabase.before_write = None
            raise RuntimeError("internal detail")

        supabase.before_write = fail_once

    supabase.before_upload = fail_the_next_write

    result = finished(agent, started(agent))
    let_everything_finish()

    assert result["structuredContent"]["status"] == "failed"
    assert set(supabase.files) == {LOGO_PATH}


def test_an_image_whose_success_was_saved_is_kept(agent, supabase, providers, monkeypatch):
    """The database saved it, but its answer was lost on the way back."""
    save = generation._save_status

    def lose_the_answer(generation_id, prepared, values):
        rows = save(generation_id, prepared, values)
        if values["status"] == "succeeded":
            raise RuntimeError("connection lost")
        return rows

    monkeypatch.setattr(generation, "_save_status", lose_the_answer)

    generation_id = started(agent)
    let_everything_finish()

    assert supabase.generations[0]["status"] == "succeeded"
    assert supabase.generations[0]["image_path"] in supabase.files
    assert check(agent, generation_id)["structuredContent"]["status"] == "succeeded"


def test_nothing_is_retried(web, supabase, providers, cut_off):
    row = cut_off(minutes_ago=6)

    check(web, row["id"])
    history(web)
    check(web, row["id"])

    assert len(supabase.generations) == 1
    assert providers.calls == []
    assert supabase.usage == []
