"""The wait box's facts (spec #1475, ticket #1476): while the ads the owner picked are made for
the first time, the chat poll's X-Owner-Wait header says how many ads, since when, and which
stage the round is at. Code works it out from the database: the picks, what was started and
what was made. Through the chat from the product link, outside services faked."""

import json
from datetime import datetime
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from agents.models import ToolCall
from chat.api import OWNER_WAIT_HEADER
from gateway.fake import turn
from jobs.models import Job, PlanCard, ProducedItem, Scene, SceneStep

from .conftest import READABLE, ScriptedProducer
from .test_idea_feeling import _directions
from .test_plan_card import CARD, _answer, _card_idea, _card_shown, an_idea

pytestmark = [pytest.mark.django_db(transaction=True)]


def the_wait(api: APIClient, session_id: str) -> dict[str, Any] | None:
    polled = api.get(f"/api/sessions/{session_id}/messages/")
    assert polled.status_code == 200
    header = polled.get(OWNER_WAIT_HEADER)
    if header is None:
        return None
    wait: dict[str, Any] = json.loads(header)
    return wait


def _iso(at: datetime | None) -> str:
    assert at is not None
    return at.isoformat()


def _three_ideas_card() -> dict[str, Any]:
    ideas = [
        an_idea("The morning commute", seconds=15),
        an_idea("The first sip", seconds=15),
        an_idea("A gift for a friend", seconds=15),
    ]
    return {**CARD, "ideas": [_card_idea(idea) for idea in ideas]}


def _pick(
    producer: ScriptedProducer, api: APIClient, session_id: str, ideas: list[int]
) -> PlanCard:
    card_id = _the_card_now(api, session_id)
    producer.fake_model.respond("produce", turn(says="I'll make them."))
    answered = _answer(api, session_id, card_id, ideas=ideas, choices={"length": 0})
    assert answered.status_code == 201, answered.json()
    return PlanCard.objects.get(pk=card_id)


def _the_card_now(api: APIClient, session_id: str) -> int:
    """The id of the chat's open Ideas card."""
    del api
    card = PlanCard.objects.filter(session_id=session_id, answered_at=None, replaced_at=None).last()
    assert card is not None
    return card.pk


def _ads(session_id: str) -> list[Job]:
    return list(Job.objects.filter(session_id=session_id).order_by("number"))


def _scene(job: Job, number: int, *, kind: str = Scene.Kind.SILENT) -> Scene:
    return Scene.objects.create(job=job, number=number, line=f"Scene {number}.", kind=kind)


def _started(scene: Scene, kind: str, *, status: str = SceneStep.Status.FINISHED) -> SceneStep:
    session = scene.job.session
    assert session is not None
    call = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="film_scene" if kind == SceneStep.Kind.CLIP else "draw_scene_picture",
        call_id=f"c{ToolCall.objects.count()}",
        arguments={},
    )
    return SceneStep.objects.create(
        scene=scene, kind=kind, tool_call=call, line=scene.line, status=status
    )


def _made(scene: Scene, kind: str) -> None:
    version = ProducedItem.objects.filter(scene=scene, kind=kind).count() + 1
    ProducedItem.objects.create(job=scene.job, scene=scene, kind=kind, version=version)


def _finished(job: Job) -> None:
    ProducedItem.objects.create(job=job, kind=ProducedItem.Kind.FINISHED_AD)


def test_three_picked_ads_go_from_writing_through_pictures_filming_and_joining(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=_three_ideas_card())
    # Before the pick there is no wait for ads.
    wait = the_wait(api, session_id)
    assert wait is None or wait["for"] != "ads"

    card = _pick(producer, api, session_id, [0, 1, 2])
    first, second, third = _ads(session_id)
    assert the_wait(api, session_id) == {
        "for": "ads",
        "since": _iso(card.answered_at),
        "ads": 3,
        "stage": "writing",
    }

    # The Producer writes the first two ads' scenes; a text-only scene gets no clip.
    one, two = _scene(first, 1), _scene(first, 2)
    _scene(first, 3, kind=Scene.Kind.TEXT)
    three, four = _scene(second, 1), _scene(second, 2)
    assert the_wait(api, session_id)["stage"] == "writing"  # type: ignore[index]

    _started(one, SceneStep.Kind.DRAW_SCENE_PICTURE)
    assert the_wait(api, session_id) == {
        "for": "ads",
        "since": _iso(card.answered_at),
        "ads": 3,
        "stage": "pictures",
        "done": 0,
        "of": 4,
    }
    _made(one, ProducedItem.Kind.STARTING_PICTURE)
    _made(one, ProducedItem.Kind.STARTING_PICTURE)  # drawn again: still one scene
    _made(three, ProducedItem.Kind.STARTING_PICTURE)
    wait = the_wait(api, session_id)
    assert wait is not None and (wait["stage"], wait["done"], wait["of"]) == ("pictures", 2, 4)

    _started(one, SceneStep.Kind.CLIP)
    wait = the_wait(api, session_id)
    assert wait is not None and (wait["stage"], wait["done"], wait["of"]) == ("filming", 0, 4)

    for scene in (one, two, three, four):
        _made(scene, ProducedItem.Kind.CLIP)
    _made(one, ProducedItem.Kind.CLIP)  # filmed again: still one scene
    # Every written scene has its clip, but the third ad has no scenes yet.
    wait = the_wait(api, session_id)
    assert wait is not None and (wait["stage"], wait["done"], wait["of"]) == ("filming", 4, 4)

    five = _scene(third, 1)
    wait = the_wait(api, session_id)
    assert wait is not None and (wait["stage"], wait["done"], wait["of"]) == ("filming", 4, 5)
    _made(five, ProducedItem.Kind.CLIP)
    wait = the_wait(api, session_id)
    assert wait is not None and (wait["stage"], wait["done"], wait["of"]) == ("joining", 0, 3)

    _finished(first)
    wait = the_wait(api, session_id)
    assert wait is not None and (wait["stage"], wait["done"], wait["of"]) == ("joining", 1, 3)

    # A dropped ad leaves the round.
    Job.objects.filter(pk=third.pk).update(dropped_at=timezone.now())
    wait = the_wait(api, session_id)
    assert wait is not None and (wait["ads"], wait["done"], wait["of"]) == (2, 1, 2)

    _finished(second)
    assert the_wait(api, session_id) is None

    # A fix on a finished ad is later work: no wait box.
    _started(one, SceneStep.Kind.CLIP)
    assert the_wait(api, session_id) is None


def test_a_clip_still_being_checked_or_filmed_again_keeps_the_round_filming(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    # The scene agent saves each try's clip on the scene as soon as it is fetched, then
    # checks it and may film another try; its scene step runs until it keeps one.
    _card_shown(producer, product_page_url, card=_three_ideas_card())
    _pick(producer, api, session_id, [0])
    [job] = _ads(session_id)
    scenes = [_scene(job, number) for number in (1, 2, 3, 4)]
    _started(scenes[1], SceneStep.Kind.FILM_SCENE)
    _made(scenes[1], ProducedItem.Kind.CLIP)
    running = [
        _started(scene, SceneStep.Kind.FILM_SCENE, status=SceneStep.Status.RUNNING)
        for scene in (scenes[0], scenes[2], scenes[3])
    ]
    for scene in (scenes[0], scenes[2], scenes[3]):
        _made(scene, ProducedItem.Kind.CLIP)  # a try's clip, not kept yet

    wait = the_wait(api, session_id)
    assert wait is not None and wait["stage"] == "filming"

    for step in running[:2]:
        SceneStep.objects.filter(pk=step.pk).update(status=SceneStep.Status.FINISHED)
    wait = the_wait(api, session_id)
    assert wait is not None and wait["stage"] == "filming"

    SceneStep.objects.filter(pk=running[2].pk).update(status=SceneStep.Status.FINISHED)
    wait = the_wait(api, session_id)
    assert wait is not None and (wait["stage"], wait["done"], wait["of"]) == ("joining", 0, 1)


def test_an_ad_finished_first_leaves_the_round_filming_while_another_ad_films(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=_three_ideas_card())
    _pick(producer, api, session_id, [0, 1])
    first, second = _ads(session_id)
    for job in (first, second):
        scene = _scene(job, 1)
        _started(scene, SceneStep.Kind.CLIP)
        _made(scene, ProducedItem.Kind.CLIP)
    _finished(first)
    _scene(second, 2)  # still to be filmed

    wait = the_wait(api, session_id)
    assert wait is not None and (wait["stage"], wait["done"], wait["of"]) == ("filming", 2, 3)


def test_an_ad_finished_before_the_newest_pick_is_not_in_the_round(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=_three_ideas_card())
    _pick(producer, api, session_id, [0, 1])
    first, second = _ads(session_id)
    _finished(first)

    producer.told(
        "Give me more ideas",
        turn(calls=[("show_plan_card", {**_three_ideas_card(), "why": "More ideas."})]),
    )
    newest = _pick(producer, api, session_id, [2])

    assert the_wait(api, session_id) == {
        "for": "ads",
        "since": _iso(newest.answered_at),
        "ads": 2,
        "stage": "writing",
    }
    del second


def test_a_step_cancelled_by_a_pause_starts_no_stage(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=_three_ideas_card())
    _pick(producer, api, session_id, [0])
    [job] = _ads(session_id)
    step = _started(_scene(job, 1), SceneStep.Kind.DRAW_SCENE_PICTURE)
    SceneStep.objects.filter(pk=step.pk).update(status=SceneStep.Status.CANCELLED)

    wait = the_wait(api, session_id)
    assert wait is not None and wait["stage"] == "writing"


def test_an_ad_picked_with_the_owners_words_on_the_card_counts_from_the_card_answer(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    own_idea = {
        **{
            key: value
            for key, value in _directions()[0].items()
            if key not in {"who_is_on_screen", "feeling", "shots"}
        },
        "seconds": 15,
    }
    _card_shown(producer, product_page_url, card=_three_ideas_card())
    card_id = _the_card_now(api, session_id)
    producer.fake_model.respond(
        "produce",
        turn(
            calls=[
                ("take_owners_idea", {"idea": own_idea, "idea_number": None, "option_named": ""})
            ]
        ),
        turn(says="On it."),
    )
    answered = _answer(api, session_id, card_id, choices={"length": 0}, idea="On the train.")
    assert answered.status_code == 201, answered.json()

    card = PlanCard.objects.get(pk=card_id)
    [job] = _ads(session_id)
    assert job.picked_at == card.answered_at
    wait = the_wait(api, session_id)
    assert wait is not None and wait["since"] == _iso(card.answered_at)


def test_a_second_pick_after_the_first_round_finished_starts_a_new_round(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=_three_ideas_card())
    first_card = _pick(producer, api, session_id, [0])
    [first] = _ads(session_id)
    _finished(first)
    assert the_wait(api, session_id) is None

    producer.told(
        "Give me more ideas",
        turn(calls=[("show_plan_card", {**_three_ideas_card(), "why": "More ideas."})]),
    )
    second_card = _pick(producer, api, session_id, [1])

    assert second_card.answered_at != first_card.answered_at
    assert len(_ads(session_id)) == 2
    assert the_wait(api, session_id) == {
        "for": "ads",
        "since": _iso(second_card.answered_at),
        "ads": 1,
        "stage": "writing",
    }


def test_an_ad_started_from_the_owners_own_words_without_a_card_has_a_round(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    own_idea = {
        **{
            key: value
            for key, value in _directions()[0].items()
            if key not in {"who_is_on_screen", "feeling", "shots"}
        },
        "seconds": 15,
    }
    producer.fake_model.respond("check_page", READABLE)
    producer.told(
        f"Make an ad for {product_page_url}: a shopkeeper's hands wrapping a gift.",
        ("read_page", {"link": product_page_url, "target_seconds": None, "why": "To start."}),
        ("take_owners_idea", {"idea": own_idea, "idea_number": None, "option_named": ""}),
        "I'll plan your idea.",
    )

    assert not PlanCard.objects.filter(session_id=session_id).exists()
    [job] = _ads(session_id)
    assert job.picked_at is not None
    assert the_wait(api, session_id) == {
        "for": "ads",
        "since": _iso(job.picked_at),
        "ads": 1,
        "stage": "writing",
    }


def test_a_chat_without_a_pick_sends_no_wait_for_ads(
    api: APIClient, session_id: str, planned: None
) -> None:
    # The plan form alone, with no accepted idea, is no picked ad.
    [job] = Job.objects.filter(session_id=session_id)
    assert job.picked_at is None
    wait = the_wait(api, session_id)
    assert wait is None or wait["for"] != "ads"


def _poll_queries(api: APIClient, session_id: str) -> int:
    with CaptureQueriesContext(connection) as queries:
        assert api.get(f"/api/sessions/{session_id}/messages/").status_code == 200
    return len(queries)


def test_the_polls_query_count_does_not_grow_with_the_scenes(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=_three_ideas_card())
    _pick(producer, api, session_id, [0, 1, 2])
    first, second, third = _ads(session_id)
    scene = _scene(first, 1)
    _started(scene, SceneStep.Kind.CLIP)
    _made(scene, ProducedItem.Kind.STARTING_PICTURE)
    few = _poll_queries(api, session_id)

    for job in (first, second, third):
        for number in range(2, 6):
            more = _scene(job, number)
            _made(more, ProducedItem.Kind.STARTING_PICTURE)
            _made(more, ProducedItem.Kind.CLIP)
    many = _poll_queries(api, session_id)

    assert many == few
