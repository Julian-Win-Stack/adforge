"""A step a worker already took when the shop owner presses Pause finishes the paid call in
flight, keeps what it made, and starts no further paid call (#1186). Driven through the
chat, outside services faked."""

from collections.abc import Callable
from typing import Any

import pytest
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import tasks
from agents.pause import paused_notice
from gateway.fake import FakeModel, turn
from gateway.types import EDITING_FOR
from jobs.library_items import library_text
from jobs.models import Job, ProducedItem, SceneStep

from .conftest import (
    HeldSteps,
    ScriptedProducer,
    chat,
    given_to_the_producer,
    handoffs,
    paid_for,
    producer_turns,
    recorded,
)
from .library_photos import label, page_photo
from .test_one_agent_film import film, product_plan, write_through_chat
from .test_one_agent_scene_pictures import draw
from .test_page_views_to_pictures import _draw, ready  # noqa: F401 (a fixture)
from .test_pause import pause
from .test_producer_broll import calling, checked, instructed  # noqa: F401 (fixtures)
from .test_recolour import RECOLOUR_OK
from .test_scene_pictures import picture_checked  # noqa: F401 (a fixture)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("side_picker_refused"),
]

BACK_WORDS = "The mug from the back, a maker's stamp under the handle."


def a_draw_that_recolours_first(
    fake_model: FakeModel,
    say: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: Callable[[], object],
) -> SceneStep:
    """Start scene 2's starting picture with a pick in another colour: its step pays for a
    recolour, then for the drawing. `meanwhile` happens while the recolour's paid request
    is out, before the drawing is asked for."""
    job = Job.objects.get()
    page_photo(
        job, label("side", "front", "sage-green", "The mug in its colour."), colour_photo=True
    )
    red = page_photo(job, label("side", "back", "red", BACK_WORDS))
    fake_model.answer_unscripted("check_recolour", lambda _: RECOLOUR_OK)
    edit = fake_model.edit

    def recoloured_while(**asked: Any) -> Any:
        made = edit(**asked)
        if EDITING_FOR.get() == "recolour_picture":
            meanwhile()
        return made

    monkeypatch.setattr(fake_model, "edit", recoloured_while)
    calling(fake_model, say, _draw([{"library_item": red, "take": "Copy the stamp."}]))
    return SceneStep.objects.get(kind=SceneStep.Kind.DRAW_SCENE_PICTURE)


def test_a_draw_running_at_the_pause_keeps_its_paid_recolour_and_never_asks_for_the_drawing(
    api: APIClient,
    fake_model: FakeModel,
    ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    step = a_draw_that_recolours_first(fake_model, say, monkeypatch, lambda: pause(api, session_id))
    shown_before = chat(api, session_id)

    steps.run_held()
    turns_after_the_pause = producer_turns()

    step.refresh_from_db()
    assert "recolour_picture" in paid_for()
    assert "draw_scene_picture" not in paid_for()
    assert step.status == SceneStep.Status.CANCELLED
    assert "pause" in step.reason
    # The recolour it paid for is kept in the library, for the next try to use.
    assert "recoloured" in library_text(Job.objects.get())
    # The shop owner sees nothing new but the pause's own line.
    assert [said for said in chat(api, session_id) if said not in shown_before] == [
        ("notice", paused_notice(1))
    ]
    assert recorded(api, session_id, kind="step_stopped_by_pause")
    # While the pause holds, the stop wakes nobody: the producer reads it once the owner writes.
    assert producer_turns() == turns_after_the_pause


def test_a_message_sent_after_the_pause_does_not_let_the_running_draw_pay_again(
    api: APIClient,
    fake_model: FakeModel,
    ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def paused_then_written() -> None:
        pause(api, session_id)
        say("Actually, carry on")

    step = a_draw_that_recolours_first(fake_model, say, monkeypatch, paused_then_written)
    turns = producer_turns()

    steps.run_held()

    step.refresh_from_db()
    assert "draw_scene_picture" not in paid_for()
    assert step.status == SceneStep.Status.CANCELLED
    # The owner has written since, but the work is still on hold: the stop wakes nobody, and
    # the producer reads it with the owner's next word. Its one turn answered their message.
    assert producer_turns() == turns + 1
    fake_model.respond("produce", turn(says="The picture stopped before paying again."))
    say("What happened to the picture?")
    told = [each.get("text", "") for each in given_to_the_producer(turns + 2)]
    assert any(step.result in text for text in told)


def test_the_producer_is_told_how_far_the_stopped_draw_got_and_the_worker_never_restarts_it(
    api: APIClient,
    fake_model: FakeModel,
    ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    step = a_draw_that_recolours_first(fake_model, say, monkeypatch, lambda: pause(api, session_id))
    steps.run_held()

    tasks.carry_on_after_the_worker_starts()
    assert steps.held == []
    step.refresh_from_db()
    assert step.status == SceneStep.Status.CANCELLED

    fake_model.respond("produce", turn(says="I'll draw scene 2 again."))
    say("Carry on")
    told = [each.get("text", "") for each in given_to_the_producer(producer_turns())]
    assert any(step.result in text for text in told)
    # It names the step and the paid request it stopped before.
    assert "scene 2's starting picture" in step.result
    assert "draw_scene_picture" in step.result


def test_a_draw_with_no_pause_after_it_started_pays_for_every_call(
    api: APIClient,
    fake_model: FakeModel,
    ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    step = a_draw_that_recolours_first(fake_model, say, monkeypatch, lambda: None)

    steps.run_held()

    step.refresh_from_db()
    assert step.status == SceneStep.Status.FINISHED
    assert paid_for().count("draw_scene_picture") == 1


def test_a_film_already_asked_for_at_the_pause_is_collected_and_saved_and_nothing_more_asked(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings.QUALITY_CHECKS = False
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the opening.", draw(), "The picture is underway.")
    producer.steps.run_next()
    producer.told("Film the opening.", film(), "The clip is underway.")

    submit = fake_model.submit_broll

    def submitted_then_paused(**asked: Any) -> str:
        video_id = submit(**asked)
        pause(api, producer.session_id)
        return video_id

    monkeypatch.setattr(fake_model, "submit_broll", submitted_then_paused)
    producer.steps.run_next()

    assert len(handoffs("make_broll_clip")) == 1
    step = SceneStep.objects.get(kind=SceneStep.Kind.FILM_SCENE)
    assert step.status == SceneStep.Status.FINISHED
    assert step.scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()


def test_a_film_step_paused_before_it_asked_for_its_clip_asks_for_none_and_keeps_its_tries(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the opening.", draw(), "The picture is underway.")
    producer.steps.run_next()
    producer.told("Film the opening.", film(), "The clip is underway.")
    step = SceneStep.objects.get(kind=SceneStep.Kind.FILM_SCENE)
    # A worker took it before the pause, so the pause keeps it running.
    SceneStep.objects.filter(pk=step.pk).update(taken_at=timezone.now())
    pause(api, producer.session_id)
    SceneStep.objects.filter(pk=step.pk).update(taken_at=None)

    producer.steps.run_next()

    step.refresh_from_db()
    assert step.status == SceneStep.Status.CANCELLED
    assert not handoffs("make_broll_clip")
    run = step.tool_call.scene_run
    assert run is not None
    run.refresh_from_db()
    assert run.clips == 0
