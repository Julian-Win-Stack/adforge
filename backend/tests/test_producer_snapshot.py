"""The Producer gets the latest ad state after the conversation and can read the ad in full."""

import json
from collections.abc import Callable

import pytest
from django.db.models.signals import post_save
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from agents.snapshot import AD_AS_IT_STANDS
from agents.tasks import restart_dead_producers
from gateway.fake import DEFAULT_WHY, FakeModel, turn
from gateway.models import ModelCall
from jobs.library import keep_sent_list
from jobs.models import Job, ProducedItem, Scene

from .conftest import (
    KEEP_PAGE_TEXT,
    LABELLED,
    NO_FACE,
    READABLE,
    a_producer_last_beat,
    chat,
    checked_plan,
    given_to_the_producer,
    openai_answer,
    openai_turn,
    producer_turns,
    results_of,
    sent_list_in_the_store,
)
from .test_producer_clip import clipped, pictured, ready, spoken  # noqa: F401 (fixtures)
from .test_producer_restarts import WorkerStopped, the_worker_stops
from .test_write_plan import free_plan_from

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def test_a_turn_paid_for_before_the_worker_stopped_isnt_paid_again_after_work_changed_the_ad(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    say: Callable[..., None],
    checked: None,
) -> None:
    turns = producer_turns()
    fake_model.respond("produce", turn(calls=[("read_ad", {"scene": 2})]))
    turn_paid_for = the_worker_stops(
        post_save, ModelCall, when=lambda paid: paid.purpose == "produce"
    )
    with turn_paid_for, pytest.raises(WorkerStopped):
        say("What is scene 2?")
    # Work running in the background changes the ad meanwhile, as a fix filming scene 2
    # again with a new shot does, so the ad as it stands is not what the paid turn was given.
    given = snapshot_given(producer_turns())
    Scene.objects.filter(number=2).update(shows="The mug rocks gently on its saucer.")
    a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=-1)
    # Only the turn after it is scripted: paying for the stopped turn again would take this.
    fake_model.respond("produce", turn(says="Scene 2 is being filmed again."))

    restart_dead_producers()

    assert producer_turns() == turns + 2
    assert chat(api, session_id)[-1] == ("agent", "Scene 2 is being filmed again.")
    # The paid turn was handed back, and the call it asked for ran.
    assert len(results_of("read_ad")) == 1
    # The turn after it is given the ad as it stands now.
    assert snapshot_given(producer_turns()) != given
    assert "The mug rocks gently on its saucer." in snapshot_given(producer_turns())


def snapshot_given(number: int) -> str:
    """The snapshot of the ad the producer was given last on its `number`th turn (from 1)."""
    calls = ModelCall.objects.filter(purpose="produce").order_by("created_at", "id")
    snapshot: str = calls[number - 1].handoff.get("snapshot", "")
    return snapshot


@pytest.fixture
def sent(clipped: None) -> None:  # noqa: F811 (the fixture imported above)
    """Scene 1's clip carries the sent list its video API got."""
    clip = Job.objects.get().produced.get(kind=ProducedItem.Kind.CLIP, scene__number=1)
    filmed = clip.sent or {}
    sent = sent_list_in_the_store().model_copy(
        update={"voice_words": filmed.get("voice_words"), "scene_run": filmed.get("scene_run")}
    )
    keep_sent_list(clip, sent)


def test_the_ad_as_it_stands_is_given_last_and_any_part_is_read_again_in_full(
    fake_model: FakeModel, say: Callable[..., None], sent: None
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("read_ad", {"scene": 1}), ("read_ad", {"scene": None})]),
        turn(says="Scene 1 is made."),
    )

    say("Where are we?")

    snapshot = snapshot_given(producer_turns())
    job = Job.objects.get()
    for purpose in job.scenes.values_list("purpose", flat=True):
        assert purpose and purpose in snapshot
    clip = job.produced.get(kind=ProducedItem.Kind.CLIP, scene__number=1)
    assert f"Clip {clip.pk}." in snapshot
    assert "library items 14, 4, 9, 11, 12, 13" not in snapshot
    assert "It cost" not in snapshot and "Spent in this chat" not in snapshot
    # Not in the conversation itself, which stays as it happened.
    assert snapshot.splitlines()[0] not in json.dumps(given_to_the_producer(producer_turns()))
    # A scene read in full: its sent list's labels, tiers and pieces, and its prompt.
    scene, whole = results_of("read_ad")
    assert "Image 2 (tier 2, for in-use): A hand squeezing the press over a bowl." in scene
    assert "Video 2: page video 2, moment 1, 3-13 s (pieces_over_limit)" in scene
    assert "Left out: The garlic press, closed, seen from the top. (tier 4)" in scene
    # The whole ad: the plan in full and every scene.
    for line in Job.objects.get().scenes.values_list("line", flat=True):
        assert line in whole
    assert "Scene 3" in whole


def test_the_snapshot_reaches_the_model_last_after_the_conversation(
    httpserver: HTTPServer,
    openai_server: Callable[..., None],
    product_page_url: str,
    say: Callable[..., None],
) -> None:
    form = free_plan_from(checked_plan(why=DEFAULT_WHY))
    page = {"link": product_page_url, "target_seconds": None, "why": DEFAULT_WHY}
    openai_server(
        openai_turn("", ("call_1", "read_page", page)),
        openai_answer(READABLE),
        openai_answer(KEEP_PAGE_TEXT),
        openai_answer(NO_FACE),
        openai_answer(NO_FACE),
        openai_answer(LABELLED),
        openai_answer(LABELLED),
        openai_turn("", ("call_2", "write_plan", form)),
        openai_turn("Here's the plan."),
    )

    say(f"Make an ad for {product_page_url}")

    turns = [
        json.loads(request.get_data())
        for request, _ in httpserver.log
        if request.path == "/v1/responses" and "tools" in json.loads(request.get_data())
    ]
    # Planned only by the second turn: the last one, after the plan, is given the ad.
    *_, given = turns[-1]["input"]
    assert given.get("role") == "developer"
    assert given["content"].startswith(AD_AS_IT_STANDS)
    assert form["idea"] in given["content"]
    assert form["scenes"][0]["purpose"] in given["content"]
    assert all(form["idea"] not in json.dumps(each) for each in turns[0]["input"])
