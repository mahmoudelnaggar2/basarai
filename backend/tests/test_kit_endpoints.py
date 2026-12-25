"""Behaviour of the web's Brand Kit endpoints, seen from outside."""

import pytest

from tests.conftest import NEW_BRAND_ID, OLD_BRAND_ID, USER_ID

EMPTY = {"tagline": None, "tone": None, "audience": None, "colors": [], "avoid_words": None}
OLD_ANSWERS = {
    "tagline": "Old but gold",
    "tone": "friendly",
    "audience": "Tea lovers",
    "colors": ["#112233"],
    "avoid_words": "cheap",
}


@pytest.fixture(autouse=True)
def signed_in(signed_in_as, supabase):
    signed_in_as(USER_ID)


def put(client, brand_id, **answers):
    return client.put(f"/brands/{brand_id}/kit", json={"answers": answers})


def test_get_a_kit(client):
    response = client.get(f"/brands/{OLD_BRAND_ID}/kit")

    assert response.status_code == 200
    assert response.json() == {
        "brand_id": OLD_BRAND_ID,
        "brand_name": "Old Brand",
        "answers": OLD_ANSWERS,
        "summary": (
            "Brand: Old Brand\nTagline: Old but gold\nTone: friendly\n"
            "Audience: Tea lovers\nColors: #112233\nAvoid: cheap"
        ),
        "status": "complete",
        "completed_at": "2026-01-02T00:00:00Z",
        "updated_at": "2026-01-03T00:00:00Z",
    }


def test_get_before_there_is_a_kit(client, supabase):
    response = client.get(f"/brands/{NEW_BRAND_ID}/kit")

    assert response.status_code == 200
    assert response.json() == {
        "brand_id": NEW_BRAND_ID,
        "brand_name": "New Brand",
        "answers": EMPTY,
        "summary": None,
        "status": "not_started",
        "completed_at": None,
        "updated_at": None,
    }
    assert supabase.writes == []


def test_the_first_save(client):
    kit = put(client, NEW_BRAND_ID, tone="formal", audience="  Lawyers ").json()

    assert kit["answers"] == {**EMPTY, "tone": "formal", "audience": "Lawyers"}
    assert (kit["status"], kit["completed_at"]) == ("in_progress", None)
    assert kit["summary"] == (
        "Brand: New Brand\nTagline: None specified\nTone: formal\n"
        "Audience: Lawyers\nColors: None specified\nAvoid: None specified"
    )
    assert client.get(f"/brands/{NEW_BRAND_ID}/kit").json() == kit


def test_completing_a_kit(client):
    kit = put(client, NEW_BRAND_ID, tone="formal", audience="Lawyers", colors=["#abcdef"]).json()

    assert kit["answers"]["colors"] == ["#ABCDEF"]
    assert kit["status"] == "complete"
    assert kit["completed_at"] is not None


def test_a_save_replaces_every_answer(client):
    kit = put(client, OLD_BRAND_ID, tagline="Only this").json()

    assert kit["answers"] == {**EMPTY, "tagline": "Only this"}
    assert (kit["status"], kit["completed_at"]) == ("in_progress", None)


def test_a_kit_that_stays_complete_keeps_its_completion_date(client):
    kit = put(client, OLD_BRAND_ID, **{**OLD_ANSWERS, "tone": "playful"}).json()

    assert (kit["status"], kit["completed_at"]) == ("complete", "2026-01-02T00:00:00Z")


def test_saving_nothing_empties_the_kit(client):
    kit = put(client, OLD_BRAND_ID, tagline=" ").json()

    assert (kit["answers"], kit["status"], kit["summary"]) == (EMPTY, "not_started", None)


@pytest.mark.parametrize(
    "answers",
    [
        {"tagline": "x" * 161},
        {"tone": "angry"},
        {"audience": "x"},
        {"audience": "x" * 501},
        {"colors": ["red"]},
        {"colors": ["#112233"] * 4},
        {"avoid_words": "x" * 501},
    ],
)
def test_an_invalid_answer_changes_nothing(client, supabase, answers):
    response = put(client, OLD_BRAND_ID, **answers)

    assert response.status_code == 400
    error = response.json()["error"]
    assert (error["code"], error["message"]) == ("VALIDATION_ERROR", "Invalid request payload")
    assert supabase.writes == []
